/* Transparent fetch recorder loaded only by benchmarked Pi subprocesses. */
const fs = require("node:fs");

let passthroughFetch = globalThis.fetch;
const target = (process.env.PI_BENCH_SERVER_URL || "").replace(/\/$/, "");
const capturePath = process.env.PI_BENCH_CAPTURE;
const tokenFdText = process.env.PI_BENCH_TOKEN_FD;
let benchmarkApiKey = process.env.PI_BENCH_API_KEY;
if (tokenFdText) {
  const tokenFd = Number(tokenFdText);
  if (!Number.isSafeInteger(tokenFd) || tokenFd < 0) throw new Error("PI_BENCH_TOKEN_FD is invalid");
  benchmarkApiKey = fs.readFileSync(tokenFd, "utf8").trimEnd();
  fs.closeSync(tokenFd);
}
delete process.env.PI_BENCH_TOKEN_FD;
delete process.env.PI_BENCH_API_KEY;
if (benchmarkApiKey && process.env.PI_LOCAL_API_KEY === benchmarkApiKey) {
  process.env.PI_LOCAL_API_KEY = "local";
}
const usesResponses = process.env.PI_LOCAL_API === "openai-responses";
const apiPath = usesResponses ? "/responses" : "/chat/completions";
const targetEndpoint = target ? `${target}${apiPath}` : "";
const MAX_CAPTURE_BYTES = 4 * 1024 * 1024;
const MAX_PENDING_FRAME_BYTES = 256 * 1024;
let inferenceRequestCount = 0;

function redactCapturedValue(value) {
  if (!benchmarkApiKey) return value;
  if (typeof value === "string") return value.replaceAll(benchmarkApiKey, "[REDACTED]");
  if (Array.isArray(value)) return value.map(redactCapturedValue);
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.entries(value).map(([name, child]) => [name, redactCapturedValue(child)]));
  }
  return value;
}

function record(value) {
  if (!capturePath) return;
  try {
    fs.appendFileSync(capturePath, `${JSON.stringify(redactCapturedValue(value))}\n`, { mode: 0o600 });
  } catch {
    process.stderr.write("Benchmark capture write failed\n");
  }
}

function overrideRequestBody(text) {
  if (!text) return text;
  let body;
  try {
    body = JSON.parse(text);
  } catch {
    return text;
  }
  const maxTokens = Number(process.env.PI_BENCH_MAX_TOKENS);
  const temperature = Number(process.env.PI_BENCH_TEMPERATURE);
  if (Number.isSafeInteger(maxTokens) && maxTokens > 0) {
    if (usesResponses) {
      body.max_output_tokens = maxTokens;
    } else if (Object.hasOwn(body, "max_completion_tokens")) {
      body.max_completion_tokens = maxTokens;
      delete body.max_tokens;
    } else {
      body.max_tokens = maxTokens;
    }
  }
  if (Number.isFinite(temperature)) body.temperature = temperature;
  if (process.env.PI_BENCH_CACHE_PROMPT === "first-cold") {
    inferenceRequestCount += 1;
    body.cache_prompt = inferenceRequestCount === 1 ? false : true;
  } else if (process.env.PI_BENCH_CACHE_PROMPT === "false") {
    body.cache_prompt = false;
  } else if (process.env.PI_BENCH_CACHE_PROMPT === "true") {
    body.cache_prompt = true;
  }
  return JSON.stringify(body);
}

function sameEndpoint(actual, expected) {
  const actualUrl = new URL(actual);
  const expectedUrl = new URL(expected);
  return actualUrl.origin === expectedUrl.origin && actualUrl.pathname === expectedUrl.pathname;
}

function eventHasToken(event) {
  if (!event || typeof event !== "object" || Array.isArray(event)) return false;
  for (const choice of event.choices || []) {
    if (!choice || typeof choice !== "object") continue;
    const delta = choice.delta || {};
    if (typeof delta.content === "string" && delta.content.length > 0) return true;
    if (typeof delta.reasoning_content === "string" && delta.reasoning_content.length > 0) return true;
    if (typeof choice.text === "string" && choice.text.length > 0) return true;
    for (const toolCall of delta.tool_calls || []) {
      const functionCall = toolCall?.function || {};
      if (typeof functionCall.name === "string" && functionCall.name.length > 0) return true;
      if (typeof functionCall.arguments === "string" && functionCall.arguments.length > 0) return true;
    }
  }
  return false;
}

function normalizeSseLineEndings(text, final = false) {
  let normalized = "";
  for (let index = 0; index < text.length; index += 1) {
    const character = text[index];
    if (character !== "\r") {
      normalized += character;
      continue;
    }
    if (text[index + 1] === "\n") {
      normalized += "\n";
      index += 1;
    } else if (index + 1 < text.length || final) {
      normalized += "\n";
    } else {
      normalized += "\r";
    }
  }
  return normalized;
}

