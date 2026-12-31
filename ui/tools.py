"""The tools a project's threads work with (projects.py): files in the project's folder, commands, skills, and
the security ones (soctools.py). A model asks, projects.py decides whether it needs the user's yes, by `risk`:

    read    looks only                          never asked
    edit    changes a file in the folder        asked, or allowed for the project
    run     runs a command                      asked, or this exact command allowed for the project
    guard   changes a file that other programs execute (.git, .vscode, ...), or a skill: asked each time

File paths stay inside the folder, links followed. A command does not: it runs with this user's rights, which
is why it is asked for. Standard library only."""
import difflib
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import docs
import office
import roles
import soctools

READ_MAX = 20 << 20
LIST_MAX = 400
FOUND_MAX = 200
DIFF_MAX = 20000
OUT_MAX = 50 << 20       # a command that writes more than this is ended
SHOWN_MAX = 8000         # of a command's output on the page
SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache"}
GUARDED = {".git", ".gitmodules", ".gitconfig", ".vscode", ".idea", ".husky", ".github", ".envrc", ".claude", ".agents", ".cursor",
           ".devcontainer", ".mcp.json", ".bashrc", ".bash_profile", ".profile", ".zshrc", ".zprofile"}
SECRETS = ("COLI_API_KEY", "COLI_UI_PASSWORD", "COLI_UI_PROXY_KEY", "HF_TOKEN", "HUGGING_FACE_HUB_TOKEN")
DOCUMENTS = (".pdf", ".docx", ".odt", ".pptx", ".xlsx", ".ods", ".odp", ".epub", ".rtf")


def schema(name, description, /, **props):
    """a tool as the chat API takes it. A property's text starting with "optional" makes it optional"""
    kinds = {"offset": "integer", "limit": "integer", "timeout": "integer", "replace_all": "boolean", "background": "boolean"}
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": {k: {"type": kinds.get(k, "string"), "description": v} for k, v in props.items()},
        "required": [k for k, v in props.items() if not v.startswith("optional")]}}}


WEB = [schema("search", "Search the web.", query="the search words"),
       schema("open", "Read a web page from the results.", url="the page's full address")]
SKILL = [schema("use_skill", "Read a skill's instructions, or one of the files it names.", name="the skill's name",
                file="optional: a file inside the skill, as its instructions name it",
                offset="optional: the character to start from, for a long text")]
SAVE_SKILL = [schema("save_skill", "Create a skill, or replace one you saved. The user is shown it and says yes.",
                     name="lower case words joined by hyphens", description="what it does and when to use it",
                     instructions="the skill's text, in markdown")]
READING = [
    schema("list_files", "List the files below a folder of the project.", path="optional: the folder, default the project's"),
    schema("read_file", "Read a text file, a document (PDF, Word, Excel, PowerPoint, ...) or the text in a picture, with line numbers.",
           path="the file", offset="optional: the first line, default 1", limit="optional: how many lines, default 400"),
    schema("search_files", "Find lines that contain a text (not a regular expression, any case) in the project's files.",
           text="what to look for; several alternatives are separated by |", path="optional: a folder or file to look in")]
WRITING = [
    schema("write_file", "Create a file, or replace all of it. A path ending in .docx or .pptx makes a Word or PowerPoint file from "
           "Markdown (a slide for each # or ## heading), one ending in .xlsx an Excel file from CSV.", path="the file", content="its whole content"),
    schema("edit_file", "Replace a piece of a file.", path="the file",
           old_text="the exact text to replace, with enough around it to occur once", new_text="what to put there",
           replace_all="optional: true replaces every occurrence"),
    schema("run_command", "Run a shell command in the project's folder and read its output. It gets no keyboard input.",
           command="the command", timeout="optional: seconds before it is ended, default 120, at most 600",
           background="optional: true for one that goes on, such as a development server: returns at once with its id"),
    schema("read_output", "Read what a background command has written, and whether it still runs.", job="the id run_command gave"),
    schema("stop_command", "Stop a background command.", job="the id run_command gave")]


def schemas(folder, soc, worker):
    out = (READING + (WRITING if worker else [])) if folder else []
    if not roles.can("commands"):
        out = [t for t in out if t["function"]["name"] not in ("run_command", "read_output", "stop_command")]
    import speech       # it uses this module
    return out + (soctools.schemas(bool(folder)) if soc and roles.can("soc") else []) + speech.schemas()


