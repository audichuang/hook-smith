# Quality checklist — what separates a working hook from a liability

Use this both when **writing** a hook (as the bar to clear) and when **reviewing** one (as
the audit list). Each item names the failure it prevents, because the *why* is what makes a
finding actionable. Order roughly by how often the mistake is fatal.

## A. Correctness — "does it actually do anything?"

1. **Right blocking channel for the event.** The single most common silent failure. PreToolUse
   blocks with `exit 2` or `permissionDecision`; UserPromptSubmit/PostToolUse/Stop block with
   top-level `{"decision":"block"}`. Cross-wiring them produces a hook that runs but never blocks.
   → verify with `validate_hook.py run … --event <E>`.
2. **Reads stdin, not argv.** The payload arrives as JSON on stdin. A hook that parses `$1`
   gets nothing. (Exception: a few sample scripts intentionally take a path arg — only if the
   settings.json invocation passes one.)
3. **`exit 2` to block, not `exit 1`.** `exit 1` is a non-blocking error and won't stop anything.
4. **Block reason goes to stderr (on exit 2) or into `reason` (on decision JSON).** Empty →
   Claude sees "No stderr output" and can't act.
5. **stdout is empty or valid JSON.** Debug prints / plain text on stdout break parsing. Route
   diagnostics to stderr or a log file.
6. **The event exists and is spelled correctly.** A typo'd event name (e.g. `PreCommit`,
   `PreTooluse`) silently never fires. There is no native PreCommit/PostPush — simulate them.
7. **The matcher matches.** Case-sensitive; `"write"` ≠ `"Write"`. Regex must compile. For
   non-tool events the matcher is ignored.
8. **`command` XOR `args`.** Setting both is rejected at config load. `command` for shell
   features (pipes, `&&`, globs); `args` (execve) for a single binary — safer, no quoting.

## B. Safety — "can it hurt me?"

9. **No secrets in the hook or its output.** Hooks and settings.json are often committed.
10. **Quote shell variables** (`"$VAR"`) and resist injection — hook input is attacker-influenced
    if the model can be steered. Prefer `args`/execve or `jq` over string-splicing.
11. **Block path traversal** (`..`) and **skip sensitive files** (`.env`, `.git/`, keys) in
    file-touching hooks.
12. **HTTP hooks: `allowedEnvVars` for any interpolated env**, or the var won't interpolate —
    this guard prevents leaking secrets to a remote endpoint.
13. **Don't trust input blindly**; validate `tool_name` / fields before acting on them.
14. **Test in isolation before deploying.** Hooks run arbitrary shell with your permissions.

## C. Robustness & portability — "will it work on another machine / next week?"

15. **Build paths from `$CLAUDE_PROJECT_DIR`** (or `~`, or `${CLAUDE_PLUGIN_ROOT}` for plugins).
    Never hardcode `/Users/you/...` or `/home/you/...`.
16. **Config path and script location agree.** If settings.json says
    `$CLAUDE_PROJECT_DIR/.claude/hooks/x.sh`, the script must actually be there. A mismatch =
    hook silently does nothing. (Global install → `~/.claude/hooks` + that path in settings.)
17. **Guard clause for globally-installed hooks.** A `~/.claude` hook fires in *every* project;
    early-exit unless `$CLAUDE_PROJECT_DIR`/`PWD` is a repo it should run in.
18. **Graceful tool degradation.** `command -v prettier >/dev/null || exit 0` so a missing tool
    skips, not errors. Avoid GNU-only flags (`grep -P`) if you target macOS/Git-Bash too.
19. **Interactive input via `/dev/tty`**, since stdin holds the JSON payload.
20. **Respect the 60s timeout**; set a smaller `timeout` for fast hooks, keep heavy work async.
21. **Emit valid JSON safely** — escape quotes/backslashes (use `jq -n` / `json.dumps`, not
    hand-built strings) so a filename with a quote doesn't corrupt the output.

## D. Design / fit — "is this the right shape?"

22. **`SessionEnd` for cleanup, not `Stop`.** Stop fires after *every* response; SessionEnd fires
    once on exit.
23. **Observe-don't-block when blocking isn't needed.** Security scans, formatters, loggers should
    `exit 0` and use `additionalContext` / logs. Reserve blocking for real policy violations.
24. **Give Stop hooks a reachable exit condition** (8-consecutive-block guard will otherwise kill
    the session).
25. **`once: true`** for per-session one-shot work (it's a general hook field, not component-only).
26. **No-silent-caps:** if a hook samples/limits/skips, log what it dropped so it isn't mistaken
    for full coverage.

---

## Review output format

When auditing an existing hook, report findings as a table grouped by severity, each tied to a
checklist item and a concrete fix:

```
## Hook review: <name>

### 🔴 Errors (won't work / unsafe)
- [A1] PreToolUse prints {"decision":"block"} to stdout → never blocks.
  Fix: `echo "reason" >&2; exit 2`  (or permissionDecision="deny").

### 🟡 Warnings (smell / fragile)
- [C15] Hardcoded /Users/bob/... → breaks on other machines. Use $CLAUDE_PROJECT_DIR.

### 🟢 Notes
- [D23] Consider exit 0 + additionalContext instead of blocking for a non-fatal lint.

Verified with: validate_hook.py run … / config …
```

Always finish a review by actually running `validate_hook.py` and pasting the relevant result —
evidence beats assertion.
