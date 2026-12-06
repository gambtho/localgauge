/* Single-turn Responses client: no agent, workspace access, tools or extensions. */
const fs = require("node:fs");
const { DUMMY_BASE, workerConfig, workerTransport, PrivacyRefusal, ResponseProtocolError } =
  require("./pi_hosted_responses.cjs");

const MAX_FINAL_BYTES = 1024 * 1024;
const EVENTS = new Set([
  "response.created", "response.queued", "response.in_progress", "response.completed",
  "response.output_item.added", "response.output_item.done", "response.content_part.added",
  "response.content_part.done", "response.output_text.delta", "response.output_text.done",
  "response.output_text.annotation.added", "response.reasoning_summary_part.added",
  "response.reasoning_summary_part.done", "response.reasoning_summary_text.delta",
  "response.reasoning_summary_text.done", "response.reasoning_text.delta", "response.reasoning_text.done",
]);

function inspectItem(item) {
  if (item?.type === "reasoning") return [];
  if (item?.type !== "message" || item.role !== "assistant" || !Array.isArray(item.content)) {
    throw new ResponseProtocolError();
  }
  return item.content.map((part) => {
    if (part?.type === "refusal") throw new PrivacyRefusal();
    if (part?.type !== "output_text" || typeof part.text !== "string") throw new ResponseProtocolError();
    return part.text;
  });
}

async function main() {
  let finalText;
  function inspect(event) {
    if (event.type?.startsWith?.("response.refusal.") || event.part?.type === "refusal") throw new PrivacyRefusal();
    if (!EVENTS.has(event.type)) throw new ResponseProtocolError();
    if (event.type.startsWith("response.output_item.")) inspectItem(event.item);
    if (event.type.startsWith("response.content_part.") && event.part?.type !== "output_text") {
      throw new ResponseProtocolError();
    }
    const output = event.response?.output;
    if (output !== undefined && !Array.isArray(output)) throw new ResponseProtocolError();
    const text = output?.flatMap(inspectItem).join("");
    if (event.type === "response.completed") {
      if (event.response.status !== "completed" || !text?.trim() || Buffer.byteLength(text) > MAX_FINAL_BYTES) {
        throw new ResponseProtocolError();
      }
      finalText = text;
    }
  }
  const config = workerConfig();
  const fetch = workerTransport(config, inspect);
  const response = await fetch(DUMMY_BASE + "/responses", { method: "POST", body: JSON.stringify({
    model: config.model.split("/")[1], input: fs.readFileSync(0, "utf8"), stream: true, tools: [],
  }) });
  // Drain through checked EOF; do not publish text after a late error or refusal.
  for await (const _ of response.body) { /* transport validates every frame */ }
  process.stdout.write(finalText);
}

main().catch(() => { process.exitCode = 1; }); // Never echo provider data or binding failures.