def cut(text, n):
    """at most n characters: the start and the end, which is where a command says what went wrong"""
    text = str(text)
    if len(text) <= n:
        return text
    head = n * 2 // 3
    return "%s\n[... %d characters cut ...]\n%s" % (text[:head], len(text) - n, text[len(text) - (n - head):])


def plain(text):
    """what the user is asked about, with the characters that hide or turn around a part of it written out"""
    return re.sub("[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b\u200e\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff]", lambda m: "<U+%04X>" % ord(m[0]), text)


def shell_words():
    if os.name == "nt":
        return "Commands run in cmd.exe on Windows; call PowerShell with: powershell -NoProfile -Command \"...\"."
    return "Commands run in sh on %s." % ("macOS" if sys.platform == "darwin" else "Linux")


def skills():
    """c/skills.py: beside this folder in a release, in c/ in a source tree"""
    above = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    here = next((p for p in (above, os.path.join(above, "c")) if os.path.isfile(os.path.join(p, "skills.py"))), above)
    if here not in sys.path:
        sys.path.append(here)
    import skills as found
    return found


def clients_root():
    """COLI_CLIENTS_DIR: a folder with one folder for each client (its CLAUDE.md, its skills, its incidents); '' when not set"""
    root = os.environ.get("COLI_CLIENTS_DIR", "").strip()
    return os.path.realpath(os.path.expanduser(root)) if root else ""


def clients():
    root = clients_root()
    return sorted(n for n in os.listdir(root) if not n.startswith(".") and os.path.isdir(os.path.join(root, n))) if os.path.isdir(root) else []


def client_folder(folder):
    """the folder of the client a project's folder is in, '' when it is in none"""
    root = clients_root()
    if not (root and folder):
        return ""
    try:
        rel = os.path.relpath(os.path.realpath(folder), root)
    except ValueError:      # Windows: another drive
        return ""
    return "" if rel == "." or rel.split(os.sep)[0] == ".." else os.path.join(root, rel.split(os.sep)[0])


def client_of(folder):
    return os.path.basename(client_folder(folder))


def kept_apart(path):
    """on a team's server, a role without commands does not write where the programs this page starts read their settings
    and their code: this page's own data and the home folder. A file there would be a command by another way"""
    if roles.can("commands"):
        return
    skills()
    from setup_flow import setup_home
    for own in (os.path.realpath(setup_home()), os.path.realpath(os.path.expanduser("~"))):
        if os.path.commonpath([own, os.path.realpath(path)]) == own:
            raise roles.Refused("Your role on this server does not allow files in %s: choose a folder elsewhere, such as /data/work." % own)


def check_folder(path):
    """the project folder the user named, made if only its last part is missing"""
    path = os.path.realpath(os.path.expanduser(path))
    if clients_root() and not client_folder(path):
        raise ValueError("choose a folder inside a client's: %s%s<client>%s..." % (clients_root(), os.sep, os.sep))
    kept_apart(path)
    if path == os.path.dirname(path) or path == os.path.realpath(os.path.expanduser("~")):
        raise ValueError("choose a folder inside your home, not all of it")
    if not os.path.isdir(path):
        if not os.path.isdir(os.path.dirname(path)):
            raise ValueError("there is no folder " + os.path.dirname(path))
        os.mkdir(path)
    return path


def inside(folder, path):
    """the real path of a file the model names, which must be in the folder"""
    root = os.path.realpath(folder)
    full = os.path.realpath(os.path.join(root, str(path or ".")))
    try:
        if os.path.commonpath([root, full]) == root:
            return full
    except ValueError:      # Windows: another drive
        pass
    raise ValueError("%s is outside the project's folder" % path)


def kill(proc):
    """a command and what it started"""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass


class Call:
    def __init__(self, risk, go, key="", **shown):
        self.risk, self.go, self.key, self.shown = risk, go, key, shown
        shown.update({k: plain(shown[k]) for k in ("command", "diff") if k in shown})


def number(args, key, default, low, high):
    try:
        return min(high, max(low, int(args.get(key) or default)))
    except (TypeError, ValueError):
        raise ValueError(key + ": a number")


def string(args, key):
    if not isinstance(args.get(key), str):
        raise ValueError(key + ": a string is missing")
    return args[key]


def skill_dirs(folder=""):
    """where skills are: this computer's, then the ones the project's folder brings"""
    return skills().skill_dirs() + [os.path.join(f, d, "skills") for f in dict.fromkeys((client_folder(folder), folder))
                                    for d in (".claude", ".agents") if f]


