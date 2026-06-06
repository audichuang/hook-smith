# Blocking & output contract

This is the reference that prevents the most common silent failure: **using the wrong
intervention channel for an event.** A hook that picks the wrong channel produces no error —
it just never blocks. Read the relevant row before writing or reviewing any blocking hook.

## Table of contents
- [Exit codes](#exit-codes)
- [How each event blocks](#how-each-event-blocks)
- [stdin: what the hook receives](#stdin-what-the-hook-receives)
- [stdout: the JSON the hook may emit](#stdout-the-json-the-hook-may-emit)
- [Environment variables](#environment-variables)

## Exit codes

These are universal across all `command`-type hooks:

| Exit code | Meaning |
|-----------|---------|
| `0` | Success. Claude parses **stdout** as JSON (if any). stderr is discarded. |
| `2` | **Blocking** error. The operation is blocked and **stderr** is fed back to Claude as the reason. |
| other (1, 3…) | **Non-blocking** error. Execution continues; stderr only shows in verbose mode (Ctrl+O). |

Consequences that bite people:
- On **exit 0, stderr is thrown away** — so a "warning" printed to stderr is invisible to Claude. If you want Claude to see context without blocking, emit it as JSON `additionalContext` (see below), or log to a file for yourself.
- **`exit 1` does not block.** People reach for `exit 1` expecting it to stop an action; it is treated as a generic non-blocking error. Use `exit 2`.
- On **exit 2 you must write the reason to stderr.** With empty stderr, Claude shows "No stderr output" and has nothing to act on.

## How each event blocks

The channel differs by event. This is the #1 gotcha.

| Event | How to block / intervene | What does NOT work |
|-------|--------------------------|--------------------|
| `PreToolUse` | `exit 2` + stderr, **or** stdout `hookSpecificOutput.permissionDecision` = `"deny"` / `"ask"` | top-level `{"decision":"block"}` is **ignored** |
| `UserPromptSubmit` | stdout `{"decision":"block","reason":"…"}` (exit 0) | — (exit 2 also surfaces but the JSON form is canonical) |
| `PostToolUse` | stdout `{"decision":"block","reason":"…"}` (exit 0) | `permissionDecision` (that's a PreToolUse field) |
| `Stop` / `SubagentStop` | stdout `{"decision":"block","reason":"…"}`, or a `prompt`-type hook returning `{"decision":"approve"...}` | — |
| `PermissionRequest` | stdout `hookSpecificOutput.decision = {"behavior":"allow"|"deny", …}` | top-level `decision` |
| `ConfigChange`, `UserPromptExpansion` | stdout `{"decision":"block"}` | — |
| `SessionEnd`, `Notification`, `Post*`, `SessionStart`, … | **cannot block** — observe/augment only | trying to block has no effect |

Concrete correct shapes:

```jsonc
// PreToolUse — deny via structured output
{"hookSpecificOutput": {"hookEventName": "PreToolUse",
  "permissionDecision": "deny", "permissionDecisionReason": "rm -rf on root is forbidden"}}

// PreToolUse — the simplest correct block is just:
//   echo "reason" >&2 ; exit 2

// UserPromptSubmit / PostToolUse — block
{"decision": "block", "reason": "Production deploy requires an approval file"}

// PermissionRequest — auto-decide
{"hookSpecificOutput": {"hookEventName": "PermissionRequest",
  "decision": {"behavior": "allow", "message": "trusted path", "interrupt": false}}}
```

### Recoverable / extra controls
- **`continueOnBlock: true`** (PostToolUse, v2.1.139+): a block does not abort the turn; the result is returned to Claude as a `tool_result` so it can retry.
- **`updatedInput`** (PreToolUse): rewrite the tool input before it runs.
- **`updatedToolOutput`** (PostToolUse, v2.1.121+, all tools): rewrite what Claude sees — strip ANSI codes, mask secrets, normalize diffs.
- **`additionalContext`** (PostToolUse, UserPromptSubmit): feed extra context to Claude **without** blocking.
- **Stop-loop guard** (v2.1.143): a Stop hook that returns `block` 8 times in a row is short-circuited to prevent infinite loops. Set `CLAUDE_CODE_STOP_HOOK_BLOCK_CAP` to change/disable. Always give a Stop hook a reachable exit condition.

## stdin: what the hook receives

**Every hook reads a JSON object from stdin** — not from argv. Read it with `cat` / `json.load(sys.stdin)`.

```jsonc
{
  "session_id": "abc123",
  "transcript_path": "/path/to/transcript.jsonl",
  "cwd": "/current/working/dir",
  "permission_mode": "default",
  "hook_event_name": "PreToolUse",
  "tool_name": "Write",                 // tool-matched events
  "tool_input": {"file_path": "…", "content": "…"},
  "tool_use_id": "toolu_…",
  "tool_response": {…},                 // PostToolUse
  "prompt": "…",                        // UserPromptSubmit
  "last_assistant_message": "…",        // Stop / SubagentStop
  "source": "startup",                  // SessionStart (startup/resume/clear/compact)
  "reason": "logout",                   // SessionEnd (clear/logout/prompt_input_exit/other)
  "agent_id": "agent-…",
  "agent_type": "main",                 // "main" or a subagent type name
  "worktree": "/path/…",                // if in a git worktree
  "effort": {"level": "medium"}          // v2.1.133+ (low/medium/high/xhigh/max)
}
```

Because stdin is occupied by this payload, **interactive input must read from `/dev/tty`**
(e.g. `read -r answer </dev/tty`), not plain `read`.

## stdout: the JSON the hook may emit

On exit 0, stdout (if non-empty) must be **valid JSON** or Claude ignores/errors on it. Top-level fields:

```jsonc
{
  "continue": true,                 // false stops Claude continuing
  "stopReason": "message if stopping",
  "suppressOutput": false,
  "systemMessage": "shown to the user as a warning",
  "hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "allow",  // PreToolUse: allow|deny|ask
    "permissionDecisionReason": "…",
    "additionalContext": "…",       // PostToolUse / UserPromptSubmit
    "updatedInput": {…},            // PreToolUse
    "updatedToolOutput": "…"        // PostToolUse
  }
}
```

If you have nothing structured to say, **print nothing** and `exit 0`. Garbage on stdout
(plain text, debug prints) breaks JSON parsing — send debug output to stderr or a log file.

## Environment variables

| Variable | Where | Purpose |
|----------|-------|---------|
| `CLAUDE_PROJECT_DIR` | all hooks | absolute path to project root — build script paths from this, never hardcode |
| `CLAUDE_ENV_FILE` | SessionStart / CwdChanged / FileChanged | append `export VAR=value` to persist env for the session |
| `CLAUDE_CODE_REMOTE` | all hooks | `"true"` in remote environments |
| `${CLAUDE_PLUGIN_ROOT}`, `${CLAUDE_PLUGIN_DATA}` | plugin hooks | resolve plugin-relative paths |
| `CLAUDE_CODE_SESSION_ID` | Bash subprocess (v2.1.132+) | matches stdin `session_id` |
| `CLAUDE_EFFORT` | Bash subprocess (v2.1.133+) | matches `effort.level` |
| `CLAUDE_CODE_STOP_HOOK_BLOCK_CAP` | — | consecutive-block cap for Stop hooks (default 8; 0 disables) |
