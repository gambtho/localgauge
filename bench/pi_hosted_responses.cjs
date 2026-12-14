/* Host-only Responses transport. Pi itself sees a dummy URL and API key. */
const fs = require("node:fs");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

const DUMMY_BASE = "https://localgauge.invalid/v1";
const RESOLVER_TIMEOUT_MS = 10_000;
const REFRESH_SECONDS = 120;
const MAX_BODY = 8 * 1024 * 1024;
const MAX_MARKER_BYTES = 32 * 1024;
const MAX_MARKERS = 64;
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
    for (const key of ["NODE_OPTIONS", "PI_BENCH_TOKEN_FD", "LOCALGAUGE_MARKER_FD"]) delete env[key];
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

class PrivacyRefusal extends Error {
  constructor(rule = "provider_refusal") {
    super("private binding data refused");
    this.rule = rule;
  }
}
class ResponseProtocolError extends Error {
  constructor(reason = "guard_other") {
    super("hosted executor rejected an invalid Responses stream");
    this.reason = reason;
  }
}

const REQUEST_REFUSAL = /^hosted privacy refusal request (denylist:[1-9][0-9]{0,15}|non_text_context|aliased_id|scan_failed)\n(?![\s\S])/;
const MAX_TIMING_MS = 86_400_000;
const monotonicMs = (start, end) => Math.min(MAX_TIMING_MS, Math.max(0, Math.floor(end - start)));

class HostedProviderFailure extends Error {
  constructor(message, status, reason = "http_status", family = "http", source = "http_status") {
    super(message);
    this.status = status;
    this.reason = reason;
    this.family = family;
    this.source = source;
  }
}

const RATE_LIMITED = "hosted provider rate limited; retry later";
const PROVIDER_ERROR = "hosted provider failed";
const AUTH_REJECTED = "hosted provider rejected authentication";
const CONNECTION_FAILURE = "hosted Responses transport stopped";
const DEADLINE = "hosted text role deadline elapsed";

function httpFailure(response) {
  const { status } = response;
  if (status < 400 || status >= 600) return null;
  if (status === 401 || status === 403) return new HostedProviderFailure(AUTH_REJECTED, status);
  if (status === 429 || (status === 503 && response.headers.has("retry-after"))) {
    return new HostedProviderFailure(RATE_LIMITED, status);
  }
  return new HostedProviderFailure(PROVIDER_ERROR, status);
}

const RATE_CODES = new Set(["ratelimitexceeded", "ratelimited", "ratelimiterror", "insufficientquota",
  "quotaexceeded", "toomanyrequests"]);
const rateCode = (value) => value === 429 || value === "429" ||
  (typeof value === "string" && RATE_CODES.has(value.toLowerCase().replace(/[ _-]/g, "")));
const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);

function providerFailure(event, family) {
  const errors = [event?.response?.error, event?.error, event];
  const codes = errors.flatMap((error) => [error?.code, error?.status, error?.status_code]).filter((code) => code != null);
  const structured = codes.some(rateCode);
  const limited = structured || (!codes.length && errors.some((error) =>
    rateCode(error?.type) || /^(?:(?:token |request )?rate limit exceeded|too many requests|insufficient quota|quota exceeded)(?:[.!]?$|[:;])/i
      .test(typeof error === "string" ? error.trim() : typeof error?.message === "string" ? error.message.trim() : "")));
  return new HostedProviderFailure(limited ? RATE_LIMITED : PROVIDER_ERROR, undefined,
    limited ? "stream_rate_limit" : "provider_event", family,
    structured ? "structured_code" : limited ? "type_or_phrase" : "other");
}

function checkPrivate(text, markers) {
  if (markers.some((value) => text.includes(value))) throw new PrivacyRefusal("private_binding");
}

function checkedJson(text, markers) {
  checkPrivate(text, markers);
  return JSON.parse(text, (key, value) => {
    checkPrivate(key, markers);
    if (typeof value === "string") checkPrivate(value, markers);
    return value;
  });
}

function checkArguments(text, markers) {
  try { checkedJson(text, markers); }
  catch (error) {
    if (error instanceof PrivacyRefusal) throw error;
    throw new ResponseProtocolError("arguments_json");
  }
}

