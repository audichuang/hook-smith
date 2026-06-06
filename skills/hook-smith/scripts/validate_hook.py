#!/usr/bin/env python3
"""hook-smith validator — static config linting + runtime behavior testing for Claude Code hooks.

Why this exists: most hook bugs are *silent*. A PreToolUse hook that prints
{"decision":"block"} to stdout and exits 0 looks reasonable but never blocks anything,
because PreToolUse reads `hookSpecificOutput.permissionDecision` (or exit code 2), not a
top-level `decision`. This tool makes those mistakes loud.

Pure standard library. No third-party deps. Works on Python 3.8+.

Subcommands:
  config <settings.json>      Statically lint a hooks block.
  run <script> --event E ...  Feed a representative stdin payload to a hook and check behavior.
  events                      Print the event catalog (matcher kind + how to block).
  sample --event E [--tool T] Print a representative stdin payload for an event.

Exit status of THIS tool: 0 = no errors found, 1 = errors found, 2 = bad usage.
(Note: that is the tool's own status, distinct from the hook's exit code it reports on.)
"""

import argparse
import json
import os
import re
import subprocess
import sys

# --------------------------------------------------------------------------------------
# Event catalog
#
# block: how a hook blocks/intervenes for this event.
#   "exit2"      -> exit code 2 with reason on stderr (also: PreToolUse permissionDecision)
#   "decision"   -> exit 0 + stdout {"decision": "block", "reason": "..."}
#   "permission" -> exit 0 + stdout hookSpecificOutput.permissionDecision (allow/deny/ask)
#   "permreq"    -> exit 0 + stdout hookSpecificOutput.decision object (PermissionRequest)
#   None         -> cannot block / intervene
# matcher: "tool" (matches tool names), "enum" (matches a fixed set), or None.
# --------------------------------------------------------------------------------------
EVENTS = {
    "SessionStart":        {"block": None,         "matcher": "enum",
                            "enum": ["startup", "resume", "clear", "compact"]},
    "Setup":               {"block": None,         "matcher": None},
    "InstructionsLoaded":  {"block": None,         "matcher": "enum",
                            "enum": ["session_start", "nested_traversal", "path_glob_match"]},
    "UserPromptSubmit":    {"block": "decision",   "matcher": None},
    "UserPromptExpansion": {"block": "decision",   "matcher": None},
    "PreToolUse":          {"block": "permission", "matcher": "tool"},
    "PermissionRequest":   {"block": "permreq",    "matcher": "tool"},
    "PermissionDenied":    {"block": None,         "matcher": "tool"},
    "PostToolUse":         {"block": "decision",   "matcher": "tool"},
    "PostToolUseFailure":  {"block": "decision",   "matcher": "tool"},
    "PostToolBatch":       {"block": None,         "matcher": None},
    "Notification":        {"block": None,         "matcher": "enum",
                            "enum": ["permission_prompt", "idle_prompt", "auth_success",
                                     "elicitation_dialog"]},
    "MessageDisplay":      {"block": None,         "matcher": None},
    "SubagentStart":       {"block": None,         "matcher": "tool"},
    "SubagentStop":        {"block": "decision",   "matcher": None},
    "Stop":                {"block": "decision",   "matcher": None},
    "StopFailure":         {"block": None,         "matcher": None},
    "TeammateIdle":        {"block": None,         "matcher": None},
    "TaskCompleted":       {"block": None,         "matcher": None},
    "TaskCreated":         {"block": None,         "matcher": None},
    "ConfigChange":        {"block": "decision",   "matcher": None},
    "CwdChanged":          {"block": None,         "matcher": None},
    "FileChanged":         {"block": None,         "matcher": None},
    "PreCompact":          {"block": None,         "matcher": "enum",
                            "enum": ["manual", "auto"]},
    "PostCompact":         {"block": None,         "matcher": None},
    "WorktreeCreate":      {"block": None,         "matcher": None},
    "WorktreeRemove":      {"block": None,         "matcher": None},
    "Elicitation":         {"block": None,         "matcher": None},
    "ElicitationResult":   {"block": None,         "matcher": None},
    "SessionEnd":          {"block": None,         "matcher": None},
}

