/* Enforce a host-owned hosted-completion budget before Pi can issue a request. */
const fs = require("node:fs");
const path = require("node:path");

const statePath = process.env.LOCALGAUGE_FRONTIER_BUDGET_FILE;
const limitText = process.env.LOCALGAUGE_FRONTIER_BUDGET_LIMIT;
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
  return value;
}

function writeState(state) {
  if (!statePath) throw new Error("LOCALGAUGE_FRONTIER_BUDGET_FILE is required");
  fs.mkdirSync(path.dirname(statePath), { recursive: true });
  const temporary = `${statePath}.${process.pid}.${require("node:crypto").randomUUID()}.tmp`;
  fs.writeFileSync(temporary, `${JSON.stringify(state, null, 2)}\n`, { mode: 0o600, flag: "wx" });
  fs.renameSync(temporary, statePath);
}

function mutateState(update) {
  if (!statePath) throw new Error("LOCALGAUGE_FRONTIER_BUDGET_FILE is required");
  const lockPath = `${statePath}.lock`;
  const wait = new Int32Array(new SharedArrayBuffer(4));
  for (;;) {
    try {
      fs.mkdirSync(lockPath, { mode: 0o700 });
      break;
    } catch (error) {
      if (error.code !== "EEXIST") throw error;
      try {
        const ageMilliseconds = Date.now() - fs.statSync(lockPath).mtimeMs;
        if (ageMilliseconds > 30_000) fs.rmdirSync(lockPath);
      } catch (lockError) {
        if (lockError.code !== "ENOENT") throw lockError;
      }
      Atomics.wait(wait, 0, 0, 10);
    }
  }
  try {
    const state = readState();
    update(state);
    writeState(state);
    return state;
  } finally {
    fs.rmdirSync(lockPath);
  }
}

function isCompletionRequest(request) {
  if (request.method.toUpperCase() !== "POST") return false;
  const pathname = new URL(request.url).pathname;
  return pathname.endsWith("/chat/completions") || pathname.endsWith("/responses");
}

async function budgetedFetch(input, init) {
  const request = new Request(input, init);
  if (!isCompletionRequest(request)) return passthroughFetch(input, init);

  let reservationError = null;
  mutateState((state) => {
    if (state.connection_failure) {
      state.blocked_attempts += 1;
      reservationError = new Error("frontier connection failure latch stopped another request");
    } else if (state.requests >= readLimit()) {
      state.blocked_attempts += 1;
      reservationError = new Error("frontier request budget exhausted");
    } else {
      state.requests += 1;
    }
  });
  if (reservationError) throw reservationError;

  let response;
  try {
    response = await passthroughFetch(request);
  } catch (error) {
    mutateState((state) => {
      state.connection_failures += 1;
      state.connection_failure = true;
    });
    throw error;
  }
  if ([401, 408, 429, 500, 502, 503, 504].includes(response.status)) {
    mutateState((state) => {
      state.connection_failures += 1;
      state.connection_failure = true;
    });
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

if (statePath && limitText) install();
