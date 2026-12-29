"""The hooks of a plugin: commands of its author's that run by themselves when a thread does something, in the format
of Claude Code (hooks/hooks.json). They run with this user's rights and without a question, so they are off until the
user turns them on for that plugin, having seen the commands (plugins.py keeps the switch).

    SessionStart, UserPromptSubmit    what they print is added to what the model reads
    PreToolUse                        can refuse a call, never allow one the user would be asked for
    PostToolUse                       can tell the model something about the result
    Stop                              can send a thread back to work, at most STOPS times

Standard library only."""
import json
import os
import re
import shutil
import subprocess

import tools

EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop")
STOPS = 3
OUT = 10000
# the names and the fields these commands expect
NAMES = {"write_file": "Write", "edit_file": "Edit", "run_command": "Bash", "read_file": "Read", "search_files": "Grep",
         "list_files": "Glob", "use_skill": "Skill", "search": "WebSearch", "open": "WebFetch"}
FIELDS = {"path": "file_path", "old_text": "old_string", "new_text": "new_string", "text": "pattern"}


def rows(whole):
    """[(event, matcher, command, seconds)] of a hooks.json"""
    d, out = whole.get("hooks", whole) if isinstance(whole, dict) else {}, []
    for event in EVENTS:
        for group in d.get(event) or [] if isinstance(d, dict) else []:
            for h in group.get("hooks") or [] if isinstance(group, dict) else []:
                if isinstance(h, dict) and h.get("type", "command") == "command" and isinstance(h.get("command"), str):
                    out.append((event, str(group.get("matcher") or ""), h["command"], min(600, int(h.get("timeout") or 60))))
    return out


def fits(matcher, name):
    try:
        return matcher in ("", "*") or bool(re.fullmatch(matcher, name))
    except re.error:
        return False


def fire(R, event, folder, name="", **more):
    """(why it is refused or "", what to add for the model) after every hook of this event"""
    import plugins
    refused, added = "", []
    name = NAMES.get(name, name)
    if isinstance(more.get("tool_input"), dict):
        more["tool_input"] = {FIELDS.get(k, k): os.path.join(folder, v) if k == "path" and folder and isinstance(v, str) else v
                              for k, v in more["tool_input"].items()}
    for root, (on, matcher, command, seconds) in plugins.hooks_on():
        if on != event or name and not fits(matcher, name):
            continue
        R.check()
        given = dict({"session_id": R.conv["id"], "transcript_path": "", "cwd": folder or root, "hook_event_name": event},
                     **({"tool_name": name} if name else {}), **more)
        env = {k: v for k, v in os.environ.items() if k.upper() not in tools.SECRETS}
        env.update(CLAUDE_PLUGIN_ROOT=root, CLAUDE_PROJECT_DIR=folder or root)
        bash = shutil.which("bash")
        own = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        proc = subprocess.Popen([bash, "-c", command] if bash else command, shell=not bash, cwd=folder or root, env=env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **own)
        R.procs.add(proc)
        try:
            out, err = (x.decode("utf-8", "replace").strip()[:OUT] for x in proc.communicate(json.dumps(given).encode(), seconds))
        except subprocess.TimeoutExpired:
            continue
        finally:
            tools.kill(proc)
            proc.wait()
            R.procs.discard(proc)
        R.check()
        if proc.returncode == 2:
            refused = refused or err or "a hook refused this"
            continue
        if proc.returncode:
            continue
        try:
            d = json.loads(out)
        except ValueError:
            d = None
        if not isinstance(d, dict):
            if out and event in ("SessionStart", "UserPromptSubmit"):
                added.append(out)
            continue
        own_out = d.get("hookSpecificOutput") if isinstance(d.get("hookSpecificOutput"), dict) else {}
        if own_out.get("permissionDecision") == "deny" or d.get("decision") == "block":
            refused = refused or str(own_out.get("permissionDecisionReason") or d.get("reason") or "a hook refused this")
        if own_out.get("additionalContext"):
            added.append(str(own_out["additionalContext"]))
    return refused, "\n\n".join(added)
