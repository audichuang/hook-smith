# Event catalog — picking the right event

Choosing the wrong event is the second most common mistake (after wrong blocking channel).
Match the *intent* to the event below. For the exact blocking mechanism, see
`blocking-and-output.md`. To list events from the CLI: `validate_hook.py events`.

## Decision guide (start here)

| You want to… | Use | Notes |
|--------------|-----|-------|
| Validate / block a command **before** it runs | `PreToolUse` (matcher `Bash`) | block with exit 2 + stderr |
| Validate / rewrite a file write before it lands | `PreToolUse` (matcher `Write\|Edit`) | `updatedInput` to rewrite |
| Auto-format / scan a file **after** it is written | `PostToolUse` (matcher `Write\|Edit`) | observe; don't block formatting |
| Gate or augment a user prompt | `UserPromptSubmit` | block via `{"decision":"block"}` |
| Provision tooling / install deps once per machine | `Setup` | runs once, not every session |
| Set env vars / inject context at session start | `SessionStart` | use `CLAUDE_ENV_FILE` |
| Clean up / record progress when the session ends | `SessionEnd` | fires **once**; cannot block |
| Judge whether the task is really complete | `Stop` / `SubagentStop` | `prompt`-type hook works well |
| Auto-approve/deny a permission prompt | `PermissionRequest` | structured `decision` object |
| Notify a teammate / desktop on push | `PostToolUse` (matcher `Bash`) | no native PostPush — match the command string |
| Run something before commit | `PreToolUse` (matcher `Bash`) | no native PreCommit — check for `git commit` |

## Full event list

Grouped by lifecycle. "Block?" = can it stop/deny the operation.

### Session lifecycle
| Event | Matcher | Block? | Use for |
|-------|---------|:------:|---------|
| `SessionStart` | startup/resume/clear/compact | no | inject context, set env via `CLAUDE_ENV_FILE`, `reloadSkills`, `sessionTitle` |
| `Setup` | — | no | one-time environment provisioning (install deps, fetch tools) |
| `InstructionsLoaded` | session_start/nested_traversal/path_glob_match | no | react after CLAUDE.md / rules load |
| `SessionEnd` | — | **no** | cleanup, progress logging (reason: clear/logout/prompt_input_exit/other) |

### Prompt lifecycle
| Event | Matcher | Block? | Use for |
|-------|---------|:------:|---------|
| `UserPromptSubmit` | — | yes | validate/gate/augment the user prompt |
| `UserPromptExpansion` | — | yes | react to @-mentions / slash expansion |
| `MessageDisplay` | — | no | when an assistant message is shown (v2.1.152) |

### Tool lifecycle
| Event | Matcher | Block? | Use for |
|-------|---------|:------:|---------|
| `PreToolUse` | tool name | yes | validate/deny/rewrite tool input before execution |
| `PermissionRequest` | tool name | yes | auto-approve/deny the permission dialog |
| `PermissionDenied` | tool name | no | react after the user denies |
| `PostToolUse` | tool name | yes | validate/scan/format/feedback after success |
| `PostToolUseFailure` | tool name | yes | react to a failed tool |
| `PostToolBatch` | — | no | after a batch of tools completes |

### Agent / task / control
| Event | Matcher | Block? | Use for |
|-------|---------|:------:|---------|
| `SubagentStart` | agent type | no | subagent spawned |
| `SubagentStop` | — | yes | judge subagent completion |
| `Stop` | — | yes | judge main completion (mind the 8-block loop guard) |
| `StopFailure` | — | no | API error ended the turn |
| `Notification` | permission_prompt/idle_prompt/auth_success/elicitation_dialog | no | desktop/Slack notifications |
| `TeammateIdle`, `TaskCompleted`, `TaskCreated` | — | no | task/teammate signals |
| `ConfigChange` | — | yes (non-policy) | react to config changes |
| `CwdChanged`, `FileChanged` | — | no | env-file updates on cwd/file change |
| `PreCompact` / `PostCompact` | manual/auto | no | around context compaction |
| `WorktreeCreate` / `WorktreeRemove` | — | no | `WorktreeCreate` may return a path |
| `Elicitation` / `ElicitationResult` | — | no | structured elicitation flow |

## Events that DON'T exist (simulate them)

There is no native `PreCommit`, `PostPush`, or `PostMessage`. Don't invent these names —
a hook under a nonexistent event silently never fires. Instead:

- **PreCommit** → `PreToolUse` matcher `Bash`, and in the script check the command contains `git commit`.
- **PostPush** → `PostToolUse` matcher `Bash`, check for `git push`.
- **pre/post message** → pair `UserPromptSubmit` + `Stop`, sharing state via a temp file keyed by `session_id` (see `context-tracker` pattern).

## Matcher rules

- Matchers are **case-sensitive**: `write` does not match `Write`.
- `"*"` or `""` matches everything.
- Regex/alternation is supported: `"Edit|Write"`, `"Notebook.*"`.
- MCP tools are named `mcp__<server>__<tool>`, e.g. `"mcp__memory__.*"`.

## Where hooks live (and precedence)

Broad → narrow: `~/.claude/settings.json` → `.claude/settings.json` (commit) →
`.claude/settings.local.json` (don't commit) → **managed policy** (org, highest;
`disableAllHooks` here cannot be overridden) → plugin `hooks/hooks.json` →
component frontmatter (skill/agent/command).

Component-scoped hooks support **only** `PreToolUse`, `PostToolUse`, `Stop`. A `Stop` hook
in a **subagent**'s frontmatter is automatically converted to a `SubagentStop` scoped to
that subagent — it will not fire when the main session stops.

Execution: all matching hooks run **in parallel**, identical commands are **de-duplicated**,
and there is **no ordering guarantee**. Default timeout is 60s.