function inspectSse(buffer) {
  const events = [];
  let boundary = buffer.indexOf("\n\n");
  while (boundary >= 0) {
    const block = buffer.slice(0, boundary);
    buffer = buffer.slice(boundary + 2);
    const data = block
      .split("\n")
      .filter((line) => line.startsWith("data:"))
      .map((line) => line.slice(5).trimStart())
      .join("\n");
    if (!data || data === "[DONE]") {
      boundary = buffer.indexOf("\n\n");
      continue;
    }
    try {
      events.push(JSON.parse(data));
    } catch {
      // A malformed event is retained in response_text but cannot yield token timing.
    }
    boundary = buffer.indexOf("\n\n");
  }
  return { buffer, events };
}

async function benchmarkFetch(input, init) {
    let request = new Request(input, init);
    let redirected = false;
    if (!sameEndpoint(request.url, targetEndpoint)) {
      const isCompletion = new URL(request.url).pathname.endsWith(apiPath);
      if (process.env.PI_BENCH_REDIRECT !== "1" || !isCompletion) {
        return passthroughFetch(input, init);
      }
      request = new Request(targetEndpoint, request);
      redirected = true;
    }

    const originalBody = await request.clone().text();
    const body = overrideRequestBody(originalBody);
    const headers = new Headers(request.headers);
    headers.delete("content-length");
    if (redirected) {
      for (const credentialHeader of [
        "authorization",
        "proxy-authorization",
        "api-key",
        "x-api-key",
        "ocp-apim-subscription-key",
      ]) {
        headers.delete(credentialHeader);
      }
    }
    if (benchmarkApiKey) {
      headers.set("authorization", `Bearer ${benchmarkApiKey}`);
    }
    request = new Request(request, { body: body || undefined, headers, redirect: "error" });

    const started = Date.now();
    let response;
    try {
      // Any fetch implementation must accept primitive args; handing a Request
      // object to a foreign fetch (pi overrides globalThis.fetch) dies on realm checks.
      response = await passthroughFetch(request.url, {
        method: request.method,
        headers,
        body: body || undefined,
        signal: request.signal,
        redirect: "error",
      });
    } catch (error) {
      record({
        url: request.url,
        request_body: originalBody,
        overridden_request_body: body,
        response_status: null,
        wall_milliseconds: Date.now() - started,
        error: String(error),
      });
      throw error;
    }
    const clone = response.clone();
    void (async () => {
      const chunks = [];
      const decoder = new TextDecoder();
      let eventBuffer = "";
      let capturedBytes = 0;
      let captureTruncated = false;
      let firstTokenMilliseconds = null;
      try {
        const reader = clone.body?.getReader();
        if (!reader) throw new Error("capture response has no body");
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          const remaining = MAX_CAPTURE_BYTES - capturedBytes;
          const chunk = Buffer.from(value);
          chunks.push(chunk.subarray(0, Math.max(0, remaining)));
          capturedBytes += Math.min(chunk.length, Math.max(0, remaining));
          if (chunk.length > remaining) {
            captureTruncated = true;
          }
          if (firstTokenMilliseconds === null && !captureTruncated) {
            eventBuffer += decoder.decode(value, { stream: true });
            eventBuffer = normalizeSseLineEndings(eventBuffer);
            if (eventBuffer.length > MAX_PENDING_FRAME_BYTES) {
              eventBuffer = "";
              captureTruncated = true;
            }
            const inspected = inspectSse(eventBuffer);
            eventBuffer = inspected.buffer;
            if (inspected.events.some(eventHasToken)) {
              firstTokenMilliseconds = Date.now() - started;
            }
          }
          if (captureTruncated) {
            await reader.cancel();
            break;
          }
        }
        if (firstTokenMilliseconds === null && !captureTruncated) {
          eventBuffer = normalizeSseLineEndings(eventBuffer + decoder.decode(), true);
          const inspected = inspectSse(eventBuffer);
          if (inspected.events.some(eventHasToken)) {
            firstTokenMilliseconds = Date.now() - started;
          }
        }
        record({
          url: request.url,
          request_body: originalBody,
          overridden_request_body: body,
          response_status: response.status,
          response_text: Buffer.concat(chunks).toString("utf8"),
          capture_truncated: captureTruncated,
          wall_milliseconds: Date.now() - started,
          time_to_first_token_milliseconds: firstTokenMilliseconds,
        });
      } catch (error) {
        record({
          url: request.url,
          request_body: originalBody,
          overridden_request_body: body,
          response_status: response.status,
          wall_milliseconds: Date.now() - started,
          error: String(error),
        });
      }
    })();
    return response;
}

let fetchGuardInstalled = false;
function installFetchRecorder() {
  if (fetchGuardInstalled) return;
  passthroughFetch = globalThis.fetch;
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, "fetch");
  Object.defineProperty(globalThis, "fetch", {
    configurable: true,
    enumerable: descriptor?.enumerable ?? true,
    get: () => benchmarkFetch,
    set(nextFetch) {
      if (nextFetch !== benchmarkFetch) passthroughFetch = nextFetch;
    },
  });
  fetchGuardInstalled = true;
}

if (typeof passthroughFetch === "function" && target && capturePath) {
  installFetchRecorder();
}