function outputGuard(markers) {
  // Pi assembles blocks by output_index, not item_id or content_index. Keep only
  // the suffix that could match a marker after the next delta.
  const keep = Math.max(...markers.map((marker) => marker.length)) - 1;
  const tail = (text) => keep ? text.slice(-keep) : "";
  const slots = new Map();
  function append(slot, field, text) {
    if (typeof text !== "string") throw new ResponseProtocolError("delta_shape");
    const joined = (slot[field] || "") + text;
    checkPrivate(joined, markers);
    slot[field] = tail(joined);
  }
  function args(slot, text) {
    append(slot, "raw", text);
    // Decode one level of JSON escapes, even in an incomplete argument string.
    // Pi can expose partial arguments before either of the .done events arrives.
    let carry = "";
    const decoded = ((slot.escape || "") + text).replace(
      /\\(?:u[\da-fA-F]{4}|["\\/bfnrt])|\\(?:u[\da-fA-F]{0,3})?$|\\[\s\S]/g, (escape) => {
        if (escape === "\\" || /^\\u[\da-fA-F]{0,3}$/.test(escape)) { carry = escape; return ""; }
        // Pi's partial parser keeps invalid escapes as literal text.
        return /^\\(?:u[\da-fA-F]{4}|["\\/bfnrt])$/.test(escape) ? JSON.parse('"' + escape + '"') : escape;
      });
    slot.escape = carry;
    append(slot, "decoded", decoded);
  }
  function checkItem(item) {
    if (!isObject(item) || typeof item.type !== "string" || !item.type) throw new ResponseProtocolError("item_shape");
  }
  function fullItem(item) {
    checkItem(item);
    if (item.type === "function_call" && item.arguments !== undefined && item.arguments !== "") {
      args({}, item.arguments);
      checkArguments(item.arguments, markers);
    }
    if (item?.type === "message") {
      checkPrivate((item.content || []).map((part) => part.type === "output_text" ? part.text : part.refusal).join(""), markers);
    }
    if (item?.type === "reasoning") {
      for (const parts of [item.summary, item.content]) {
        checkPrivate((parts || []).map((part) => part.text).join("\n\n"), markers);
      }
    }
  }
  return (event) => {
    const index = event.output_index;
    const item = event.item;
    const slot = slots.get(index);
    switch (event.type) {
      case "response.output_item.added": {
        checkItem(item);
        const next = { type: item.type };
        if (item.type === "function_call" && item.arguments !== undefined) args(next, item.arguments);
        if (item.type === "custom_tool_call" && item.input) append(next, "text", item.input);
        if (item.type === "function_call" || item.type === "custom_tool_call") {
          checkPrivate(`${item.call_id}|${item.id}`, markers);
        }
        if (["function_call", "custom_tool_call", "message", "reasoning"].includes(item.type)) slots.set(index, next);
        break;
      }
      case "response.output_text.delta":
      case "response.refusal.delta":
        if (slot?.type === "message") append(slot, "text", event.delta);
        break;
      case "response.reasoning_summary_text.delta":
      case "response.reasoning_text.delta":
      case "response.reasoning_summary_part.done":
        if (slot?.type === "reasoning") {
          append(slot, "text", event.type === "response.reasoning_summary_part.done" ? "\n\n" : event.delta);
        }
        break;
      case "response.function_call_arguments.delta":
        if (typeof event.delta !== "string") throw new ResponseProtocolError("delta_shape");
        if (slot?.type === "function_call") args(slot, event.delta);
        break;
      case "response.function_call_arguments.done": {
        const next = { type: "function_call" };
        args(next, event.arguments);
        checkArguments(event.arguments, markers);
        if (slot?.type === next.type) slots.set(index, next);
        break;
      }
      case "response.custom_tool_call_input.delta":
        if (slot?.type === "custom_tool_call") append(slot, "text", event.delta);
        break;
      case "response.custom_tool_call_input.done":
        if (slot?.type === "custom_tool_call" && typeof event.input === "string") slot.text = tail(event.input);
        break;
      case "response.output_item.done":
        fullItem(item);
        if (item.type === "function_call" || item.type === "custom_tool_call") {
          checkPrivate(`${item.call_id}|${item.id}`, markers);
        }
        if (slot?.type === item.type) slots.delete(index);
        break;
      case "response.completed":
      case "response.incomplete":
        for (const output of event.response?.output || []) fullItem(output);
        break;
    }
  };
}

function responseUsage(usage) {
  // The only provider data on this diagnostics channel is four numeric counters.
  return [usage?.input_tokens, usage?.output_tokens, usage?.output_tokens_details?.reasoning_tokens,
    usage?.input_tokens_details?.cached_tokens].map((value) => Number.isSafeInteger(value) && value >= 0 ? value : null);
}

function guardedStream(body, markers, finish, fail, refuse, stop, complete, reportUsage, inspect, readFailure, timing) {
  const reader = body.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });
  const encoder = new TextEncoder();
  const checkOutput = outputGuard(markers);
  let fragments = [], firstLine = true, skipLf = false, size = 0, terminal = false, canceled = false;
  let frame = [], data = [], name, usage;

  function flush() {
    const raw = frame.join("\n");
    const payload = data.join("\n");
    frame = []; data = []; size = 0;
    const namedFailure = name === "error" || name === "response.failed";
    name = undefined;
    let event;
    if (payload && payload !== "[DONE]") {
      try { event = JSON.parse(payload); }
      catch {
        if (namedFailure) throw providerFailure({ message: payload }, "named_event");
        checkPrivate(raw, markers);
        throw new ResponseProtocolError("event_json");
      }
    }
    // Error payloads may contain private details. Drop the whole frame and
    // expose only the fixed error, not its fields or even its provider code.
    if (namedFailure || event?.type === "error" || event?.type === "response.failed" || isObject(event?.error)) {
      const reported = responseUsage(event?.response?.usage ?? event?.usage);
      usage = usage ? usage.map((value, index) => value ?? reported[index]) : reported;
      const family = namedFailure ? "named_event" : event.type === "error" ? "error_event" :
        event.type === "response.failed" ? "failed_event" : "error_envelope";
      throw providerFailure(event, family);
    }
    checkPrivate(raw, markers);
    if (event !== undefined) {
      event = checkedJson(payload, markers);
      if (event.type === "response.completed" || event.type === "response.incomplete") {
        if (terminal) throw new ResponseProtocolError("duplicate_terminal");
        if (!isObject(event.response)) throw new ResponseProtocolError("terminal_shape");
        timing.terminal = terminal = true;
        usage = responseUsage(event.response.usage);
      }
      inspect(event);
      checkOutput(event);
    }
    // Do not let a sentinel make the consumer stop before we have checked EOF.
    return raw && payload !== "[DONE]" ? raw + "\n\n" : "";
  }

  function acceptLine(text) {
    if (text === "") return flush();
    frame.push(text);
    const colon = text.indexOf(":");
    const field = colon < 0 ? text : text.slice(0, colon);
    const value = colon < 0 ? "" : text.slice(colon + 1).replace(/^ /, "");
    if (field === "data") data.push(value);
    if (field === "event") name = value;
    return "";
  }

  function appendBytes(bytes) {
    size += bytes.length;
    if (size > MAX_BODY) throw new ResponseProtocolError("frame_limit");
    if (bytes.length) fragments.push(bytes);
  }

  function decodeLine() {
    // CR and LF cannot appear inside UTF-8 multibyte sequences. Decode one
    // line at a time so a complete stop frame wins over corrupt later bytes.
    let text;
    try { text = decoder.decode(fragments.length === 1 ? fragments[0] : Buffer.concat(fragments)); }
    catch { throw new ResponseProtocolError("utf8"); }
    fragments = [];
    if (!firstLine) return text;
    firstLine = false;
    return text.replace(/^\uFEFF/, "");
  }

  return new ReadableStream({
    async pull(controller) {
      try {
        for (;;) {
          let chunk;
          try { chunk = await reader.read(); }
          catch { throw readFailure(timing.firstByte === undefined ? "read_before_bytes" : "read_after_bytes"); }
          const { done, value } = chunk;
          if (canceled) return;
          let ready = "";
          if (value?.length) {
            timing.firstByte ??= performance.now();
            let start = skipLf && value[0] === 10 ? 1 : 0;
            skipLf = false;
            for (let i = start; i < value.length; i++) {
              if (value[i] !== 13 && value[i] !== 10) continue;
              if (++size > MAX_BODY) throw new ResponseProtocolError("frame_limit");
              appendBytes(value.subarray(start, i));
              ready += acceptLine(decodeLine());
              if (value[i] === 13) {
                if (i + 1 === value.length) skipLf = true;
                else if (value[i + 1] === 10) i++;
              }
              start = i + 1;
            }
            appendBytes(value.subarray(start));
          }
          if (done) {
            // Validate leftover bytes but never dispatch an unterminated frame.
            const tail = fragments.length || frame.length;
            decodeLine();
            if (!terminal) throw new ResponseProtocolError(tail ? "undispatched_tail" : "missing_terminal");
            reportUsage(usage);
            complete();
            finish();
          }
          if (ready) controller.enqueue(encoder.encode(ready));
          if (done) controller.close();
          if (ready || done) return;
        }
      } catch (error) {
        if (canceled) return;
        finish();
        void reader.cancel().catch(() => {});
        if (error instanceof PrivacyRefusal) {
          controller.error(refuse("response", error.rule));
          return;
        }
        reportUsage(usage ?? responseUsage());
        // Only a failed HTTP read reaches the connection latch here. Never
        // propagate parser/guard exceptions, which can quote the provider data.
        if (error instanceof HostedProviderFailure) {
          controller.error(error.message === CONNECTION_FAILURE ? fail(error, timing) : stop(error, timing));
        } else {
          const safe = error instanceof ResponseProtocolError ? error : new ResponseProtocolError();
          controller.error(stop(safe, timing));
        }
      }
    },
    cancel() { canceled = true; finish(); return reader.cancel(); },
  });
}

function createTransport(config, { now = () => Date.now() / 1000, fetch = globalThis.fetch,
  budget, remaining = () => config.deadline_ms - Date.now(), resolve = resolveBinding, reportStop = () => {},
  reportComplete = () => {}, reportUsage = () => {}, reportPrivacy = () => {}, reportDiagnostic = () => {}, inspect = () => {},
  markerChannel, toolFree = false,
} = {}) {
  // A binding reused by a later fix phase may already need refreshing.
  let binding = validateBinding(config.binding, 0);
  const markers = [...new Set([binding.endpoint, binding.token, config.credential_ref, config.resolver,
    ...(markerChannel?.markers || [])])];
  let busy = false;
  let stopped, ordinal = 0;
  function report(error, timing) {
    reportStop(error.status === undefined ? error.message : `${error.message}: ${error.status}`);
    if (error.diagnostic) reportPrivacy(error.diagnostic);
    if (timing && error.reason) {
      const ended = performance.now();
      reportDiagnostic([timing.ordinal, error.reason, monotonicMs(timing.reserved, ended),
        timing.fetchStart === undefined ? null : monotonicMs(timing.fetchStart, ended),
        timing.firstByte === undefined ? null : monotonicMs(timing.firstByte, ended),
        timing.terminal, error.family ?? null, error.source ?? null]);
    }
  }
  function stop(error, timing) {
    if (!stopped) {
      stopped = error;
      report(stopped, timing);
    }
    return stopped;
  }
  const refuse = (direction, rule) => {
    const error = new PrivacyRefusal(rule);
    error.message = `hosted executor ${direction} refused by privacy check`;
    error.diagnostic = `hosted privacy refusal ${direction === "request" ? "request" : "stream_event"} ${rule}`;
    return stop(error);
  };
  const protocol = () => stop(new Error("hosted executor rejected an invalid request"));
  function fail(transportStop, timing) {
    if (stopped) return stopped;
    // Stop the local transport even if the ledger write fails.
    stopped = transportStop ?? new Error(CONNECTION_FAILURE);
    try {
      budget.latchFailure();
    } catch (error) {
      reportStop("hosted budget ledger could not record connection failure");
      // The caller rejects with the write error, even when reading a response stream.
      return error;
    }
    if (transportStop) report(transportStop, timing);
    return stopped;
  }
  return async function hostedFetch(input, init) {
    if (stopped) throw stopped;
    let request;
    try { request = new Request(input, init); } catch { throw protocol(); }
    if (request.method !== "POST" || request.url !== `${DUMMY_BASE}/responses` || busy) throw protocol();
    let state;
    try { state = budget.readState(); } catch { throw fail(); }
    if (state.connection_failure) throw new Error("hosted connection failure already latched");
    busy = true;
    const finish = () => { busy = false; };
    let body, payload;
    try {
      body = await request.text();
      if (stopped) throw stopped;
      if (body.length > MAX_BODY) throw protocol();
      payload = checkedJson(body, markers);
      if (payload?.model !== config.model.split("/")[1] || payload.stream !== true) throw protocol();
    } catch (error) {
      finish();
      throw error instanceof PrivacyRefusal ? refuse("request", error.rule) : protocol();
    }
    const deadlineError = () => new HostedProviderFailure(DEADLINE, undefined, "deadline", null, null);
    try {
      if (remaining() < 1) throw deadlineError();
      payload.max_output_tokens = config.max_tokens;
      payload.store = false;
      body = JSON.stringify(payload);
      const scoped = config.private_model_names?.length > 0;
      const privacyArgs = [config.privacy_script, ...(scoped ? ["--scoped"] : []), ...(config.denylist ? [config.denylist] : [])];
      const checked = spawnSync(config.python, privacyArgs, {
        input: scoped ? JSON.stringify({ payload, private_model_names: config.private_model_names }) : body,
        stdio: ["pipe", "ignore", "pipe"], encoding: "utf8", timeout: Math.max(1, Math.floor(remaining())), killSignal: "SIGKILL",
      });
      if (toolFree && remaining() < 1) throw deadlineError();
      if (checked.error || checked.status !== 0) {
        const rule = !checked.error && checked.status === 1 && checked.stderr?.length <= 96 &&
          REQUEST_REFUSAL.exec(checked.stderr)?.[1];
        throw new PrivacyRefusal(rule || "scan_failed");
      }
      if (binding.expires_at - now() <= REFRESH_SECONDS) {
        if (remaining() < 1) throw deadlineError();
        const next = resolve(config, now, Math.min(RESOLVER_TIMEOUT_MS, Math.max(1, Math.floor(remaining()))));
        if (next.endpoint !== binding.endpoint) throw invalidBinding();
        binding = next;
        if (!markers.includes(binding.token)) {
          markerChannel?.add(binding.token);
          markers.push(binding.token);
        }
        checkedJson(body, markers);
      }
      if (remaining() < 1) throw deadlineError();
    } catch (error) {
      finish();
      if (error instanceof PrivacyRefusal) throw refuse("request", error.rule);
      throw toolFree && (error.message === DEADLINE || remaining() < 1) ? stop(deadlineError()) : fail();
    }
    const reserved = performance.now();
    try {
      budget.reserveRequest();
    } catch {
      finish();
      stopped = new Error("hosted budget reservation failed");
      reportStop(stopped.message);
      throw stopped;
    }
    const timing = { ordinal: ++ordinal, reserved, terminal: false };
    try {
      const timeLeft = Math.floor(remaining());
      if (timeLeft < 1) throw toolFree ? deadlineError() : new Error("hosted deadline elapsed");
      const timer = AbortSignal.timeout(timeLeft);
      const signal = AbortSignal.any([request.signal, timer]);
      const readFailure = (reason) => toolFree && timer.aborted ? deadlineError() :
        new HostedProviderFailure(CONNECTION_FAILURE, undefined, reason, null, null);
      if (binding.expires_at <= now()) throw invalidBinding();
      let response;
      try {
        // Inspect the initial status only. Never follow a redirect or forward its Location.
        timing.fetchStart = performance.now();
        response = await fetch(binding.endpoint, {
          method: "POST", body, redirect: "manual", signal,
          headers: { authorization: `Bearer ${binding.token}`, "content-type": "application/json", accept: "text/event-stream" },
        });
      } catch {
        throw readFailure("fetch_rejected");
      }
      const rejection = httpFailure(response);
      if (rejection) {
        void response.body?.cancel().catch(() => {});
        throw rejection;
      }
      const type = response.headers.get("content-type") || "";
      if (!response.ok || !response.body || !/^text\/event-stream(?:;|$)/i.test(type)) {
        void response.body?.cancel().catch(() => {});
        throw new Error("hosted response refused");
      }
      return new Response(guardedStream(response.body, [...markers], finish, fail, refuse, stop, reportComplete, reportUsage,
        inspect, readFailure, timing), {
        status: response.status, headers: { "content-type": "text/event-stream" },
      });
    } catch (error) {
      finish();
      if (error instanceof HostedProviderFailure) {
        reportUsage(responseUsage());
        throw error.message === CONNECTION_FAILURE || error.message === AUTH_REJECTED ? fail(error, timing) : stop(error, timing);
      }
      throw fail();
    }
  };
}

function workerConfig() {
  const fd = Number(process.env.PI_BENCH_TOKEN_FD);
  if (!Number.isSafeInteger(fd) || fd < 3) throw invalidBinding();
  let config;
  try { config = JSON.parse(fs.readFileSync(fd, "utf8")); }
  finally { fs.closeSync(fd); delete process.env.PI_BENCH_TOKEN_FD; }
  return config;
}

function workerTransport(config, inspect) {
  let markerChannel;
  if (process.env.LOCALGAUGE_MARKER_FD !== undefined) {
    const fd = Number(process.env.LOCALGAUGE_MARKER_FD);
    delete process.env.LOCALGAUGE_MARKER_FD;
    if (!Number.isSafeInteger(fd) || fd < 3) throw invalidBinding();
    const markers = JSON.parse(fs.readFileSync(fd, "utf8"));
    if (!Array.isArray(markers) || markers.some((marker) => typeof marker !== "string" || !marker)) throw invalidBinding();
    markerChannel = { markers, add(token) {
      markers.push(token);
      if (markers.length > MAX_MARKERS || Buffer.byteLength(JSON.stringify(markers)) > MAX_MARKER_BYTES) throw invalidBinding();
      const update = JSON.stringify(token) + "\n";
      if (fs.writeSync(fd, update) !== update.length) throw invalidBinding();
    } };
  }
  // Suppress the frontier fetch wrapper; this transport owns all reservations.
  process.env.LOCALGAUGE_HOSTED_TRANSPORT = "1";
  const budget = require("./pi_frontier_budget.cjs");
  budget.readState();
  return createTransport(config, {
    budget, inspect, markerChannel, toolFree: inspect !== undefined, reportStop: (reason) => fs.writeSync(2, reason + "\n"),
    reportComplete: () => fs.writeSync(2, "hosted Responses request completed\n"),
    reportUsage: (usage) => fs.writeSync(2, "hosted Responses usage " + JSON.stringify(usage) + "\n"),
    reportPrivacy: (line) => fs.writeSync(2, line + "\n"),
    reportDiagnostic: (diagnostic) => fs.writeSync(2, "hosted Responses stop " + JSON.stringify(diagnostic) + "\n"),
  });
}

module.exports = { createTransport, DUMMY_BASE, resolveBinding, workerConfig, workerTransport,
  PrivacyRefusal, ResponseProtocolError };

if (require.main === module) {
  try {
    const config = JSON.parse(fs.readFileSync(0, "utf8"));
    process.stdout.write(JSON.stringify(resolveBinding(config, () => Date.now() / 1000)));
  } catch {
    process.exitCode = 1; // No resolver diagnostics, endpoint or credential in logs.
  }
} else if (process.env.LOCALGAUGE_HOSTED_TRANSPORT === "1") {
  try {
    const fetch = workerTransport(workerConfig());
    // Guard this boundary even if Pi assigns a provider fetch implementation.
    Object.defineProperty(globalThis, "fetch", { get: () => fetch, set() {} });
  } catch {
    process.stderr.write("hosted Responses transport initialization failed\n");
    process.exit(1);
  }
}
