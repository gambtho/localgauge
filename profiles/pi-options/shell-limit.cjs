// Limits shell commands the model gave no limit. Off unless --shell-limit-seconds is given: docs/pi-options.md.
const SETTING = "LOCALGAUGE_SHELL_LIMIT_SECONDS";
const limitSeconds = Number(process.env[SETTING]);
delete process.env[SETTING]; // The model's shell commands inherit this environment.

function report(event) {
  process.stderr.write(`localgauge-option ${JSON.stringify({ option: "shell_limit", ...event })}\n`);
}

module.exports = function shellLimit(pi) {
  if (!(limitSeconds > 0)) throw new Error(`${SETTING} must be a positive number`);
  const limited = new Map();

  pi.on("session_start", () => report({ event: "loaded" }));

  pi.on("tool_call", (event) => {
    try {
      if (event.toolName !== "bash" || event.input.timeout !== undefined) return;
      event.input.timeout = limitSeconds;
      limited.set(event.toolCallId, performance.now());
      report({ event: "set" });
    } catch (error) {
      // Pi turns this into a failed command without saying so on stderr.
      report({ event: "error", message: String(error) });
      throw error;
    }
  });

  pi.on("tool_result", (event) => {
    const started = limited.get(event.toolCallId);
    if (started === undefined || !event.isError) return;
    // A command can print Pi's timeout message itself, so the time must have passed too.
    const message = `Command timed out after ${limitSeconds} seconds`;
    if (performance.now() - started >= limitSeconds * 1000
        && event.content.some((block) => block.type === "text" && block.text.includes(message))) {
      report({ event: "reached" });
    }
  });
};
