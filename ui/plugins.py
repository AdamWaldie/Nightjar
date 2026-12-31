"""Plugins: sets of Agent Skills added to this computer, from a short list or from the user's own zip or GitHub link.

What is used of a plugin (the layout Claude Code's have) is its skills (<any folder>/SKILL.md, with the files beside it)
and its commands (commands/*.md, each made a skill), and of one the user added its agents (agents/*.md, kinds of thread
the coordinator can start) and its MCP servers (connectors.py). A skill or an agent is text for the model; a script in it
runs only as a command of a thread, by the project's permissions. An MCP server is a program that runs by itself: it is
added turned off, with its command shown. A plugin's hooks are not run.

A plugin of the list is one commit of its repository, and the files taken from it must have the hash written here: what
is installed is what was looked at. To move one on, read the new commit's files and change `commit` and `sha256`
(`python3 ui/plugins.py ID` prints the hash of what the commit holds).

Each plugin is a folder of <colibri's home>/plugins or ~/.agents/plugins (skills.plugins_home). Standard library only."""
import base64
import hashlib
import io
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile

import connectors
import roles
import tools

MAX_ZIP = 60 << 20        # downloaded or sent
MAX_FILES, MAX_BYTES = 3000, 60 << 20      # taken out of one
MAX_SKILLS = 60           # of one plugin: a model reads every name
MAX_MARKET_PLUGINS = 500  # a marketplace may list
AGENT_MAX = 32 << 10
NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")

ACS = {"repo": "mukul975/Anthropic-Cybersecurity-Skills", "commit": "80a9124e68d28cf604bf14972b7f9a6691253e73",
       "license": "Apache-2.0"}
TOB = {"repo": "trailofbits/skills", "commit": "c8b882174a4a67ef0ff56ea9eb1f02fd62e764e5", "license": "CC BY-SA 4.0"}


def _acs(names):
    return ["skills/" + n for n in names.split()]


def _tob(names):
    return ["plugins/%s/skills/%s" % tuple(n.split("/")) if "/" in n else "plugins/%s/skills/%s" % (n, n) for n in names.split()]


CATALOG = [
    dict(ACS, id="soc-hunting", name="SOC and threat hunting",
         about="Sigma rules, SIEM tuning, false positives, hunts for beaconing, LOLBins, PowerShell, exfiltration, "
               "credential theft and lateral movement, ATT&CK mapping",
         sha256="a4a56868eaf129b3004bf49a109eea9095a6fbb0ae6f53b4e6fdf86fa56adc88", skills=_acs(
             "building-detection-rules-with-sigma implementing-siem-use-case-tuning performing-false-positive-reduction-in-siem "
             "building-threat-hunt-hypothesis-framework hunting-for-command-and-control-beaconing "
             "hunting-for-living-off-the-land-binaries hunting-for-anomalous-powershell-execution "
             "hunting-for-data-exfiltration-indicators detecting-credential-dumping-techniques "
             "detecting-lateral-movement-in-network detecting-kerberoasting-attacks mapping-mitre-attack-techniques")),
    dict(ACS, id="microsoft-cloud", name="Microsoft 365, Entra and Azure",
         about="Sentinel, Microsoft 365 and Azure audit logs, service principals, Entra attack tools in the logs, Defender, "
               "Conditional Access",
         sha256="4e6f1eab600ecbe675b4b6b8477fb88972ae60a68ac577fc03f4722a02c8630a", skills=_acs(
             "building-cloud-siem-with-sentinel analyzing-office365-audit-logs-for-compromise "
             "analyzing-azure-activity-logs-for-threats detecting-azure-service-principal-abuse detecting-azure-lateral-movement "
             "detecting-entra-offensive-tools-in-graph-logs securing-azure-with-microsoft-defender "
             "implementing-conditional-access-policies-azure-ad")),
    dict(ACS, id="incident-forensics", name="Incident response and forensics",
         about="Playbooks, ransomware, phishing, containment in the cloud, Hayabusa, Chainsaw, KAPE, Volatility, Velociraptor, "
               "YARA and indicators from samples",
         sha256="65fe10b630b487d241aa090e0e842e5af9c8fe193981d671075a1ed9879b0860", skills=_acs(
             "triaging-security-incident-with-ir-playbook performing-ransomware-response investigating-phishing-email-incident "
             "generating-forensic-timelines-with-hayabusa hunting-evtx-with-chainsaw triaging-windows-with-kape "
             "performing-memory-forensics-with-volatility3 fleet-hunting-with-velociraptor performing-malware-triage-with-yara "
             "extracting-iocs-from-malware-samples performing-cloud-incident-containment-procedures")),
    dict(TOB, id="code-security", name="Code review and security",
         about="Trail of Bits: review of a change, dangerous APIs, dependencies, false positives, variants of a bug, SARIF, "
               "Semgrep and YARA rules, CVSS 4.0, GitHub Actions, modern Python, property and mutation tests",
         sha256="aa0a9652a3f1b86bacf5d48aa99f8d12faa52bc1458a379041836eb3d036eb70", skills=_tob(
             "differential-review sharp-edges supply-chain-risk-auditor fp-check variant-analysis static-analysis/sarif-parsing "
             "agentic-actions-auditor vulnerability-triage-brocards cvss-scoring yara-authoring/yara-rule-authoring "
             "semgrep-rule-creator modern-python property-based-testing mutation-testing"))]


