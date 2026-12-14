/* Enforce a host-owned hosted-completion budget before Pi can issue a request. */
const fs = require("node:fs");
const path = require("node:path");

const statePath = process.env.LOCALGAUGE_FRONTIER_BUDGET_FILE;
const limitText = process.env.LOCALGAUGE_FRONTIER_BUDGET_LIMIT;
const role = process.env.LOCALGAUGE_HOSTED_BUDGET_ROLE;
const roleLimitText = process.env.LOCALGAUGE_HOSTED_ROLE_LIMIT;
// The role's ledger count when the run started. The role limit counts from here, so runs can
// share one ledger while LOCALGAUGE_FRONTIER_BUDGET_LIMIT caps its total. Unset means 0.
const roleStartText = process.env.LOCALGAUGE_HOSTED_ROLE_START;
let passthroughFetch = globalThis.fetch;

function readLimit() {
  const limit = Number(limitText);
  if (!Number.isSafeInteger(limit) || limit < 1) {
    throw new Error("LOCALGAUGE_FRONTIER_BUDGET_LIMIT must be a positive integer");
  }
  return limit;
}

function readState() {
  if (!statePath || !fs.existsSync(statePath)) {
    if (role) throw new Error("hosted budget state is missing");
    return { requests: 0, blocked_attempts: 0, connection_failures: 0, connection_failure: false };
  }
  const value = JSON.parse(fs.readFileSync(statePath, "utf8"));
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new Error("frontier budget state must be a JSON object");
  }
  for (const key of ["requests", "blocked_attempts", "connection_failures"]) {
    if (!Number.isSafeInteger(value[key]) || value[key] < 0) {
      throw new Error(`frontier budget state has invalid ${key}`);
    }
  }
  if (typeof value.connection_failure !== "boolean") {
    throw new Error("frontier budget state has invalid connection_failure");
  }
  if (role) {
    if (!value.roles || typeof value.roles !== "object" || Array.isArray(value.roles) ||
        !Object.hasOwn(value.roles, role) ||
        Object.values(value.roles).some((count) => !Number.isSafeInteger(count) || count < 0) ||
        Object.values(value.roles).reduce((total, count) => total + count, 0) > value.requests) {
      throw new Error("hosted budget state has invalid role counters");
    }
  }
  return value;
}

function writeState(state) {
  if (!statePath) throw new Error("LOCALGAUGE_FRONTIER_BUDGET_FILE is required");
  fs.mkdirSync(path.dirname(statePath), { recursive: true });
  const temporary = `${statePath}.${process.pid}.${require("node:crypto").randomUUID()}.tmp`;
  fs.writeFileSync(temporary, `${JSON.stringify(state, null, 2)}\n`, { mode: 0o600, flag: "wx" });
  fs.renameSync(temporary, statePath);
}

function processExists(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return error.code !== "ESRCH";
  }
}

function acquireStateLock() {
  if (!statePath) throw new Error("LOCALGAUGE_FRONTIER_BUDGET_FILE is required");
  const lockPath = `${statePath}.lock`;
  const stalePath = `${statePath}.lock.stale`;
  const wait = new Int32Array(new SharedArrayBuffer(4));
  const id = require("node:crypto").randomUUID();
  const token = `${process.pid}:${id}`;
  const temporary = `${lockPath}.${process.pid}.${id}.tmp`;
  try {
    // Publish the complete owner record atomically and never overwrite another owner.
    fs.writeFileSync(temporary, JSON.stringify({ pid: process.pid, token }), { mode: 0o600, flag: "wx" });
    for (;;) {
      try {
        fs.linkSync(temporary, lockPath);
        return { lockPath, stalePath, token };
      } catch (error) {
        if (error.code !== "EEXIST") throw error;
        let owner = null;
        try {
          owner = JSON.parse(fs.readFileSync(lockPath, "utf8"));
        } catch {}
        if (owner && Number.isSafeInteger(owner.pid) && !processExists(owner.pid)) {
          try {
            fs.renameSync(lockPath, stalePath);
            fs.unlinkSync(stalePath);
            continue;
          } catch (renameError) {
            if (renameError.code !== "EEXIST" && renameError.code !== "ENOENT") throw renameError;
          }
        }
        Atomics.wait(wait, 0, 0, 10);
      }
    }
  } finally {
    // An orphaned candidate is harmless; only lockPath participates in acquisition.
    try { fs.unlinkSync(temporary); } catch {}
  }
}

