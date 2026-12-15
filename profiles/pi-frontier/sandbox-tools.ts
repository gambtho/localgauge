/** Route Pi's model-visible tools through the evaluation bwrap boundary. */

import { spawn } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import {
  type BashOperations,
  createBashTool,
  createEditTool,
  createReadTool,
  createWriteTool,
  type EditOperations,
  type ReadOperations,
  type WriteOperations,
} from "@earendil-works/pi-coding-agent";

const PROFILE_DIR = path.dirname(fileURLToPath(import.meta.url));
const SANDBOX = path.join(PROFILE_DIR, "sandbox.py");
const GUEST_WORKSPACE = "/workspace";

function isInside(root: string, value: string): boolean {
  const relative = path.relative(root, value);
  return relative === "" || (relative !== ".." && !relative.startsWith(`..${path.sep}`) && !path.isAbsolute(relative));
}

function toGuestPath(taskDir: string, value: string): string {
  if (isInside(taskDir, value)) {
    const relative = path.relative(taskDir, value);
    return relative ? path.posix.join(GUEST_WORKSPACE, relative.split(path.sep).join(path.posix.sep)) : GUEST_WORKSPACE;
  }
  return path.isAbsolute(value) ? path.posix.normalize(value.split(path.sep).join(path.posix.sep)) : path.posix.resolve(GUEST_WORKSPACE, value.split(path.sep).join(path.posix.sep));
}