def prepare(name, args, folder, soc, worker):
    """what a call would do, before it does it"""
    offered = {t["function"]["name"] for t in schemas(folder, soc, worker) + SKILL + SAVE_SKILL}
    if name not in offered:
        raise ValueError("there is no tool %s. There are: %s" % (name, ", ".join(sorted(offered))))
    if name in ("use_skill", "save_skill"):
        return use_skill(args, folder) if name == "use_skill" else save_skill(args, folder)
    if name in soctools.NAMES:
        label, go = soctools.prepare(name, args, (lambda p: inside(folder, p)) if folder else None)
        return Call("read", lambda R: go(), label=label)
    if name == "translate_text":
        import speech
        label, go = speech.prepare(args)
        return Call("read", lambda R: go(), label=label)
    return {"list_files": list_files, "read_file": read_file, "search_files": search_files, "write_file": write_file,
            "edit_file": edit_file, "run_command": run_command, "read_output": background,
            "stop_command": lambda a, f: background(a, f, True)}[name](args, folder)


# ---------------------------------------------------------------- reading
def walk(top):
    if os.path.isfile(top):
        yield top
        return
    for where, dirs, files in os.walk(top):
        dirs[:] = sorted(d for d in dirs if d not in SKIP)
        for f in sorted(files):
            yield os.path.join(where, f)


def list_files(args, folder):
    top = inside(folder, args.get("path"))

    def go(R):
        if not os.path.isdir(top):
            raise ValueError("no such folder")
        root, out = os.path.realpath(folder), []
        for path in walk(top):
            R.check()
            if len(out) == LIST_MAX:
                out.append("[more files: list a folder below]")
                break
            try:
                out.append("%s (%d bytes)" % (os.path.relpath(path, root), os.path.getsize(path)))
            except OSError:
                continue
        return "\n".join(out) or "(empty)"
    return Call("read", go, label=os.path.relpath(top, os.path.realpath(folder)))


def load(path):
    if not os.path.isfile(path):
        raise ValueError("no such file")
    if os.path.getsize(path) > READ_MAX:
        raise ValueError("larger than %d MB: use a command or search_files" % (READ_MAX >> 20))
    with open(path, "rb") as f:
        return f.read()


def text_of(path):
    data = load(path)
    if path.lower().endswith(DOCUMENTS + docs.SOUNDS + docs.PICTURES):
        return docs.extract(os.path.basename(path), data)["text"]
    if b"\0" in data[:4096] and data[:2] not in (b"\xff\xfe", b"\xfe\xff"):
        raise ValueError("a binary file")
    return docs._decode(data)


def read_file(args, folder):
    path = inside(folder, string(args, "path"))
    first, n = number(args, "offset", 1, 1, 1 << 40), number(args, "limit", 400, 1, 5000)

    def go(R):
        lines = text_of(path).splitlines()
        out = ["%d\t%s" % (i, line) for i, line in enumerate(lines[first - 1:first - 1 + n], first)]
        if first - 1 + n < len(lines):
            out.append("[lines %d to %d of %d: go on with offset %d]" % (first, first - 1 + n, len(lines), first + n))
        return "\n".join(out) or "(nothing there: the file has %d lines)" % len(lines)
    return Call("read", go, label=args["path"])


def search_files(args, folder):
    words = [w.lower() for w in string(args, "text").split("|") if w]
    if not words:
        raise ValueError("text: nothing to look for")
    top = inside(folder, args.get("path"))

    def go(R):
        root, out = os.path.realpath(folder), []
        for path in walk(top):
            R.check()
            try:
                inside(folder, path)            # a link in the folder can point out of it
                with open(path, "rb") as f:     # line by line: a log can be larger than the memory
                    if b"\0" in f.read(4096):
                        continue
                    f.seek(0)
                    for i, raw in enumerate(iter(lambda: f.readline(1 << 16), b""), 1):
                        if i % 100000 == 0:
                            R.check()
                        line = raw.decode("utf-8", "replace")
                        if any(w in line.lower() for w in words):
                            out.append("%s:%d: %s" % (os.path.relpath(path, root), i, line.strip()[:400]))
                            if len(out) == FOUND_MAX:
                                return "\n".join(out) + "\n[more: narrow the search]"
            except (OSError, ValueError):
                continue
        return "\n".join(out) or "Nothing found."
    return Call("read", go, label=args["text"])


