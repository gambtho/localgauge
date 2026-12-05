/* Host-only Responses transport. Pi itself sees a dummy URL and API key. */
const fs = require("node:fs");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

const DUMMY_BASE = "https://localgauge.invalid/v1";
const RESOLVER_TIMEOUT_MS = 10_000;
const REFRESH_SECONDS = 120;
const MAX_BODY = 8 * 1024 * 1024;
const invalidBinding = () => new Error("hosted resolver returned no valid binding");

function validateBinding(value, now) {
  if (!value || Object.keys(value).sort().join() !== "endpoint,expires_at,token" ||
      typeof value.endpoint !== "string" || value.endpoint.length > 1024 ||
      !/^https:\/\/[!-~]+$/.test(value.endpoint) || /[\\?#]/.test(value.endpoint) ||
      typeof value.token !== "string" || !/^[A-Za-z0-9._~+/-]{16,2048}=*$/.test(value.token) ||
      value.token.length > 2048 || !Number.isSafeInteger(value.expires_at) || value.expires_at <= now) {
    throw invalidBinding();
  }
  const url = new URL(value.endpoint);
  if (url.protocol !== "https:" || !url.hostname || url.username || url.password ||
      url.search || url.hash || !url.pathname.endsWith("/responses")) throw invalidBinding();
  return { ...value, endpoint: url.href };
}

function resolveBinding(config, now, timeout = RESOLVER_TIMEOUT_MS) {
  try {
    const env = { ...process.env };
    for (const key of ["NODE_OPTIONS", "PI_BENCH_TOKEN_FD"]) delete env[key];
    const reply = spawnSync(config.resolver, [], {
      cwd: path.dirname(config.resolver), env, stdio: ["pipe", "pipe", "ignore"],
      input: JSON.stringify({ credential_ref: config.credential_ref, model: config.model }) + "\n",
      encoding: "utf8", maxBuffer: 4096, timeout, killSignal: "SIGKILL",
    });
    if (reply.error || reply.status !== 0) throw invalidBinding();
    return validateBinding(JSON.parse(reply.stdout), now());
  } catch {
    throw invalidBinding();
  }
}

class PrivacyRefusal extends Error {}

function checkPrivate(text, markers) {
  if (markers.some((value) => text.includes(value))) throw new PrivacyRefusal("private binding data refused");
}

function checkedJson(text, markers) {
  checkPrivate(text, markers);
  return JSON.parse(text, (key, value) => {
    checkPrivate(key, markers);
    if (typeof value === "string") checkPrivate(value, markers);
    return value;
  });
}

function guardedStream(body, markers, finish, fail, refuse) {
  const reader = body.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true });
  const encoder = new TextEncoder();
  let pending = "";
  let terminal = false;
  return new ReadableStream({
    async pull(controller) {
      try {
        for (;;) {
          const { done, value } = await reader.read();
          pending += decoder.decode(value, { stream: !done });
          if (pending.length > MAX_BODY) throw new Error("hosted stream event too large");
          const end = done ? pending.length : pending.lastIndexOf("\n") + 1;
          const lines = pending.slice(0, end);
          pending = pending.slice(end);
          checkPrivate(lines, markers);
          for (const line of lines.split("\n")) {
            if (!line.startsWith("data:")) continue;
            const data = line.slice(5).trim();
            if (data && data !== "[DONE]") {
              // Catch JSON-escaped reflections before Pi can log or use them as tool arguments.
              const event = checkedJson(data, markers);
              if (event.type === "response.failed" || event.type === "error") throw new Error("hosted stream failed");
              if (event.type === "response.completed" || event.type === "response.incomplete") terminal = true;
              if (event.type === "response.output_item.done" && event.item?.type === "function_call") {
                checkedJson(event.item.arguments, markers);
              }
            }
          }
          if (done && !terminal) throw new Error("hosted stream ended prematurely");
          if (lines) controller.enqueue(encoder.encode(lines));
          if (done) { finish(); controller.close(); }
          if (lines || done) return;
        }
      } catch (error) {
        finish();
        void reader.cancel().catch(() => {});
        controller.error(error instanceof PrivacyRefusal ? refuse("response") : fail());
      }
    },
    cancel() { finish(); return reader.cancel(); },
  });
}