def root():
    return tools.skills().plugins_home()


def installed():
    out = []
    try:
        names = sorted(os.listdir(root()))
    except OSError:
        return out
    for n in names:
        try:
            with open(os.path.join(root(), n, "plugin.json"), encoding="utf-8") as f:
                out.append(dict(json.load(f), id=n))
        except (OSError, ValueError):
            continue
    return out


def listing():
    return {"catalog": [{k: p[k] for k in ("id", "name", "about", "repo", "license")} | {"skills": len(p["skills"])}
                        for p in CATALOG], "installed": installed(), "marketplaces": marketplaces()}


def agents(folder=""):
    """{name: {"about", "text", "reads"}}: the kinds of worker of the project's folder, Claude Code's if turned on, and the plugins'"""
    out, parse = {}, tools.skills().parse
    for d in ([os.path.join(folder, ".claude", "agents")] if folder else []) + [
            os.path.join(os.path.expanduser("~"), ".claude", "agents")] * tools.skills().others_on() + [
            os.path.join(root(), p["id"], ".root", "agents") for p in installed()]:
        try:
            names = sorted(n for n in os.listdir(d) if n.endswith(".md"))
        except OSError:
            continue
        for n in names[:MAX_SKILLS]:
            try:
                with open(os.path.join(d, n), encoding="utf-8", errors="replace") as f:
                    meta, text = parse(f.read(AGENT_MAX))
            except OSError:
                continue
            can = meta.get("tools")
            out.setdefault(meta.get("name") or n[:-3], {
                "about": meta.get("description", "")[:300], "text": text,
                "reads": bool(can) and not re.search(r"\b(Write|Edit|MultiEdit|Bash)\b", can)})
    return out