# ---------------------------------------------------------------- changing
def change(args, folder, new, make=None):
    """a call that gives a file the content new(the old one, None for a new file); `make`: its bytes, for an Office file"""
    path = inside(folder, string(args, "path"))
    kept_apart(path)
    if os.path.isdir(path):
        raise ValueError("that is a folder")
    rel = os.path.relpath(path, os.path.realpath(folder))

    def read():
        if not os.path.exists(path):
            return None
        if make:
            return load(path)
        try:
            return load(path).decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("not a UTF-8 text file: change it with a command")
    before = read()
    after = new(before)
    diff = "\n".join(difflib.unified_diff((before if before and not make else "").splitlines(), after.splitlines(), rel, rel, lineterm=""))

    def go(R):
        if inside(folder, args["path"]) != path or read() != before:
            raise ValueError("the file changed in the meantime: read it again")
        content = make(after) if make else after.encode("utf-8")
        # for a rewind that puts the files back (projects.restore)
        call.shown.update(before=None if before is None else R.keep(before if make else before.encode("utf-8")), after=R.keep(content))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".coli-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(content)
            if before is not None:
                shutil.copymode(path, tmp)
            else:
                mask = os.umask(0)
                os.umask(mask)
                os.chmod(tmp, 0o666 & ~mask)
            os.replace(tmp, path)
        except BaseException:
            os.unlink(tmp)
            raise
        return "Saved " + rel
    guarded = any(part.lower().partition(":")[0].rstrip(". ") in GUARDED for part in rel.split(os.sep))
    call = Call("guard" if guarded else "edit", go, label=rel, diff=cut(diff, DIFF_MAX), new=before is None)
    return call


def write_file(args, folder):
    content = string(args, "content")
    return change(args, folder, lambda old: content, office.MAKE.get(os.path.splitext(string(args, "path"))[1].lower()))


def edit_file(args, folder):
    find, put = string(args, "old_text"), string(args, "new_text")

    def new(old):
        if old is None:
            raise ValueError("no such file: create it with write_file")
        a, b = find, put
        if "\r\n" in old and "\r\n" not in a:       # the model does not see a Windows file's line ends
            a, b = a.replace("\n", "\r\n"), b.replace("\r\n", "\n").replace("\n", "\r\n")
        n = old.count(a) if a else 0
        if not n:
            raise ValueError("old_text is not in the file: read it again and copy it exactly, without the line numbers")
        if n > 1 and args.get("replace_all") is not True:
            raise ValueError("old_text occurs %d times: add the lines around it, or set replace_all" % n)
        return old.replace(a, b)
    return change(args, folder, new)


