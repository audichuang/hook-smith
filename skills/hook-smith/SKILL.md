---
name: hook-smith
description: >-
  Author, verify, and fix high-quality Claude Code hooks. Use this whenever the user wants to
  write, create, set up, review, audit, debug, or fix a hook — including settings.json hook
  config, PreToolUse/PostToolUse/UserPromptSubmit/Stop/SessionStart/SessionEnd hooks, hook
  scripts, or plugin hooks.json. Trigger even when the user just describes the BEHAVIOR they
  want ("block rm -rf", "run prettier after writes", "notify me when Claude finishes", "stop
  Claude from editing .env", "gate prompts that mention production") without saying the word
  "hook". Also use when a hook "isn't firing", "does nothing", or "won't block". Claude can
  already write a hook from a one-liner; this skill exists to make it CORRECT and SAFE — it
  catches the silent traps (wrong blocking channel per event, exit-code semantics, stdin
  contract, hardcoded paths, security) and ships a validator script that proves the hook works
  before it ships.
---

# hook-smith

Writing a hook that *looks* right is easy. Writing one that actually fires, blocks via the
right channel, and is safe is where it goes wrong — and the failures are **silent**: a hook
with the wrong blocking mechanism runs without error and simply never blocks. Your job is to
clear a real quality bar and **prove it with the validator**, not to hand back plausible JSON.

## The one rule that matters most

**The blocking channel differs by event.** Get this wrong and the hook is dead weight:

| Event | Block by | NOT by |
|-------|----------|--------|
| `PreToolUse` | `exit 2` + reason on **stderr** (or `hookSpecificOutput.permissionDecision:"deny"`) | top-level `{"decision":"block"}` (ignored) |
| `UserPromptSubmit`, `PostToolUse`, `Stop` | stdout `{"decision":"block","reason":"…"}` (exit 0) | `permissionDecision` |
| `PermissionRequest` | stdout `hookSpecificOutput.decision:{behavior:"deny"}` | top-level `decision` |
| `SessionEnd`, `Notification`, `SessionStart`, `Post*` | cannot block — observe/augment only | — |

Two universal facts behind that table: **`exit 2` blocks, any other non-zero does not**; and
**hooks read their JSON payload from stdin, never from argv**. Full detail in
[`references/blocking-and-output.md`](references/blocking-and-output.md) — read it before
writing any blocking hook.

## Workflow

Pick the mode from what the user is asking for. All three end the same way: **run the validator
and show its output.** A hook is not "done" until the validator confirms it.

### Mode 1 — Write a new hook

1. **Pin down event + intent.** From the desired behavior, choose the event using
   [`references/event-catalog.md`](references/event-catalog.md). If the user named a
   nonexistent event (`PreCommit`, `PostPush`), simulate it (PreToolUse/PostToolUse + command
   match) and tell them why. Confirm: which tool(s) to match, should it *block* or just
   *observe/warn*, and where it installs (project `.claude/` vs global `~/.claude/`).
2. **Write the settings.json entry and the script together.** Follow
   [`references/quality-checklist.md`](references/quality-checklist.md). Defaults you should
   apply without being asked:
   - paths from `$CLAUDE_PROJECT_DIR` (or `${CLAUDE_PLUGIN_ROOT}` for a plugin), never hardcoded;
   - read stdin with `jq`/`python3` (escape-safe), not `$1` and not fragile `sed` on JSON;
   - block via the correct channel for the event; reason to stderr / `reason`;
   - `exit 0` for observe-only hooks (use `additionalContext`), reserve blocking for real violations;
   - guard clause if it installs globally; skip `.env`/`.git`/secrets for file hooks.
3. **Validate before delivering** (see [Validator](#validator)):
   - `validate_hook.py config <settings.json>` — structure, paths, matcher, command/args.
   - `validate_hook.py run <script> --event <E> [--tool Bash --command "…"]` — feed a realistic
     payload and confirm the exit code / output actually block (or don't) as intended. Test the
     "should block" case *and* a "should allow" case.
4. **Deliver** the config, the script, the exact install path, and the validator output proving
   it works. Note the install-path-must-match-config trap.

### Mode 2 — Verify / audit an existing hook

1. Read the settings.json entry and the script.
2. Run `validate_hook.py config …` and `validate_hook.py run …` for the relevant event(s).
3. Walk the [quality checklist](references/quality-checklist.md) and report findings in the
   table format it specifies (🔴 errors / 🟡 warnings / 🟢 notes), each tied to a checklist
   item and a concrete fix. Paste the validator output as evidence.

### Mode 3 — Fix a hook that "isn't working"

Most "my hook does nothing" reports are one of: wrong/typo'd event, case-mismatched matcher,
reading argv instead of stdin, wrong blocking channel, `exit 1` instead of `exit 2`, or the
script path in settings.json not matching where the script lives. Run the validator first — it
pinpoints which one — then fix and re-validate to show the before/after.

## Validator

Bundled at `scripts/validate_hook.py` (pure stdlib Python, no deps). It exists because these
bugs are invisible by inspection. Always actually run it; don't describe what it would say.

```bash
SC=skills/hook-smith/scripts/validate_hook.py    # adjust to the skill path

# Static: lint a settings.json hooks block (events, matcher, command/args, missing/non-exec
# scripts, hardcoded paths, http allowedEnvVars)
python3 $SC config ~/.claude/settings.json [--project-dir /path/to/project]

# Runtime: feed a representative stdin payload and judge exit code + output for the event.
# Flags the wrong-blocking-channel bug, non-JSON stdout, empty-stderr-on-exit-2, etc.
python3 $SC run .claude/hooks/guard.sh --event PreToolUse --tool Bash --command "rm -rf /"
python3 $SC run .claude/hooks/gate.py  --event UserPromptSubmit --prompt "deploy to prod"

# Helpers
python3 $SC events                       # full event catalog + how each blocks
python3 $SC sample --event PreToolUse --tool Bash   # a sample stdin payload to test against
```

Interpreting it: **ERROR** = won't work or unsafe (fix before shipping); **WARN** = fragile /
likely bug; **INFO** = note. Tool exit status is 0 when no errors, 1 when errors found.

## Reference files

- [`references/blocking-and-output.md`](references/blocking-and-output.md) — exit codes, the
  per-event blocking table, full stdin payload, stdout JSON fields, env vars. **Read for any
  blocking hook.**
- [`references/event-catalog.md`](references/event-catalog.md) — every event, its matcher,
  whether it can block, the "intent → event" decision guide, nonexistent events, precedence.
- [`references/quality-checklist.md`](references/quality-checklist.md) — the full write/review
  checklist (correctness, safety, robustness, design) and the review output format.

## Worked example — block `rm -rf` (PreToolUse)

`.claude/settings.json`:
```json
{ "hooks": { "PreToolUse": [ { "matcher": "Bash",
  "hooks": [ { "type": "command",
    "command": "$CLAUDE_PROJECT_DIR/.claude/hooks/block-dangerous.sh" } ] } ] } }
```
`.claude/hooks/block-dangerous.sh` (note: stdin, `exit 2`, reason on stderr):
```bash
#!/usr/bin/env bash
CMD=$(jq -r '.tool_input.command // empty')
if printf '%s' "$CMD" | grep -qE 'rm[[:space:]]+-rf[[:space:]]+/([[:space:]]|$)'; then
  echo "Refusing destructive command: $CMD" >&2   # reason → stderr
  exit 2                                            # exit 2 → blocks
fi
exit 0
```
Then prove it:
```bash
chmod +x .claude/hooks/block-dangerous.sh
python3 $SC run .claude/hooks/block-dangerous.sh --event PreToolUse --tool Bash --command "rm -rf /"   # expect blocking
python3 $SC run .claude/hooks/block-dangerous.sh --event PreToolUse --tool Bash --command "ls -la"     # expect allow
```
