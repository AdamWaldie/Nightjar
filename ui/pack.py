"""A pack: one zip with an organisation's branding and Agent Skills, imported from the page, named in
COLI_PACK, or put beside the installer as pack.zip (it copies it to <colibri's home>/pack.zip).

    pack.json            {"name", "tagline", "accent", "accent_dark", "logo": "logo.png"}, all optional
    logo.png             png, jpg or webp
    .../<skill>/SKILL.md every folder that holds a SKILL.md is a skill, wherever it is in the zip

A plain zip of skills is a pack too. It goes to <colibri's home>/pack: updates do not touch it, and it is never
part of this repository. What is set on the page (brand.json) wins over the pack's. Nothing in a pack is run
here; a skill is text the model follows, so import only packs you trust. Standard library only."""
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
import zipfile

import tools

ZIP_MAX = 64 << 20
UNPACKED_MAX = 256 << 20
FILES_MAX = 5000
LOGO_MAX = 2 << 20
LOGOS = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
WORDS = {"name": 40, "tagline": 120}


def home():
    tools.skills()      # puts colibri's own modules on the path
    from setup_flow import setup_home
    return setup_home()


def folder():
    return os.path.join(home(), "pack")


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def clean(d):
    """only the fields a brand has, each of its own form: they end up in the page"""
    out = {k: re.sub(r"\s+", " ", d[k]).strip()[:n] for k, n in WORDS.items() if isinstance(d.get(k), str)}
    out.update({k: d[k].lower() for k in ("accent", "accent_dark")
                if isinstance(d.get(k), str) and re.fullmatch(r"#[0-9a-fA-F]{6}", d[k])})
    return {k: v for k, v in out.items() if v}


def logo():
    return next((os.path.join(folder(), "logo" + e) for e in LOGOS if os.path.isfile(os.path.join(folder(), "logo" + e))), None)


def brand():
    out = {"name": "colibri", "tagline": ""}
    out.update(clean(read(os.path.join(folder(), "pack.json"))))
    out.update(clean(read(os.path.join(home(), "brand.json"))))
    path = logo()
    out["logo"] = "/brand/logo?%d" % os.stat(path).st_mtime_ns if path else None
    return out


def set_brand(d):
    """the name and tagline typed on the page; an empty one goes back to the pack's"""
    path = os.path.join(home(), "brand.json")
    new = dict(clean(read(path)), **{k: d[k] for k in d if k in WORDS and isinstance(d[k], str)})
    write(path, json.dumps(clean(new), ensure_ascii=False).encode())
    return brand()


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def install(data):
    """a zip's branding and skills, over what an earlier pack left. {"skills": [...], "skipped": [...]}"""
    if len(data) > ZIP_MAX:
        raise ValueError("a pack is at most %d MB" % (ZIP_MAX >> 20))
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        files = {}
        for i in z.infolist():
            parts = i.filename.replace("\\", "/").split("/")
            if i.is_dir() or "__MACOSX" in parts or (i.external_attr >> 16) & 0o170000 == 0o120000:     # a link
                continue
            if any(p in ("", ".", "..") or ":" in p for p in parts):
                raise ValueError("a path in the zip is not allowed: " + i.filename)
            files["/".join(parts)] = i
        if len(files) > FILES_MAX or sum(i.file_size for i in files.values()) > UNPACKED_MAX:
            raise ValueError("the pack unpacks to too much")
        skills, skill_mod, done, skipped = {}, tools.skills(), [], []
        for name in sorted(files, key=lambda n: n.count("/")):
            root = name[:-len("SKILL.md")]
            if name.rsplit("/", 1)[-1] == "SKILL.md" and not any(root.startswith(r) for r in skills):
                skills[root] = root.rstrip("/").rsplit("/", 1)[-1] or skill_mod.parse(
                    z.read(files[name]).decode("utf-8", "replace"))[0].get("name", "")
        manifest = min((n for n in files if n.rsplit("/", 1)[-1] == "pack.json"), key=len, default=None)
        if not skills and manifest is None:
            raise ValueError("no pack.json and no SKILL.md in this zip")
        os.makedirs(folder(), exist_ok=True)
        if manifest:
            install_brand(z, files, manifest)
        for root, name in skills.items():
            if not skill_mod.NAME_RE.match(name) or files[root + "SKILL.md"].file_size > skill_mod.MAX_SKILL_BYTES:
                skipped.append(name or "(no name)")
                continue
            tmp = tempfile.mkdtemp(dir=folder())
            for n, i in files.items():
                if n.startswith(root):
                    to = os.path.join(tmp, *n[len(root):].split("/"))
                    os.makedirs(os.path.dirname(to), exist_ok=True)
                    with z.open(i) as src, open(to, "wb") as out:
                        shutil.copyfileobj(src, out)
            to = os.path.join(folder(), "skills", name)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            if os.path.isdir(to):
                shutil.rmtree(to)
            os.replace(tmp, to)
            done.append(name)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError) as e:    # RuntimeError: a password
        raise ValueError("not a zip that can be read: %s" % e)
    return {"skills": done, "skipped": skipped, "brand": brand()}


def install_brand(z, files, manifest):
    if files[manifest].file_size > 65536:
        raise ValueError("pack.json is too large")
    d = json.loads(z.read(files[manifest]).decode("utf-8-sig"))
    if not isinstance(d, dict):
        raise ValueError("pack.json: a JSON object")
    name = manifest[:-len("pack.json")] + str(d.get("logo") or "")
    end = os.path.splitext(name)[1].lower()
    if d.get("logo"):
        if name not in files or end not in LOGOS or files[name].file_size > LOGO_MAX:
            raise ValueError("logo: a png, jpg or webp in the zip, at most %d MB" % (LOGO_MAX >> 20))
        old = logo()
        if old:
            os.remove(old)
        write(os.path.join(folder(), "logo" + end), z.read(files[name]))
    write(os.path.join(folder(), "pack.json"), json.dumps(clean(d), ensure_ascii=False).encode())


def remove():
    if os.path.isdir(folder()):
        shutil.rmtree(folder())
    if os.path.isfile(dropped()):   # or the next start would put it back
        os.remove(dropped())
    return brand()


def dropped():
    """the pack.zip the installer found beside it and copied to colibri's home"""
    return os.path.join(home(), "pack.zip")


def from_env(path):
    """COLI_PACK or the installer's pack.zip, for a server set up without a page: installed when it is new or changed"""
    with open(path, "rb") as f:
        data = f.read(ZIP_MAX + 1)
    mark, digest = os.path.join(folder(), "source.json"), hashlib.sha256(data).hexdigest()
    if read(mark).get("sha256") != digest:
        r = install(data)
        write(mark, json.dumps({"sha256": digest}).encode())
        return r
    return None
