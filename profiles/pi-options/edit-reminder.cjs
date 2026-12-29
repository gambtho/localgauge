// Reminds the model once to start editing. Off unless --edit-reminder-seconds is given: docs/pi-options.md.
const fs = require("node:fs");
const path = require("node:path");

const SETTING = "LOCALGAUGE_EDIT_REMINDER_SECONDS";
const limitSeconds = Number(process.env[SETTING]);
delete process.env[SETTING]; // The model's shell commands inherit this environment.

function report(event) {
  process.stderr.write(`localgauge-option ${JSON.stringify({ option: "edit_reminder", ...event })}\n`);
}

// ctime moves on every change to a file, even when a command restores its mtime.
function changeTime(file) {
  try {
    return fs.lstatSync(file).ctimeMs;
  } catch (error) {
    // The file is gone, or a file has taken the place of its folder.
    if (error.code === "ENOENT" || error.code === "ENOTDIR") return undefined;
    throw error;
  }
}

function filesBelow(folder) {
  return fs.readdirSync(folder, { withFileTypes: true }).flatMap((entry) => {
    const file = path.join(folder, entry.name);
    if (entry.isDirectory()) return entry.name === ".git" ? [] : filesBelow(file);
    return [file];
  });
}

module.exports = function editReminder(pi) {
  if (!(limitSeconds > 0)) throw new Error(`${SETTING} must be a positive number`);
  let started;
  let existing;
  let checked = false;

  pi.on("session_start", (_event, ctx) => {
    existing = filesBelow(ctx.cwd).map((file) => [file, changeTime(file)]);
    started = performance.now();
    report({ event: "loaded" });
  });

  pi.on("tool_result", (event) => {
    const seconds = (performance.now() - started) / 1000;
    if (checked || seconds < limitSeconds) return undefined;
    checked = true;
    const edited = existing.some(([file, time]) => changeTime(file) !== time);
    report({ event: "checked", seconds: Math.round(seconds * 10) / 10, edited });
    if (edited) return undefined;
    const used = seconds < 120 ? `${Math.round(seconds)} seconds` : `${Math.round(seconds / 60)} minutes`;
    const text = `Reminder: about ${used} of the limited time for this task have passed, and none of the project's `
      + "existing files has changed. Make the smallest change that could work now, then test it.";
    return { content: [...event.content, { type: "text", text }] };
  });
};