function createTransport(config, { now = () => Date.now() / 1000, fetch = globalThis.fetch,
  budget, remaining = () => config.deadline_ms - Date.now(), resolve = resolveBinding, reportStop = () => {},
} = {}) {
  // A binding reused by a later fix phase may already need refreshing.
  let binding = validateBinding(config.binding, 0);
  const markers = [binding.endpoint, binding.token, config.credential_ref, config.resolver];
  let busy = false;
  let stopped;
  function refuse(direction) {
    if (!stopped) {
      stopped = new Error(`hosted executor ${direction} refused by privacy check`);
      reportStop(stopped.message);
    }
    return stopped;
  }
  function fail() {
    if (stopped) return stopped;
    stopped = new Error("hosted Responses transport stopped");
    try {
      budget.latchFailure();
    } catch (error) {
      reportStop("hosted budget ledger could not record connection failure");
      // The caller rejects with the write error, even when reading a response stream.
      return error;
    }
    return stopped;
  }
  return async function hostedFetch(input, init) {
    if (stopped) throw stopped;
    const request = new Request(input, init);
    if (request.method !== "POST" || request.url !== `${DUMMY_BASE}/responses` || busy) throw fail();
    let state;
    try { state = budget.readState(); } catch { throw fail(); }
    if (state.connection_failure) throw new Error("hosted connection failure already latched");
    busy = true;
    const finish = () => { busy = false; };
    let body;
    try {
      if (remaining() < 1) throw new Error("hosted deadline elapsed");
      body = await request.text();
      if (stopped) throw stopped; // Another call may have stopped the transport while we read the body.
      if (body.length > MAX_BODY) throw new Error("hosted request too large");
      const payload = checkedJson(body, markers);
      if (payload.model !== config.model.split("/")[1] || payload.stream !== true) throw new Error("unapproved hosted request");
      payload.max_output_tokens = config.max_tokens;
      payload.store = false;
      body = JSON.stringify(payload);
      const checked = spawnSync(config.python, [config.privacy_script, ...(config.denylist ? [config.denylist] : [])], {
        input: body, stdio: ["pipe", "ignore", "ignore"], timeout: Math.max(1, Math.floor(remaining())), killSignal: "SIGKILL",
      });
      if (checked.error || checked.status !== 0) throw new PrivacyRefusal("hosted request failed privacy scan");
      if (binding.expires_at - now() <= REFRESH_SECONDS) {
        if (remaining() < 1) throw new Error("hosted deadline elapsed");
        const next = resolve(config, now, Math.min(RESOLVER_TIMEOUT_MS, Math.max(1, Math.floor(remaining()))));
        if (next.endpoint !== binding.endpoint) throw invalidBinding();
        binding = next;
        markers.push(binding.token);
        checkedJson(body, markers);
      }
      if (remaining() < 1) throw new Error("hosted deadline elapsed");
    } catch (error) {
      finish();
      throw error instanceof PrivacyRefusal ? refuse("request") : fail();
    }
    try {
      budget.reserveRequest();
    } catch {
      finish();
      stopped = new Error("hosted budget reservation failed");
      reportStop(stopped.message);
      throw stopped;
    }
    try {
      const timeLeft = Math.floor(remaining());
      if (timeLeft < 1) throw new Error("hosted deadline elapsed");
      const signal = AbortSignal.any([request.signal, AbortSignal.timeout(timeLeft)]);
      if (binding.expires_at <= now()) throw invalidBinding();
      const response = await fetch(binding.endpoint, {
        method: "POST", body, redirect: "error", signal,
        headers: { authorization: `Bearer ${binding.token}`, "content-type": "application/json", accept: "text/event-stream" },
      });
      const type = response.headers.get("content-type") || "";
      if (!response.ok || !response.body || !/^text\/event-stream(?:;|$)/i.test(type)) {
        void response.body?.cancel().catch(() => {});
        throw new Error("hosted response refused");
      }
      return new Response(guardedStream(response.body, [...markers], finish, fail, refuse), {
        status: response.status, headers: { "content-type": "text/event-stream" },
      });
    } catch {
      finish();
      throw fail();
    }
  };
}

module.exports = { createTransport, DUMMY_BASE, resolveBinding };

if (require.main === module) {
  try {
    const config = JSON.parse(fs.readFileSync(0, "utf8"));
    process.stdout.write(JSON.stringify(resolveBinding(config, () => Date.now() / 1000)));
  } catch {
    process.exitCode = 1; // No resolver diagnostics, endpoint or credential in logs.
  }
} else if (process.env.LOCALGAUGE_HOSTED_TRANSPORT === "1") {
  try {
    const fd = Number(process.env.PI_BENCH_TOKEN_FD);
    if (!Number.isSafeInteger(fd) || fd < 3) throw invalidBinding();
    let config;
    try { config = JSON.parse(fs.readFileSync(fd, "utf8")); }
    finally { fs.closeSync(fd); delete process.env.PI_BENCH_TOKEN_FD; }
    const budget = require("./pi_frontier_budget.cjs");
    budget.readState();
    // Pi's JSON mode can settle with exit code 0 after a fetch error. Send only fixed reasons to the host.
    const fetch = createTransport(config, { budget, reportStop: (reason) => fs.writeSync(2, reason + "\n") });
    // Guard this boundary even if Pi assigns a provider fetch implementation.
    Object.defineProperty(globalThis, "fetch", { get: () => fetch, set() {} });
  } catch {
    process.stderr.write("hosted Responses transport initialization failed\n");
    process.exit(1);
  }
}