KNOWN_TYPES = {"command", "prompt", "http", "mcp_tool", "agent"}
COMMON_TOOLS = {"Task", "Bash", "Glob", "Grep", "Read", "Edit", "Write", "WebFetch",
                "WebSearch", "NotebookEdit"}

# ANSI colors (suppressed when not a tty or NO_COLOR set)
_USE_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
def _c(code, s):
    return f"\033[{code}m{s}\033[0m" if _USE_COLOR else s
def red(s):    return _c("31", s)
def green(s):  return _c("32", s)
def yellow(s): return _c("33", s)
def cyan(s):   return _c("36", s)
def bold(s):   return _c("1", s)


class Report:
    """Collects findings. ERROR = will not work / unsafe. WARN = smell / likely bug. INFO = note."""
    def __init__(self):
        self.errors = []
        self.warns = []
        self.infos = []

    def error(self, where, msg):
        self.errors.append((where, msg))

    def warn(self, where, msg):
        self.warns.append((where, msg))

    def info(self, where, msg):
        self.infos.append((where, msg))

    def render(self):
        for where, msg in self.errors:
            print(f"  {red('ERROR')} [{where}] {msg}")
        for where, msg in self.warns:
            print(f"  {yellow('WARN ')} [{where}] {msg}")
        for where, msg in self.infos:
            print(f"  {cyan('INFO ')} [{where}] {msg}")
        n_e, n_w = len(self.errors), len(self.warns)
        if n_e == 0 and n_w == 0:
            print(green("  OK    no issues found"))
        print()
        print(f"  {bold('Summary')}: {red(str(n_e)+' error(s)')}, "
              f"{yellow(str(n_w)+' warning(s)')}, {len(self.infos)} info")
        return 1 if n_e else 0


# --------------------------------------------------------------------------------------
# Static config validation
# --------------------------------------------------------------------------------------
def _expand_path(token, project_dir):
    t = token.replace("$CLAUDE_PROJECT_DIR", project_dir)
    t = t.replace("${CLAUDE_PROJECT_DIR}", project_dir)
    t = os.path.expanduser(t)
    return t

def _candidate_script_paths(command):
    """Pull path-like tokens out of a shell command string."""
    out = []
    for tok in re.split(r"\s+", command.strip()):
        tok = tok.strip('"\'')
        if not tok:
            continue
        if ("/" in tok and not tok.startswith("-")) or re.search(r"\.(sh|py|js|ts|rb|pl)$", tok):
            out.append(tok)
    return out

def _check_command_path(value, rep, where, project_dir, is_args=False):
    """Validate that referenced scripts exist and are executable."""
    if is_args:
        tokens = [t for t in value if isinstance(t, str)]
        cands = [t for t in tokens if "/" in t or re.search(r"\.(sh|py|js|ts|rb|pl)$", t)]
    else:
        cands = _candidate_script_paths(value)
        # hardcoded home/user paths are a portability trap
        if re.search(r"/Users/[^/\s]+/|/home/[^/\s]+/", value) and "$CLAUDE_PROJECT_DIR" not in value:
            rep.warn(where, "command contains a hardcoded user/home path; prefer "
                            "$CLAUDE_PROJECT_DIR or ~ so the hook is portable across machines.")
        if "${CLAUDE_PLUGIN_ROOT}" in value or "$CLAUDE_PLUGIN_ROOT" in value:
            rep.info(where, "uses ${CLAUDE_PLUGIN_ROOT}; existence not checked (resolved at runtime).")

    for cand in cands:
        if "CLAUDE_PLUGIN_ROOT" in cand:
            continue
        path = _expand_path(cand, project_dir)
        if "$" in path or "*" in path:
            continue  # unresolved var or glob — skip
        if not os.path.exists(path):
            rep.error(where, f"referenced script does not exist: {cand} "
                             f"(resolved: {path}). The hook will fail silently if the path is wrong.")
        elif cand.endswith((".sh", ".py", ".js", ".rb", ".pl")) and not os.access(path, os.X_OK):
            # only matters when invoked directly; if invoked via interpreter it's fine
            rep.warn(where, f"script is not executable (chmod +x): {cand}. "
                            f"Fine if you call it via an interpreter (python3 x.py), else it won't run.")