def boxed(command, folder):
    """the command as bubblewrap runs it: it writes in the project's folder, reads its client's, and this user's home,
    colibri's (the connectors' keys, the other projects) and the other clients are not there"""
    client, bwrap = client_folder(folder), shutil.which("bwrap")
    if not client:
        raise ValueError("with clients, a command runs only in a client's folder")
    if not bwrap:
        raise ValueError("with clients, a command needs bubblewrap (bwrap) on this computer")
    hidden = dict.fromkeys(os.path.realpath(os.path.expanduser(h)) for h in ("~", os.environ.get("COLI_SETUP_HOME"), clients_root()) if h)
    return ([bwrap, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp"]
            + [x for h in hidden for x in ("--tmpfs", h)] + ["--ro-bind", client, client, "--bind", folder, folder,
            "--unshare-pid", "--die-with-parent", "--chdir", folder, "/bin/sh", "-c", command])


def popen(command, folder, out):
    roles.need("commands")
    env = {k: v for k, v in os.environ.items() if k.upper() not in SECRETS}
    own = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    if clients_root():
        command, env = boxed(command, os.path.realpath(folder)), {k: v for k, v in env.items() if k in ("PATH", "HOME", "LANG", "LC_ALL", "TERM", "TZ")}
    return subprocess.Popen(command, shell=isinstance(command, str), cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=out,
                            stderr=subprocess.STDOUT, **own)


def background(args, folder, stop=False):
    jid = string(args, "job").strip()
    call = Call("read", None, label=jid)

    def go(R):
        import jobs       # it uses this module
        job = jobs.find(jid, R.conv.get("project") or R.conv["id"])
        if stop:
            jobs.stop(job)
        text = jobs.output(job)
        call.shown.update(label=job["command"].splitlines()[0][:200], output=cut(text, SHOWN_MAX))
        return "%s\n%s" % (jobs.state(job), text or "(no output)")
    call.go = go
    return call


def run_command(args, folder):
    command = string(args, "command").strip()
    if not command:
        raise ValueError("command: empty")
    limit = number(args, "timeout", 120, 1, 600)
    call = Call("run", None, key=command, label=plain(command.splitlines()[0][:200]), command=command)

    def start(R):
        import jobs
        job = jobs.start(command, folder, R.conv.get("project") or R.conv["id"])
        end = time.monotonic() + 5      # what it says at first: an address, or why it does not start
        while time.monotonic() < end and job["proc"].poll() is None and not job["url"]:
            R.check()
            time.sleep(.1)
        text = jobs.output(job)
        call.shown.update(output=cut(text, SHOWN_MAX), exit=job["proc"].poll())
        return "In the background: %s\n%s" % (jobs.state(job), text or "(no output yet)")

    def go(R):
        with tempfile.TemporaryFile() as out:       # not a pipe: what it leaves running would hold that open
            proc = popen(command, folder, out)
            R.procs.add(proc)
            end, note = time.monotonic() + limit, ""
            try:
                while proc.poll() is None:
                    R.check()
                    if time.monotonic() > end:
                        note = "\n[ended after %d seconds]" % limit
                    elif os.fstat(out.fileno()).st_size > OUT_MAX:
                        note = "\n[ended: too much output]"
                    if note:
                        break
                    time.sleep(.05)
            finally:
                kill(proc)
                proc.wait()
                R.procs.discard(proc)
            size = out.seek(0, 2)
            out.seek(0)
            data = out.read(100000)
            if size > 200000:
                data += b"\n[...]\n"
                out.seek(size - 100000)
            text = (data + out.read(100000)).decode("utf-8", "replace").strip()
        call.shown.update(output=cut(text, SHOWN_MAX) + note, exit=proc.returncode)
        return "Exit code %s%s\n%s" % (proc.returncode, note, text or "(no output)")
    call.go = start if args.get("background") in (True, "true") else go
    return call


def skills_folder():
    """where the skills made here go: the first of COLI_SKILLS_DIRS, else ~/.agents/skills"""
    first = (os.environ.get("COLI_SKILLS_DIRS") or "").split(os.pathsep)[0].strip()
    return first or os.path.join(os.path.expanduser("~"), ".agents", "skills")


def save_skill(args, folder=""):
    name, about, body = (string(args, k).strip() for k in ("name", "description", "instructions"))
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name) or len(name) > 64:
        raise ValueError("name: lower case words joined by hyphens")
    about = " ".join(about.split())
    if not about or not body:
        raise ValueError("a description and instructions are needed")
    whole = "---\nname: %s\ndescription: %s\n---\n\n%s\n" % (name, about[:1024], body)
    if len(whole) > skills().MAX_SKILL_BYTES:
        raise ValueError("too long: keep it under 150 lines")
    import skillbook    # it uses this module
    one = skills().discover().get(name)
    path = one["path"] if one and skillbook.about(one)[1] else os.path.join(skills_folder(), name, "SKILL.md")   # a new copy would not win over it
    if clients_root():      # a skill made for a client stays with that client
        if one or not client_folder(folder):
            raise ValueError("a skill everyone has is named %s: choose another name" % name if one else "with clients, a skill is saved from a client's project")
        path = os.path.join(client_folder(folder), ".claude", "skills", name, "SKILL.md")
    root = os.path.dirname(os.path.dirname(path))
    os.makedirs(root, exist_ok=True)
    call = change({"path": os.path.relpath(path, root)}, root, lambda old: whole)
    return Call("guard", call.go, **call.shown)


def use_skill(args, folder=""):
    s = skills().discover(skill_dirs(folder)).get(string(args, "name"))
    if s is None:
        raise ValueError("no such skill")
    file, start = str(args.get("file") or "SKILL.md"), number(args, "offset", 0, 0, 1 << 40)
    path = inside(os.path.dirname(s["path"]), file)

    def go(R):
        text = text_of(path)
        rest = text[start:start + 12000]
        end = start + len(rest)
        return rest + ("\n[characters %d to %d of %d: go on with offset %d]" % (start, end, len(text), end) if end < len(text) else "")
    return Call("read", go, label=s["name"] + ("" if file == "SKILL.md" else " · " + file))
