"""Git for a project's folder: a repository cloned for it, a copy of its own for each session (a worktree on its own
branch), what changed, commit, push and a pull request. Each is a click of the user's; a thread uses git as a command.

It uses the git of this computer, with the login git already has. GitHub's own pages (a pull request and its checks) need
the `gh` program, logged in; without it the page opens GitHub in the browser. Standard library only."""
import json
import os
import re
import shutil
import subprocess

import roles
import tools

DIFF_MAX = 200000
FILES_MAX = 300
LOOK = ("--no-ext-diff", "--no-textconv", "--ignore-submodules=dirty")      # a submodule has settings of its own


def harmless(folder, env):
    """git's settings, as variables, that keep a repository's own from running a program: a folder that came from somebody
    else is looked at as soon as it is opened. Its hooks stay, and run only with a commit or a push, as in a terminal"""
    off = [("core.fsmonitor", "false"), ("safe.bareRepository", "explicit")]
    r = subprocess.run(["git", "config", "--show-scope", "-z", "--get-regexp", r"^filter\..*\.(clean|smudge|process)$"], cwd=folder,
                       env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    words = r.stdout.decode("utf-8", "surrogateescape").split("\0")
    for scope, row in zip(words[::2], words[1::2]):
        key, _, value = row.partition("\n")
        if scope in ("local", "worktree") and not re.fullmatch(r"git-lfs (clean|smudge|filter-process)( --skip)?( -- %f)?", value):
            off += [(key, ""), (key.rpartition(".")[0] + ".required", "false")]
    n = int(env.get("GIT_CONFIG_COUNT") or 0)
    out = {"GIT_CONFIG_COUNT": str(n + len(off))}
    for i, (k, v) in enumerate(off, n):
        out.update({"GIT_CONFIG_KEY_%d" % i: k, "GIT_CONFIG_VALUE_%d" % i: v})
    return out


def run(folder, *words, timeout=60, ok=(0,), program="git"):
    roles.need("commands")      # git starts what its settings and a repository's hooks name
    env = {k: v for k, v in os.environ.items() if k.upper() not in tools.SECRETS}
    env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", GIT_OPTIONAL_LOCKS="0", GH_PROMPT_DISABLED="1", LC_ALL="C")
    if not shutil.which(program):
        raise ValueError(program + " is not installed here")
    env.update(harmless(folder, env))
    try:
        r = subprocess.run([program, *words], cwd=folder, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ValueError("%s %s: no answer in %d s" % (program, words[0], timeout)) from None
    if r.returncode not in ok:
        raise ValueError((r.stderr or r.stdout).decode("utf-8", "replace").strip()[-600:] or "%s failed" % program)
    return r.stdout.decode("utf-8", "replace")


def is_repo(folder):
    try:
        return bool(folder and shutil.which("git")) and run(folder, "rev-parse", "--is-inside-work-tree").strip() == "true"
    except (OSError, ValueError):
        return False


def repo_of(text):
    """(the address to clone, a folder name, the branch or "") when the user typed a repository and not a folder"""
    text = text.strip()
    found = re.fullmatch(r"(?:https://github\.com/)?([\w-]+)/([\w.-]+?)(?:\.git)?/?(?:(?:/tree/|#)([\w./-]+))?", text)
    if found and not os.path.exists(os.path.expanduser(text)):
        return "https://github.com/%s/%s.git" % found.group(1, 2), "%s-%s" % found.group(1, 2), found[3] or ""
    found = re.fullmatch(r"((?:https|ssh)://[^\s#]+|git@[\w.-]+:[^\s#]+)(?:#([\w./-]+))?", text)
    if found:
        return found[1], re.sub(r"[^\w.-]+", "-", re.sub(r"^\w+://([^/@]*@)?|\.git$", "", found[1])).strip("-.")[-80:], found[2] or ""
    return None


def slug(title):
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40].strip("-") or "session"


def prepare(folder, home, title, pid, own):
    """the folder a new session works in, and what to remember of it. A repository is cloned under `home` once and each
    session gets a worktree of it; `own` asks for one of a folder that is a repository already"""
    repo = repo_of(folder) if folder else None
    if repo:
        url, name, branch = repo
        root = os.path.join(home, "repos", name)
        if branch.startswith("-"):
            raise ValueError("not a branch")
        if os.path.isdir(os.path.join(root, ".git")):
            run(root, "fetch", "--prune", "origin", timeout=600)
        else:
            os.makedirs(os.path.dirname(root), exist_ok=True)
            run(os.path.dirname(root), "clone", "--", url, name, timeout=1800)
        base = "origin/" + (branch or run(root, "rev-parse", "--abbrev-ref", "origin/HEAD").strip().partition("/")[2])
    elif own:
        root, branch = tools.check_folder(folder), ""
        if not is_repo(root):
            raise ValueError("this folder is not a git repository")
        root = run(root, "rev-parse", "--show-toplevel").strip()
        base = run(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
        if base == "HEAD":
            base = run(root, "rev-parse", "HEAD").strip()
    else:
        return folder, None
    where, mine = os.path.join(home, "worktrees", pid), "nightjar/%s-%s" % (slug(title), pid[:4])
    os.makedirs(os.path.dirname(where), exist_ok=True)
    run(root, "worktree", "add", "--no-track", "-b", mine, where, base, timeout=600)
    return where, {"root": root, "base": base}


def leave(folder, git):
    """a deleted session's worktree goes if nothing in it would be lost: its commits stay on its branch"""
    try:
        run(git["root"], "worktree", "remove", "--", folder)      # git refuses when files are not committed
        return True
    except (OSError, ValueError):
        return False


def github(folder):
    """owner/name of the origin, if it is on GitHub"""
    found = re.search(r"github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?$", run(folder, "remote", "get-url", "origin", ok=(0, 2, 128)).strip())
    return found[1] if found else ""


def base_of(folder, git):
    """what this session's work is compared with"""
    if git:
        return git["base"]
    head = run(folder, "rev-parse", "--verify", "-q", "HEAD", ok=(0, 1)).strip()
    return head and "HEAD"


def status(folder, git=None):
    """the branch, the files changed since the session's base (committed or not), and what can be done with them"""
    if not is_repo(folder):
        return {"repo": False}
    base, files = base_of(folder, git), []
    if base:
        for row in run(folder, "-c", "core.quotePath=false", "diff", *LOOK, "--numstat", "--no-renames", "--relative", "-z",
                       run(folder, "merge-base", base, "HEAD").strip(), "--").split("\0")[:-1]:
            add, gone, path = row.split("\t", 2)
            files.append({"path": path, "add": int(add) if add.isdigit() else None, "del": int(gone) if gone.isdigit() else None})
    for path in run(folder, "ls-files", "--others", "--exclude-standard", "-z").split("\0")[:-1]:
        files.append({"path": path, "new": True})
    ahead = run(folder, "rev-list", "--count", "@{upstream}..HEAD", ok=(0, 128)).strip()
    mine = run(folder, "rev-list", "--count", base + "..HEAD").strip() if git else "0"
    return {"repo": True, "branch": run(folder, "branch", "--show-current").strip(), "base": base, "files": files[:FILES_MAX],
            "more": max(0, len(files) - FILES_MAX), "dirty": bool(run(folder, "status", "--porcelain", LOOK[-1]).strip()),
            "ahead": int(ahead) if ahead.isdigit() else int(mine) or None, "pushed": ahead.isdigit(),
            "own": bool(git), "github": github(folder), "remote": bool(run(folder, "remote").strip()), "gh": bool(shutil.which("gh"))}


def diff(folder, path, git=None):
    full = tools.inside(folder, path)
    rel, base = os.path.relpath(full, os.path.realpath(folder)), base_of(folder, git)
    known = run(folder, "ls-files", "--", rel).strip() or base and run(folder, "ls-tree", "--name-only", base, "--", rel).strip()
    out = run(folder, "diff", *LOOK, run(folder, "merge-base", base, "HEAD").strip(), "--", rel) if known and base else \
        run(folder, "diff", *LOOK, "--no-index", "--", os.devnull, rel, ok=(0, 1))
    at = out.find("\n--- ")
    return tools.cut(out[at + 1:] if at >= 0 else out, DIFF_MAX)


def commit(folder, message):
    if not message.strip():
        raise ValueError("a commit needs a message")
    run(folder, "add", "-A", "--", ".")
    run(folder, "commit", "-m", message.strip()[:4000], timeout=300)
    return {}


def push(folder):
    branch = run(folder, "branch", "--show-current").strip()
    if not branch:
        raise ValueError("no branch to push")
    run(folder, "push", "-u", "origin", branch, timeout=600)
    return {"branch": branch}


def pull_request(folder, git, title, body, draft):
    """pushes and opens one with gh; else the page of GitHub where it is opened by hand"""
    where, branch = github(folder), push(folder)["branch"]
    base = (git or {}).get("base", "").rpartition("origin/")[2]
    if not where:
        raise ValueError("pushed, but the origin is not on GitHub")
    if shutil.which("gh"):
        words = ["pr", "create", "--title", title.strip()[:250] or branch, "--body", body[:60000], "--head", branch]
        return {"url": run(folder, *words, *(["--base", base] if base else []), *(["--draft"] if draft else []),
                           program="gh", timeout=120).strip().splitlines()[-1]}
    return {"url": "https://github.com/%s/compare/%s%s?expand=1" % (where, base + "..." if base else "", branch), "open": True}


def checks(folder):
    """the branch's pull request and its checks, with gh"""
    if not shutil.which("gh") or not github(folder):
        return {}
    try:
        d = json.loads(run(folder, "pr", "view", "--json", "url,number,state,isDraft,statusCheckRollup,mergeable,reviewDecision", program="gh"))
    except ValueError:
        return {}
    rows = [(c.get("name") or c.get("context") or "?", (c.get("conclusion") or c.get("state") or c.get("status") or "").upper())
            for c in d.pop("statusCheckRollup") or []]
    good = ("SUCCESS", "NEUTRAL", "SKIPPED")
    bad = [n for n, s in rows if s in ("FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE")]
    return dict(d, bad=bad, good=sum(s in good for _, s in rows), waiting=len(rows) - len(bad) - sum(s in good for _, s in rows))