function requiredPath(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is required for the pi-frontier sandbox extension`);
  return path.resolve(value);
}

function sandboxArgs(taskDir: string, stateDir: string, command: string[]): string[] {
  const args = [SANDBOX, "--task-dir", taskDir, "--state-dir", stateDir];
  if (process.env.PI_FRONTIER_MODULE_CACHE) {
    args.push("--module-cache", process.env.PI_FRONTIER_MODULE_CACHE);
  }
  if (process.env.PI_FRONTIER_STDLIB_ONLY === "1") args.push("--stdlib-only");
  return [...args, "--", ...command];
}

function runSandbox(
  taskDir: string,
  stateDir: string,
  command: string[],
  options: { input?: string | Buffer; signal?: AbortSignal } = {},
): Promise<{ stdout: Buffer; stderr: Buffer; exitCode: number }> {
  return new Promise((resolve, reject) => {
    const child = spawn("python3", sandboxArgs(taskDir, stateDir, command), {
      cwd: taskDir,
      env: process.env,
      stdio: ["pipe", "pipe", "pipe"],
    });
    const stdout: Buffer[] = [];
    const stderr: Buffer[] = [];
    child.stdout.on("data", (chunk: Buffer) => stdout.push(chunk));
    child.stderr.on("data", (chunk: Buffer) => stderr.push(chunk));
    let timeoutError: Error | undefined;
    const abort = () => child.kill("SIGKILL");
    const timeout = setTimeout(() => {
      timeoutError = new Error("sandbox file operation timed out");
      child.kill("SIGKILL");
    }, 120_000);
    options.signal?.addEventListener("abort", abort, { once: true });
    child.on("error", (error) => {
      clearTimeout(timeout);
      options.signal?.removeEventListener("abort", abort);
      reject(error);
    });
    child.on("close", (code) => {
      clearTimeout(timeout);
      options.signal?.removeEventListener("abort", abort);
      if (timeoutError) reject(timeoutError);
      else resolve({ stdout: Buffer.concat(stdout), stderr: Buffer.concat(stderr), exitCode: code ?? 128 });
    });
    if (options.input !== undefined) child.stdin.end(options.input);
    else child.stdin.end();
  });
}

async function requiredOutput(
  taskDir: string,
  stateDir: string,
  command: string[],
  options: { input?: string | Buffer } = {},
): Promise<Buffer> {
  const result = await runSandbox(taskDir, stateDir, command, options);
  if (result.exitCode !== 0) {
    const detail = result.stderr.toString("utf8").trim();
    throw new Error(detail || `sandbox command failed with ${result.exitCode}: ${JSON.stringify(command)}`);
  }
  return result.stdout;
}

function readOperations(taskDir: string, stateDir: string): ReadOperations {
  return {
    readFile: (filePath) => requiredOutput(taskDir, stateDir, ["/bin/cat", "--", toGuestPath(taskDir, filePath)]),
    access: async (filePath) => {
      await requiredOutput(taskDir, stateDir, ["/usr/bin/test", "-r", toGuestPath(taskDir, filePath)]);
    },
    detectImageMimeType: async (filePath) => {
      const extension = path.posix.extname(toGuestPath(taskDir, filePath)).toLowerCase();
      if (extension === ".png") return "image/png";
      if (extension === ".jpg" || extension === ".jpeg") return "image/jpeg";
      if (extension === ".gif") return "image/gif";
      if (extension === ".webp") return "image/webp";
      return null;
    },
  };
}

function writeOperations(taskDir: string, stateDir: string): WriteOperations {
  return {
    writeFile: async (filePath, content) => {
      await requiredOutput(
        taskDir,
        stateDir,
        [
          "python3",
          "-c",
          "import pathlib,sys; pathlib.Path(sys.argv[1]).write_bytes(sys.stdin.buffer.read())",
          toGuestPath(taskDir, filePath),
        ],
        { input: content },
      );
    },
    mkdir: async (directory) => {
      await requiredOutput(taskDir, stateDir, ["/bin/mkdir", "-p", "--", toGuestPath(taskDir, directory)]);
    },
  };
}

function editOperations(taskDir: string, stateDir: string): EditOperations {
  const reader = readOperations(taskDir, stateDir);
  const writer = writeOperations(taskDir, stateDir);
  return {
    readFile: reader.readFile,
    writeFile: writer.writeFile,
    access: async (filePath) => {
      const guestPath = toGuestPath(taskDir, filePath);
      await requiredOutput(taskDir, stateDir, ["/usr/bin/test", "-r", guestPath, "-a", "-w", guestPath]);
    },
  };
}

function bashOperations(taskDir: string, stateDir: string): BashOperations {
  return {
    exec: async (command, _cwd, { onData, signal, timeout }) => {
      const child = spawn(
        "python3",
        sandboxArgs(taskDir, stateDir, ["/bin/bash", "-lc", command]),
        { cwd: taskDir, env: process.env, stdio: ["ignore", "pipe", "pipe"] },
      );
      let timedOut = false;
      let killedBySignal = false;
      const kill = (reason: "timeout" | "abort") => {
        if (reason === "timeout") timedOut = true;
        else killedBySignal = true;
        child.kill("SIGKILL");
      };
      const onAbort = () => kill("abort");
      signal?.addEventListener("abort", onAbort, { once: true });
      const timer = timeout && timeout > 0 ? setTimeout(() => kill("timeout"), timeout * 1000) : undefined;
      child.stdout.on("data", (chunk: Buffer) => onData(chunk));
      child.stderr.on("data", (chunk: Buffer) => onData(chunk));
      const exitCode = await new Promise<number>((resolve, reject) => {
        child.on("error", reject);
        child.on("close", (code) => resolve(code ?? 128));
      });
      if (timer) clearTimeout(timer);
      signal?.removeEventListener("abort", onAbort);
      if (killedBySignal) throw new Error("aborted");
      if (timedOut) throw new Error(`timeout:${timeout}`);
      return { exitCode };
    },
  };
}

export default function (pi: ExtensionAPI) {
  const taskDir = path.resolve(process.cwd());
  const stateDir = requiredPath("PI_FRONTIER_STATE_DIR");
  if (taskDir === stateDir || isInside(taskDir, stateDir) || isInside(stateDir, taskDir)) {
    throw new Error("frontier task and state directories must not overlap");
  }

  const read = createReadTool(GUEST_WORKSPACE, { operations: readOperations(taskDir, stateDir) });
  const edit = createEditTool(GUEST_WORKSPACE, { operations: editOperations(taskDir, stateDir) });
  const write = createWriteTool(GUEST_WORKSPACE, { operations: writeOperations(taskDir, stateDir) });
  const bash = createBashTool(GUEST_WORKSPACE, {
    operations: bashOperations(taskDir, stateDir),
    exposeSessionEnvironment: false,
  });

  pi.registerTool(read);
  pi.registerTool(edit);
  pi.registerTool(write);
  pi.registerTool(bash);

  pi.on("before_agent_start", async (event) => {
    const options = event.systemPromptOptions;
    options.contextFiles = options.contextFiles
      .filter((entry) => isInside(taskDir, path.resolve(entry.path)))
      .map((entry) => ({ ...entry, path: toGuestPath(taskDir, path.resolve(entry.path)) }));
    // Pi normally renders its host package paths here. Its docs are not
    // mounted for the solver (and planner/reviewer turns have no tools).
    options.sections.docs = "Pi documentation is not available in this run.";
    options.sections.cwd = `${GUEST_WORKSPACE} (bwrap tool sandbox)`;
    // Pi 1.9.1 and later name the model here. A hosted model's wire name can be private,
    // and the request check refuses it anywhere but the payload's `model` field.
    if (process.env.LOCALGAUGE_HOSTED_TRANSPORT === "1" && options.model) {
      options.sections.model = "The model is not named in this run.";
    }
  });
}