def validate_hook_def(hd, rep, where, project_dir, event):
    if not isinstance(hd, dict):
        rep.error(where, "hook definition must be an object.")
        return
    htype = hd.get("type", "command")
    if htype not in KNOWN_TYPES:
        rep.error(where, f"unknown type '{htype}'. Known: {', '.join(sorted(KNOWN_TYPES))}.")

    has_command = "command" in hd
    has_args = "args" in hd
    if has_command and has_args:
        rep.error(where, "'command' and 'args' are mutually exclusive; setting both is rejected "
                         "at config load. Use 'command' for shell features (pipes, &&), "
                         "'args' for a direct execve of one binary.")
    if htype == "command" and not has_command and not has_args:
        rep.error(where, "command-type hook needs 'command' or 'args'.")

    if has_command:
        cmd = hd["command"]
        if not isinstance(cmd, str) or not cmd.strip():
            rep.error(where, "'command' must be a non-empty string.")
        else:
            _check_command_path(cmd, rep, where, project_dir, is_args=False)
    if has_args:
        if not isinstance(hd["args"], list) or not hd["args"]:
            rep.error(where, "'args' must be a non-empty array.")
        else:
            _check_command_path(hd["args"], rep, where, project_dir, is_args=True)

    if htype == "http":
        url = hd.get("url", "")
        if not url:
            rep.error(where, "http-type hook needs a 'url'.")
        if re.search(r"\$\{?[A-Z_]+\}?", str(url)) and not hd.get("allowedEnvVars"):
            rep.warn(where, "http url interpolates an env var but no 'allowedEnvVars' is set; "
                            "interpolation is skipped unless the var is explicitly allowlisted "
                            "(prevents leaking secrets to the remote).")
    if htype == "prompt" and not hd.get("prompt"):
        rep.error(where, "prompt-type hook needs a 'prompt'.")
    if htype == "mcp_tool" and not (hd.get("server") and hd.get("tool")):
        rep.error(where, "mcp_tool-type hook needs 'server' and 'tool'.")

    if "timeout" in hd and not isinstance(hd["timeout"], (int, float)):
        rep.error(where, "'timeout' must be a number (seconds).")
    if "once" in hd and not isinstance(hd["once"], bool):
        rep.error(where, "'once' must be a boolean.")

def validate_matcher(matcher, rep, where, event):
    meta = EVENTS.get(event, {})
    kind = meta.get("matcher")
    if matcher is None:
        return
    if not isinstance(matcher, str):
        rep.error(where, "'matcher' must be a string.")
        return
    if kind is None and matcher not in ("", "*"):
        rep.warn(where, f"event '{event}' does not use a matcher; '{matcher}' is ignored.")
    if kind == "enum":
        allowed = meta.get("enum", [])
        # matcher may be a single value or alternation
        parts = [p for p in re.split(r"[|]", matcher) if p]
        for p in parts:
            if p not in allowed and matcher not in ("", "*"):
                rep.warn(where, f"matcher '{p}' is not a known value for {event}. "
                                f"Expected one of: {', '.join(allowed)}.")
    if kind == "tool":
        # try regex compile
        try:
            re.compile(matcher)
        except re.error as e:
            rep.error(where, f"matcher is not a valid regex: {e}")
        # case sensitivity smell
        for tool in COMMON_TOOLS:
            if matcher.lower() == tool.lower() and matcher != tool and "|" not in matcher:
                rep.warn(where, f"matcher '{matcher}' looks like a case mismatch for tool "
                                f"'{tool}' (matchers are case-sensitive).")