function releaseStateLock(lock) {
  try {
    const owner = JSON.parse(fs.readFileSync(lock.lockPath, "utf8"));
    if (owner.token === lock.token) fs.unlinkSync(lock.lockPath);
  } catch (error) {
    if (error.code !== "ENOENT") throw error;
  }
}

function mutateState(update) {
  const lock = acquireStateLock();
  try {
    const owner = JSON.parse(fs.readFileSync(lock.lockPath, "utf8"));
    if (owner.token !== lock.token) throw new Error("frontier budget lock lost ownership");
    const state = readState();
    update(state);
    const currentOwner = JSON.parse(fs.readFileSync(lock.lockPath, "utf8"));
    if (currentOwner.token !== lock.token) throw new Error("frontier budget lock changed during mutation");
    writeState(state);
    return state;
  } finally {
    releaseStateLock(lock);
  }
}

function isCompletionRequest(request) {
  if (request.method.toUpperCase() !== "POST") return false;
  const pathname = new URL(request.url).pathname;
  return pathname.endsWith("/chat/completions") || pathname.endsWith("/responses");
}

function reserveRequest() {
  const roleLimit = Number(roleLimitText);
  if (role && (!Number.isSafeInteger(roleLimit) || roleLimit < 1)) {
    throw new Error("hosted role limit must be a positive integer");
  }
  const roleStart = roleStartText === undefined ? 0 : Number(roleStartText);
  if (role && (!/^\d+$/.test(roleStartText ?? "0") || !Number.isSafeInteger(roleStart))) {
    throw new Error("hosted role start must be a non-negative integer");
  }
  let reservationError = null;
  mutateState((state) => {
    // A start above the current count means the ledger was reset or replaced during the run.
    if (role && roleStart > state.roles[role]) {
      throw new Error("hosted role start is above the ledger's role count");
    }
    if (state.connection_failure) {
      state.blocked_attempts += 1;
      reservationError = new Error("frontier connection failure latch stopped another request");
    } else if (state.requests >= readLimit() || (role && state.roles[role] - roleStart >= roleLimit)) {
      state.blocked_attempts += 1;
      reservationError = new Error("frontier request budget exhausted");
    } else {
      state.requests += 1;
      if (role) state.roles[role] += 1;
    }
  });
  if (reservationError) throw reservationError;
}

function latchFailure() {
  mutateState((state) => {
    state.connection_failures += 1;
    state.connection_failure = true;
  });
}

async function budgetedFetch(input, init) {
  const request = new Request(input, init);
  if (!isCompletionRequest(request)) return passthroughFetch(input, init);
  reserveRequest();
  let response;
  try {
    response = await passthroughFetch(request);
  } catch (error) {
    latchFailure();
    throw error;
  }
  if ([401, 408, 429, 500, 502, 503, 504].includes(response.status)) {
    latchFailure();
  }
  return response;
}

let installed = false;
function install() {
  if (installed || typeof passthroughFetch !== "function") return;
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, "fetch");
  Object.defineProperty(globalThis, "fetch", {
    configurable: true,
    enumerable: descriptor?.enumerable ?? true,
    get: () => budgetedFetch,
    set(nextFetch) {
      if (nextFetch !== budgetedFetch) passthroughFetch = nextFetch;
    },
  });
  installed = true;
}

if (statePath && limitText && !process.env.LOCALGAUGE_HOSTED_TRANSPORT) install();
module.exports = { readState, reserveRequest, latchFailure };
