# hook-smith

A Claude Code plugin that helps you **author, verify, and fix high-quality hooks**.

Claude can already write a hook from a one-line description — the hard part is writing one
that is *correct* and *safe*. The traps are non-obvious and silent: a hook that uses the wrong
blocking mechanism for its event simply never blocks, with no error. hook-smith encodes those
traps as an explicit quality bar, and ships a validator that catches them before you deploy.

## What's inside

```
hook-smith/
├── .claude-plugin/plugin.json
└── skills/hook-smith/
    ├── SKILL.md                       # write / verify / fix workflow
    ├── scripts/validate_hook.py       # static config check + runtime behavior test (stdlib only)
    ├── references/
    │   ├── event-catalog.md           # every event, its matcher, whether it can block
    │   ├── blocking-and-output.md     # exit codes + per-event decision contract + stdin/stdout/env
    │   └── quality-checklist.md        # the review checklist: correctness, safety, robustness
    └── evals/evals.json               # skill-creator test cases
```

## The validator

```bash
# Static: lint a settings.json hooks block
python3 skills/hook-smith/scripts/validate_hook.py config ~/.claude/settings.json

# Runtime: feed a sample stdin payload to a hook script and check its behavior for an event
python3 skills/hook-smith/scripts/validate_hook.py run .claude/hooks/guard.sh \
    --event PreToolUse --tool Bash --command "rm -rf /"

# Reference helpers
python3 skills/hook-smith/scripts/validate_hook.py events
python3 skills/hook-smith/scripts/validate_hook.py sample --event UserPromptSubmit
```

## Install

Add this directory as a local plugin in your Claude Code plugin config, then the
`hook-smith` skill triggers whenever you ask to write, review, or debug a hook.