def github_zip(repo, ref):
    req = urllib.request.Request("https://codeload.github.com/%s/zip/%s" % (repo, ref), headers={"User-Agent": "colibri"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read(MAX_ZIP + 1)
    except urllib.error.HTTPError as e:
        raise ValueError("GitHub has no public repository or branch at this link (%d): for a private one, import its zip"
                         % e.code) from None
    if len(data) > MAX_ZIP:
        raise ValueError("this repository is too large")
    return data


def files_of(data, sub="", strip=True):
    """(the zip, {path: entry}) of a zip: plain files with safe names. `strip` takes GitHub's own top folder away"""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("not a zip file") from None
    out = {}
    for i in z.infolist():
        path = i.filename.replace("\\", "/")
        if strip:
            path = path.partition("/")[2]
        parts = path.split("/")
        # a link, a way out of the folder, a name Windows cannot hold: never written
        if i.is_dir() or not path or stat.S_ISLNK(i.external_attr >> 16) or any(
                p in ("", ".", "..") or re.search(r'[<>:"|?*\x00-\x1f]', p) or p[-1] in " ." for p in parts):
            continue
        if sub and not path.startswith(sub + "/"):
            continue
        out[path[len(sub) + 1:] if sub else path] = i
    return z, out


def take(z, files, picks=None):
    """({skill name: {file: bytes}}, what was left out) of the skills in a zip; `picks`: only these folders"""
    parse, name_ok = tools.skills().parse, tools.skills().NAME_RE.match
    folders = picks or sorted(p[:-len("SKILL.md")].rstrip("/") for p in files if p == "SKILL.md" or p.endswith("/SKILL.md"))
    if len(folders) > MAX_SKILLS:
        raise ValueError("%d skills: too many for a model to choose from. Give the link of one of its folders" % len(folders))
    out, size, count = {}, 0, 0

    def read(path):
        nonlocal size, count
        size, count = size + files[path].file_size, count + 1
        if size > MAX_BYTES or count > MAX_FILES:
            raise ValueError("this plugin is too large")
        try:
            return z.read(files[path])
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError):      # damaged, or with a password
            raise ValueError("the zip cannot be read: " + path) from None
    for folder in folders:
        at = folder + "/" if folder else ""
        if at + "SKILL.md" not in files:
            raise ValueError("the skill is not there: " + folder)
        body = {p[len(at):]: read(p) for p in sorted(files) if p.startswith(at)}
        name = parse(body["SKILL.md"].decode("utf-8", "replace"))[0].get("name") or folder.rpartition("/")[2]
        if name_ok(name):
            out.setdefault(name, body)
    if not picks:
        for p in sorted(files):
            found = re.fullmatch(r"(?:.*/)?commands/([A-Za-z0-9][\w.-]*)\.md", p)
            if found and not any(p.startswith(f + "/") for f in folders) and name_ok(found[1]) and found[1] not in out:
                text = read(p).decode("utf-8", "replace")
                meta, rest = parse(text)
                out[found[1]] = {"SKILL.md": ("---\nname: %s\ndescription: %s\n---\n\n%s\n" % (
                    found[1], meta.get("description", ""), rest)).encode()}
    return out


def whole(z, files):
    """{file: bytes} of a plugin that has agents or MCP servers: a server runs scripts from anywhere in it. Only one
    whose own folder is at the top; a repository of many plugins is taken for its skills"""
    if not any(p == ".mcp.json" or re.fullmatch(r"agents/[^/]+\.md", p) for p in files):
        return {}
    if len(files) > MAX_FILES or sum(i.file_size for i in files.values()) > MAX_BYTES:
        raise ValueError("this plugin is too large")
    return {p: z.read(i) for p, i in files.items()}


def servers(pid, body):
    """the plugin's MCP servers become connectors, turned off"""
    try:
        text = body[".mcp.json"].decode("utf-8")
        inside = json.dumps(os.path.join(root(), pid, ".root"))[1:-1]
        new = connectors.from_json(text.replace("${CLAUDE_PLUGIN_ROOT}", inside))
    except (KeyError, ValueError):
        return 0
    connectors.keep(new, **{"from": pid})
    return len(new)


def digest(taken):
    h = hashlib.sha256()
    for skill in sorted(taken):
        for path in sorted(taken[skill]):
            h.update(("%s/%s\0%d\0" % (skill, path, len(taken[skill][path]))).encode() + taken[skill][path])
    return h.hexdigest()


def write(pid, about, taken, legal, more=None):
    """the plugin's folder, whole or not at all; one with the same id is replaced"""
    if not taken and not more:
        raise ValueError("no skills and no commands in it")
    home, new = root(), os.path.join(root(), ".new-" + pid)
    os.makedirs(home, exist_ok=True)
    shutil.rmtree(new, ignore_errors=True)
    try:
        for path, data in [(s + "/" + p, d) for s, body in taken.items() for p, d in body.items()] + list(legal.items()) + [
                (".root/" + p, d) for p, d in (more or {}).items()]:
            to = os.path.join(new, *path.split("/"))
            os.makedirs(os.path.dirname(to), exist_ok=True)
            with open(to, "wb") as f:
                f.write(data)
        with open(os.path.join(new, "plugin.json"), "w", encoding="utf-8") as f:
            json.dump(dict(about, skills=sorted(taken)), f, ensure_ascii=False, indent=1)
        remove(pid, missing_ok=True)
        os.replace(new, os.path.join(home, pid))
    finally:
        shutil.rmtree(new, ignore_errors=True)


def remove(pid, missing_ok=False):
    path = os.path.join(root(), pid)
    if not isinstance(pid, str) or not NAME.fullmatch(pid) or not os.path.isfile(os.path.join(path, "plugin.json")):
        if missing_ok and not os.path.lexists(path):
            return
        raise ValueError("no such plugin")
    for c in connectors.load():
        if c.get("from") == pid:
            connectors.remove(c["id"])
    shutil.rmtree(path)


def _markets_file():
    import brand
    return os.path.join(brand.home(), "marketplaces.json")


def marketplaces():
    """the marketplaces the user added: [{id, name, repo, commit, plugins:[{name, about, url, skills}]}]"""
    try:
        with open(_markets_file(), encoding="utf-8") as f:
            rows = json.load(f)
        return rows if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []


def _markets_store(rows):
    path = _markets_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _gh_repo_url(url, ref=None):
    found = re.search(r"github\.com[/:]([\w-]+/[\w.-]+?)(?:\.git)?/?$", str(url))
    return found and "github.com/%s%s" % (found[1], "/tree/%s" % ref if ref and re.fullmatch(r"[\w.-]+", str(ref)) else "")


def market_url(repo, commit, source):
    """a GitHub link add({"url"}) can install, or None for a source colibri cannot fetch (npm, a local path, a non-GitHub git)"""
    if isinstance(source, str):
        if "://" in source or source.startswith("git@"):
            return _gh_repo_url(source)
        sub = source.strip().strip("/")
        sub = re.sub(r"^\.(/|$)", "", sub)       # "./" is the top of the repository
        if any(p in ("", ".", "..") for p in sub.split("/") if sub):
            return None
        return "github.com/%s/tree/%s%s" % (repo, commit, "/" + sub if sub else "")
    if isinstance(source, dict):
        kind = source.get("source")
        if kind in ("url", "git"):
            return _gh_repo_url(source.get("url"), source.get("ref"))
        if kind == "github" and source.get("repo"):
            return market_url(str(source["repo"]), source.get("ref") or "HEAD",
                              "./" + str(source.get("path") or "").strip("/")) if source.get("path") else _gh_repo_url(
                                  "github.com/" + str(source["repo"]), source.get("ref"))
    return None


def marketplace_add(b):
    """add a marketplace: a public GitHub repository (`url`) holding .claude-plugin/marketplace.json"""
    roles.need("plugins")
    found = re.fullmatch(r"(?:https://)?github\.com/([\w-]+/[\w.-]+?)(?:\.git)?/?(?:/tree/([\w.-]+))?/?", str(b.get("url") or "").strip())
    if not found:
        raise ValueError("a link like https://github.com/owner/repository")
    repo, ref = found[1], found[2] or "HEAD"
    z, files = files_of(github_zip(repo, ref))
    try:
        raw = z.read(files[".claude-plugin/marketplace.json"])
    except KeyError:
        raise ValueError("no .claude-plugin/marketplace.json in that repository") from None
    if len(raw) > 1 << 20:
        raise ValueError("the marketplace file is too large")
    try:
        doc = json.loads(raw)
    except ValueError:
        raise ValueError("the marketplace file is not valid JSON") from None
    rows = doc.get("plugins") if isinstance(doc, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError("that marketplace lists no plugins")
    if len(rows) > MAX_MARKET_PLUGINS:
        raise ValueError("that marketplace lists too many plugins")
    commit = z.comment.decode("ascii", "replace")[:64] or ref
    out = [{"name": str(p.get("name"))[:80], "about": str(p.get("description") or "")[:400],
            "url": market_url(repo, commit, p.get("source")),
            "skills": [str(s).strip("/").removeprefix("./") for s in p["skills"]] if isinstance(p.get("skills"), list) else []}
           for p in rows if isinstance(p, dict) and p.get("name")]
    if not any(p["url"] for p in out):
        raise ValueError("that marketplace lists no plugins colibri can install")
    mid = re.sub(r"[^a-z0-9]+", "-", str(doc.get("name") or repo.rpartition("/")[2]).lower()).strip("-")[:60] or "marketplace"
    kept = [m for m in marketplaces() if m.get("id") != mid]
    kept.append({"id": mid, "name": str(doc.get("name") or mid)[:80], "repo": repo, "commit": commit, "plugins": out})
    _markets_store(kept)
    return {"id": mid, "plugins": sum(bool(p["url"]) for p in out)}


def marketplace_remove(mid):
    rows = marketplaces()
    kept = [m for m in rows if m.get("id") != mid]
    if len(kept) == len(rows):
        raise ValueError("no such marketplace")
    _markets_store(kept)


def licences(z, files):
    return {p: z.read(i) for p, i in files.items() if re.fullmatch(r"(LICEN[CS]E|NOTICE)(\.\w+)?", p, re.I) and i.file_size < 1 << 20}


def from_catalog(p):
    z, files = files_of(github_zip(p["repo"], p["commit"]))
    return z, files, take(z, files, p["skills"])


def add(b):
    """install one of the list (`id`), a marketplace's (`market`, `plugin`), a public GitHub link (`url`) or a zip (`zip` in base64, `name` its file name)"""
    roles.need("plugins")
    if b.get("id"):
        p = next((p for p in CATALOG if p["id"] == b["id"]), None)
        if p is None:
            raise ValueError("no such plugin")
        z, files, taken = from_catalog(p)
        if digest(taken) != p["sha256"]:
            raise ValueError("what GitHub sent is not what was checked: not installed")
        write(p["id"], {k: p[k] for k in ("name", "about", "license", "repo", "commit")}, taken, licences(z, files))
        return {"id": p["id"], "skills": sorted(taken)}
    picks = None
    if b.get("market"):       # a plugin of an added marketplace, by name
        listed = next((p for m in marketplaces() if m.get("id") == b["market"] for p in m["plugins"]
                       if p["name"] == b.get("plugin") and p["url"]), None)
        if listed is None:
            raise ValueError("no such plugin")
        b = {"url": listed["url"]}
        # several plugins at one address (anthropics/skills): each is its own list of skills, not all the repository
        if sum(p["url"] == listed["url"] for m in marketplaces() for p in m["plugins"]) > 1:
            picks = listed.get("skills") or None
    if b.get("url"):
        found = re.fullmatch(r"(?:https://)?github\.com/([\w-]+/[\w.-]+?)(?:\.git)?/?(?:/tree/([\w.-]+)(?:/([^?#]+?))?/?)?",
                             str(b["url"]).strip())
        if not found:
            raise ValueError("a link like https://github.com/owner/repository, or one of its folders")
        repo, ref, sub = found[1], found[2] or "HEAD", found[3] or ""
        z, files = files_of(github_zip(repo, ref), sub)
        name, about = (sub or repo).rpartition("/")[2], {"repo": repo, "commit": z.comment.decode("ascii", "replace")[:64]}
    else:
        try:
            data = base64.b64decode(str(b.get("zip") or ""), validate=True)
        except ValueError:
            raise ValueError("not a zip file") from None
        z, files = files_of(data, strip=False)
        tops = {p.partition("/")[0] for p in files}
        if len(tops) == 1 and "SKILL.md" not in files:      # the folder itself was zipped
            z, files = files_of(data, tops.pop(), strip=False)
        name, about = re.sub(r"\.(zip|plugin|skill)$", "", str(b.get("name") or "plugin"), flags=re.I), {}
    try:
        meta = json.loads(z.read(files[".claude-plugin/plugin.json"]))
        name, about["about"] = str(meta.get("name") or name), str(meta.get("description") or "")[:400]
    except (KeyError, ValueError, AttributeError):
        pass
    if picks:
        name, about["about"] = listed["name"], listed["about"]
    pid = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "plugin"
    if any(p["id"] == pid for p in CATALOG):
        pid += "-own"
    taken, more = take(z, files, picks), {} if picks else whole(z, files)
    write(pid, dict(about, name=name[:80]), taken, licences(z, files), more)
    return {"id": pid, "skills": sorted(taken), "agents": sum(p.startswith("agents/") for p in more),
            "hooks": not picks and "hooks/hooks.json" in files, "servers": servers(pid, more)}


if __name__ == "__main__":
    for entry in CATALOG:
        if entry["id"] in sys.argv[1:] or not sys.argv[1:]:
            print(entry["id"], digest(from_catalog(entry)[2]))