def validate_config(path, project_dir):
    print(bold(f"\nStatic config check: {path}\n"))
    rep = Report()
    try:
        with open(path) as f:
            data = json.load(f)
    except FileNotFoundError:
        print(red(f"  file not found: {path}"))
        return 2
    except json.JSONDecodeError as e:
        print(red(f"  invalid JSON: {e}"))
        return 1

    hooks = data.get("hooks") if isinstance(data, dict) and "hooks" in data else data
    if not isinstance(hooks, dict):
        rep.error("root", "no 'hooks' object found (expected a settings.json with a 'hooks' key, "
                          "or a bare hooks object).")
        return rep.render()

    total = 0
    for event, entries in hooks.items():
        if event not in EVENTS:
            rep.warn(event, f"unknown event name. Did you mean one of: "
                            f"{_closest(event)}? (Typos make the hook silently never fire.)")
        if not isinstance(entries, list):
            rep.error(event, "each event maps to an ARRAY of {matcher, hooks} entries.")
            continue
        for i, entry in enumerate(entries):
            where = f"{event}[{i}]"
            if not isinstance(entry, dict):
                rep.error(where, "entry must be an object with 'hooks' (and optional 'matcher').")
                continue
            validate_matcher(entry.get("matcher"), rep, where, event)
            hlist = entry.get("hooks")
            if not isinstance(hlist, list) or not hlist:
                rep.error(where, "entry needs a non-empty 'hooks' array.")
                continue
            for j, hd in enumerate(hlist):
                total += 1
                validate_hook_def(hd, rep, f"{where}.hooks[{j}]", project_dir, event)

    rep.info("root", f"validated {total} hook definition(s) across {len(hooks)} event(s).")
    return rep.render()

def _closest(name):
    lower = name.lower()
    hits = [e for e in EVENTS if e.lower() == lower or lower in e.lower() or e.lower() in lower]
    if not hits:
        # fall back to a shared prefix (>=3 chars), e.g. "PreCommit" -> Pre*
        pref = lower[:3]
        hits = [e for e in EVENTS if e.lower().startswith(pref)]
    return ", ".join(hits[:3]) if hits else ", ".join(sorted(EVENTS)[:3]) + ", ..."


# --------------------------------------------------------------------------------------
# Runtime behavior test
# --------------------------------------------------------------------------------------
def build_payload(event, tool=None, command=None, prompt=None, file_path=None):
    p = {
        "session_id": "test-session-0001",
        "transcript_path": "/tmp/hook-smith-transcript.jsonl",
        "cwd": os.getcwd(),
        "permission_mode": "default",
        "hook_event_name": event,
        "agent_id": "agent-test",
        "agent_type": "main",
    }
    meta = EVENTS.get(event, {})
    if meta.get("matcher") == "tool" or event in ("PreToolUse", "PostToolUse",
                                                   "PostToolUseFailure", "PermissionRequest"):
        tool = tool or "Bash"
        p["tool_name"] = tool
        p["tool_use_id"] = "toolu_test_0001"
        if tool == "Bash":
            p["tool_input"] = {"command": command or "ls -la"}
        elif tool in ("Write", "Edit"):
            p["tool_input"] = {"file_path": file_path or "/tmp/example.txt",
                               "content": "example content"}
        else:
            p["tool_input"] = {}
        if event in ("PostToolUse", "PostToolUseFailure"):
            p["tool_response"] = {"stdout": "example output", "stderr": ""}
    if event in ("UserPromptSubmit", "UserPromptExpansion"):
        p["prompt"] = prompt or "please refactor the auth module"
        p["user_prompt"] = p["prompt"]
    if event in ("Stop", "SubagentStop"):
        p["last_assistant_message"] = "I have completed the requested change."
        p["stop_hook_active"] = False
    if event == "SessionStart":
        p["source"] = "startup"
    if event == "SessionEnd":
        p["reason"] = "other"
    return p

