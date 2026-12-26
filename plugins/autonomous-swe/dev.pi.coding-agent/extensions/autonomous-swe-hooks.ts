import { spawnSync } from "node:child_process";
import { existsSync, readdirSync, realpathSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

/**
 * Thin Pi Coding Agent extension adapter for autonomous-swe (v2.0.0).
 *
 * Includes sub-millisecond Node fast-path filters so repos without an active
 * `.agent/runs/` directory and ordinary source-file post-writes never spawn
 * Python subprocesses, while still delegating all policy logic to
 * `<plugin-root>/hooks/*.py` with zero duplicated rules.
 */

const SHELL_TOOLS = new Set(["bash", "run_command", "shell", "exec_command", "terminal"]);
const EDIT_TOOLS = new Set([
  "edit",
  "write",
  "multiedit",
  "edit_file",
  "write_file",
  "write_to_file",
  "replace_file_content",
  "multi_replace_file_content",
]);

function findRepoRootFast(startDir: string): string | null {
  let cur = resolve(startDir || process.cwd());
  const norm = cur.replace(/\\/g, "/");
  const wtMarker = "/.agent/worktrees/";
  const wtIdx = norm.indexOf(wtMarker);
  if (wtIdx > 0) {
    const mainCandidate = norm.slice(0, wtIdx);
    if (existsSync(join(mainCandidate, ".agent")) || existsSync(join(mainCandidate, ".git"))) {
      return mainCandidate;
    }
  }
  for (let i = 0; i < 20; i++) {
    if (existsSync(join(cur, ".git")) || existsSync(join(cur, ".agent"))) {
      return cur;
    }
    const parent = dirname(cur);
    if (parent === cur) break;
    cur = parent;
  }
  return null;
}

function hasRepoSetupFast(cwd: string): boolean {
  const root = findRepoRootFast(cwd);
  if (!root) return false;
  return existsSync(join(root, ".agent", "repo-profile.yaml")) || existsSync(join(root, ".agent", "runs"));
}

function hasActiveRunsDirFast(cwd: string): boolean {
  const root = findRepoRootFast(cwd);
  if (!root) return false;
  const runsDir = join(root, ".agent", "runs");
  if (!existsSync(runsDir)) return false;
  try {
    return readdirSync(runsDir).length > 0;
  } catch {
    return false;
  }
}

function extractEditedPath(input: Record<string, unknown>): string {
  for (const k of ["file_path", "filePath", "path", "Path", "TargetFile"]) {
    const v = input[k];
    if (typeof v === "string" && v.trim()) return v.trim();
  }
  return "";
}

function needsPostWriteSync(filePath: string): boolean {
  if (!filePath) return false;
  const norm = filePath.replace(/\\/g, "/");
  if (norm.includes("/.agent/runs/") || norm.startsWith(".agent/runs/")) return true;
  if (norm.endsWith(".mmd") || norm.endsWith(".mermaid") || norm.includes("/diagrams/") || norm.includes("/docs/architecture/")) {
    return true;
  }
  return false;
}

function resolvePluginRoot(): string {
  if (process.env.AUTONOMOUS_SWE_PLUGIN_ROOT) {
    return resolve(process.env.AUTONOMOUS_SWE_PLUGIN_ROOT);
  }
  const realFile = realpathSync(fileURLToPath(import.meta.url));
  // <plugin-root>/dev.pi.coding-agent/extensions/autonomous-swe-hooks.ts
  return resolve(dirname(realFile), "../..");
}

function runPythonHook(
  scriptName: string,
  payload: Record<string, unknown>,
  timeoutMs = 15_000,
): { status: number; stdout: string; stderr: string } {
  const scriptPath = resolve(resolvePluginRoot(), "hooks", scriptName);
  const res = spawnSync("python3", [scriptPath], {
    input: JSON.stringify(payload),
    encoding: "utf8",
    timeout: timeoutMs,
  });
  return {
    status: res.status ?? 0,
    stdout: (res.stdout ?? "").trim(),
    stderr: (res.stderr ?? "").trim(),
  };
}

function parseBlockReason(stderr: string): string {
  try {
    const parsed = JSON.parse(stderr) as { reason?: string };
    if (parsed.reason) return parsed.reason;
  } catch {
    // Fall through to raw stderr
  }
  return stderr || "[autonomous-swe] Blocked by PreToolUse policy hook.";
}

function parseAdditionalContext(stdout: string): string | null {
  if (!stdout) return null;
  try {
    const parsed = JSON.parse(stdout) as {
      hookSpecificOutput?: { additionalContext?: string };
    };
    return parsed.hookSpecificOutput?.additionalContext ?? null;
  } catch {
    return null;
  }
}

export default function autonomousSweHooks(pi: ExtensionAPI): void {
  pi.on("session_start", async (_event, ctx) => {
    const cwd = ctx.cwd ?? process.cwd();
    if (!hasRepoSetupFast(cwd) && process.env.AUTONOMOUS_SWE_ALWAYS_CHECK !== "1") {
      return;
    }
    const res = runPythonHook("session_start.py", { cwd }, 10_000);
    const notice = parseAdditionalContext(res.stdout);
    if (notice && ctx.ui?.notify) {
      ctx.ui.notify(notice, "info");
    }
  });

  pi.on("tool_call", async (event, ctx) => {
    const toolName = String(event.toolName ?? "").toLowerCase();
    if (!SHELL_TOOLS.has(toolName) && !EDIT_TOOLS.has(toolName)) {
      return undefined;
    }
    const cwd = ctx.cwd ?? process.cwd();
    if (!hasActiveRunsDirFast(cwd)) {
      return undefined;
    }

    const payload = {
      tool_name: toolName,
      tool_input: (event.input ?? {}) as Record<string, unknown>,
      cwd,
    };

    if (SHELL_TOOLS.has(toolName)) {
      const res = runPythonHook("pre_bash_guard.py", payload, 10_000);
      if (res.status === 2) {
        return { block: true, reason: parseBlockReason(res.stderr) };
      }
    } else if (EDIT_TOOLS.has(toolName)) {
      const res = runPythonHook("pre_edit_guard.py", payload, 10_000);
      if (res.status === 2) {
        return { block: true, reason: parseBlockReason(res.stderr) };
      }
    }
    return undefined;
  });

  pi.on("tool_result", async (event, ctx) => {
    const toolName = String(event.toolName ?? "").toLowerCase();
    if (!EDIT_TOOLS.has(toolName)) return undefined;

    const cwd = ctx.cwd ?? process.cwd();
    if (!hasActiveRunsDirFast(cwd)) return undefined;

    const toolInput = (event.input ?? {}) as Record<string, unknown>;
    const targetPath = extractEditedPath(toolInput);
    if (!needsPostWriteSync(targetPath)) return undefined;

    const res = runPythonHook(
      "post_write_sync.py",
      {
        tool_name: toolName,
        tool_input: toolInput,
        cwd,
      },
      30_000,
    );
    const note = parseAdditionalContext(res.stdout);
    if (note && ctx.ui?.notify) {
      ctx.ui.notify(note, note.includes("FAILED") ? "warning" : "info");
    }
    return undefined;
  });
}