def run_test(script, event, tool, command, prompt, file_path, input_json, timeout):
    if event not in EVENTS:
        print(red(f"unknown event '{event}'. See: validate_hook.py events"))
        return 2
    print(bold(f"\nRuntime test: {script}  (event={event})\n"))
    rep = Report()

    if input_json:
        try:
            payload = json.loads(input_json)
        except json.JSONDecodeError as e:
            print(red(f"  --input-json is not valid JSON: {e}"))
            return 2
    else:
        payload = build_payload(event, tool, command, prompt, file_path)
    stdin_data = json.dumps(payload)
    print(cyan("  stdin payload:"))
    print("    " + json.dumps(payload, indent=2).replace("\n", "\n    "))
    print()

    # Resolve the invocation. If script is a path, invoke by interpreter when not executable.
    if os.path.sep in script or script.endswith((".sh", ".py", ".js")):
        path = os.path.expanduser(script)
        if not os.path.exists(path):
            print(red(f"  script not found: {path}"))
            return 2
        if path.endswith(".py"):
            argv = [sys.executable, path]
        elif path.endswith(".js"):
            argv = ["node", path]
        elif os.access(path, os.X_OK):
            argv = [path]
        else:
            argv = ["bash", path]
    else:
        argv = ["bash", "-c", script]

    try:
        proc = subprocess.run(argv, input=stdin_data, capture_output=True,
                              text=True, timeout=timeout)
    except FileNotFoundError as e:
        print(red(f"  could not execute: {e}"))
        return 2
    except subprocess.TimeoutExpired:
        rep.error("runtime", f"hook did not finish within {timeout}s (default Claude timeout is 60s).")
        return rep.render()

    rc, out, err = proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    print(cyan(f"  exit code: {rc}"))
    print(cyan(f"  stdout:    {out!r}"))
    print(cyan(f"  stderr:    {err!r}"))
    print()

    _interpret(rep, event, rc, out, err)
    return rep.render()

def _interpret(rep, event, rc, out, err):
    meta = EVENTS.get(event, {})
    block_method = meta.get("block")

    # 1. exit code semantics
    if rc == 0:
        rep.info("exit", "exit 0 = success; Claude parses stdout as JSON (if any).")
    elif rc == 2:
        rep.info("exit", "exit 2 = BLOCKING error; stderr is fed back to Claude as the reason.")
        if not err:
            rep.warn("exit", "exited 2 to block but stderr is EMPTY — Claude shows "
                             "'No stderr output' and has no reason. Write the reason to stderr.")
        if block_method is None:
            rep.warn("exit", f"event '{event}' is not documented as blockable; exit 2 may just "
                             f"surface as an error rather than cleanly blocking.")
    else:
        rep.info("exit", f"exit {rc} = NON-blocking error; stderr is only shown in verbose mode "
                         f"(Ctrl+O). This does NOT block the operation.")

    # 2. stdout must be empty or valid JSON
    parsed = None
    if out:
        try:
            parsed = json.loads(out)
        except json.JSONDecodeError:
            rep.error("stdout", "stdout is non-empty but not valid JSON. Claude cannot parse it; "
                                "either emit valid JSON or write nothing to stdout (use stderr/logs).")
    # 3. blocking-mechanism correctness per event
    if isinstance(parsed, dict):
        top_decision = parsed.get("decision")
        hso = parsed.get("hookSpecificOutput") or {}
        perm = hso.get("permissionDecision") if isinstance(hso, dict) else None
        permreq = hso.get("decision") if isinstance(hso, dict) else None

        if block_method == "permission":  # PreToolUse
            if top_decision == "block":
                rep.error("decision", f"{event} IGNORES top-level \"decision\":\"block\". "
                                      f"Use hookSpecificOutput.permissionDecision=\"deny\" "
                                      f"(or exit 2 + stderr). This hook will NOT block.")
            if perm:
                if perm not in ("allow", "deny", "ask"):
                    rep.error("decision", f"permissionDecision must be allow/deny/ask, got '{perm}'.")
                else:
                    rep.info("decision", f"PreToolUse permissionDecision='{perm}' — correct mechanism.")
        elif block_method == "decision":  # UserPromptSubmit / PostToolUse / Stop / ...
            if perm:
                rep.warn("decision", f"{event} uses top-level \"decision\", not "
                                     f"hookSpecificOutput.permissionDecision. The permissionDecision "
                                     f"here is likely ignored.")
            if top_decision and top_decision not in ("block", "approve"):
                rep.warn("decision", f"top-level decision '{top_decision}' is unusual for {event} "
                                     f"(expected 'block', or 'approve' for Stop-type).")
            if top_decision == "block":
                rep.info("decision", f"{event} \"decision\":\"block\" — correct mechanism.")
                if not parsed.get("reason"):
                    rep.warn("decision", "blocking without a 'reason' gives Claude no guidance.")
        elif block_method == "permreq":  # PermissionRequest
            if not isinstance(permreq, dict):
                rep.warn("decision", "PermissionRequest expects hookSpecificOutput.decision to be "
                                     "an object with 'behavior' (allow/deny).")
        # hookEventName sanity
        if isinstance(hso, dict) and hso.get("hookEventName") and hso["hookEventName"] != event:
            rep.warn("stdout", f"hookSpecificOutput.hookEventName='{hso['hookEventName']}' "
                               f"does not match the event under test ('{event}').")

    # 4. did the hook clearly *intend* to block but pick the wrong channel?
    intends_block = ("block" in (out + err).lower()) or ("deny" in (out + err).lower())
    if intends_block and block_method == "permission" and rc not in (0, 2):
        rep.warn("decision", "hook mentions blocking but neither exited 2 nor emitted a valid "
                             "permissionDecision — it probably does not block.")


# --------------------------------------------------------------------------------------
# events / sample
# --------------------------------------------------------------------------------------
HOW = {
    "exit2": "exit 2 + reason on stderr",
    "decision": 'stdout {"decision":"block","reason":"..."}',
    "permission": 'stdout hookSpecificOutput.permissionDecision = allow|deny|ask  (or exit 2)',
    "permreq": "stdout hookSpecificOutput.decision = {behavior: allow|deny}",
    None: "—",
}
def cmd_events():
    print(bold("\nClaude Code hook events\n"))
    print(f"  {'EVENT':<20} {'MATCHER':<10} {'CAN BLOCK / HOW'}")
    print("  " + "-" * 76)
    for name, meta in EVENTS.items():
        mk = meta.get("matcher") or "-"
        bl = HOW[meta.get("block")]
        print(f"  {name:<20} {mk:<10} {bl}")
    print()
    print("  Note: there is NO native PreCommit / PostPush / PostMessage event.")
    print("  Simulate them with PreToolUse/PostToolUse (matcher: Bash) + check the command string.")
    print("  Use SessionEnd (fires once on exit) for cleanup, not Stop (fires every response).")
    return 0

def cmd_sample(event, tool):
    if event not in EVENTS:
        print(red(f"unknown event '{event}'"))
        return 2
    print(json.dumps(build_payload(event, tool=tool), indent=2))
    return 0


def main():
    ap = argparse.ArgumentParser(description="Validate Claude Code hooks (static + runtime).")
    sub = ap.add_subparsers(dest="cmd", required=True)

    pc = sub.add_parser("config", help="statically lint a settings.json hooks block")
    pc.add_argument("path")
    pc.add_argument("--project-dir", default=os.environ.get("CLAUDE_PROJECT_DIR", os.getcwd()))

    pr = sub.add_parser("run", help="runtime-test a hook script for an event")
    pr.add_argument("script", help="path to hook script, or an inline shell command")
    pr.add_argument("--event", required=True)
    pr.add_argument("--tool", default=None, help="tool name for tool-matched events (e.g. Bash)")
    pr.add_argument("--command", default=None, help="Bash command to embed in tool_input")
    pr.add_argument("--prompt", default=None, help="user prompt for UserPromptSubmit")
    pr.add_argument("--file-path", default=None, help="file path for Write/Edit tool_input")
    pr.add_argument("--input-json", default=None, help="override: full stdin JSON payload")
    pr.add_argument("--timeout", type=int, default=15)

    sub.add_parser("events", help="print the event catalog")

    ps = sub.add_parser("sample", help="print a sample stdin payload")
    ps.add_argument("--event", required=True)
    ps.add_argument("--tool", default=None)

    args = ap.parse_args()
    if args.cmd == "config":
        sys.exit(validate_config(args.path, args.project_dir))
    elif args.cmd == "run":
        sys.exit(run_test(args.script, args.event, args.tool, args.command,
                          args.prompt, args.file_path, args.input_json, args.timeout))
    elif args.cmd == "events":
        sys.exit(cmd_events())
    elif args.cmd == "sample":
        sys.exit(cmd_sample(args.event, args.tool))


if __name__ == "__main__":
    main()
