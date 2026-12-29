"""Speech to text, translation and reading pictures: models colibri's engines do not run, each installed only when the
user asks, in Settings. The first two (CTranslate2) have their library in <colibri's home>/speech/lib and the models in
the Hugging Face cache (a copy already there is used as it is); the reader (OCR) is all in <colibri's home>/speech/ocr.

A recording, a picture or a scan attached to a message, or read by a project's thread, comes back as text (docs.py); a project's threads
get the tool translate_text. Everything runs on this computer, on the CPU, one job at a time."""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading

import tools

HERE = os.path.dirname(os.path.abspath(__file__))
MODELS = {
    "listen": {"name": "Whisper large-v3", "repo": "Systran/faster-whisper-large-v3", "gb": 3.1, "licence": "MIT",
               "revision": "edaa852ec7e145841d8ffdb056a99866b5f0a478"},
    "read": {"name": "PP-OCRv6", "gb": .4, "licence": "Apache-2.0"},
    "translate": {"name": "NLLB-200 1.3B", "repo": "JustFrederik/nllb-200-distilled-1.3B-ct2-int8", "gb": 1.4,
                  "licence": "CC BY-NC 4.0", "revision": "30c36268408177b0fce2bfcfa205d877accd327d"},
}
TEXT_MAX = 20000
READ_PAGES = 100          # of one scan
LANGUAGES = {
    "ar": "arb_Arab", "bg": "bul_Cyrl", "bn": "ben_Beng", "cs": "ces_Latn", "da": "dan_Latn", "de": "deu_Latn",
    "el": "ell_Grek", "en": "eng_Latn", "es": "spa_Latn", "et": "est_Latn", "fa": "pes_Arab", "fi": "fin_Latn",
    "fr": "fra_Latn", "he": "heb_Hebr", "hi": "hin_Deva", "hr": "hrv_Latn", "hu": "hun_Latn", "id": "ind_Latn",
    "it": "ita_Latn", "ja": "jpn_Jpan", "ko": "kor_Hang", "lt": "lit_Latn", "lv": "lvs_Latn", "nl": "nld_Latn",
    "no": "nob_Latn", "pl": "pol_Latn", "pt": "por_Latn", "ro": "ron_Latn", "ru": "rus_Cyrl", "sk": "slk_Latn",
    "sl": "slv_Latn", "sr": "srp_Cyrl", "sv": "swe_Latn", "th": "tha_Thai", "tr": "tur_Latn", "uk": "ukr_Cyrl",
    "ur": "urd_Arab", "vi": "vie_Latn", "zh": "zho_Hans",
}
_one = threading.Lock()
_install = {"kind": None, "error": {}}


def home(*parts):
    import brand
    return os.path.join(brand.home(), "speech", *parts)


def lib(kind):
    return home("ocr" if kind == "read" else "lib")


def wanted(kind="listen"):
    with open(os.path.join(HERE, "ocr-requirements.txt" if kind == "read" else "speech-requirements.txt"), encoding="utf-8") as f:
        return f.read()


def model(kind):
    """the installed model's folder; None too when an update asks for other versions of the library"""
    try:
        with open(os.path.join(lib(kind), "installed.txt"), encoding="utf-8") as f:
            if f.read() != wanted(kind):
                return None
        if kind == "read":
            return lib(kind)
        with open(home(kind + ".json"), encoding="utf-8") as f:
            path = json.load(f)["path"]
        return path if os.path.isfile(os.path.join(path, "model.bin")) else None
    except (OSError, ValueError, KeyError):
        return None


def status():
    return {k: {"name": m["name"], "gb": m["gb"], "licence": m["licence"], "ready": bool(model(k)),
                "installing": _install["kind"] == k, "error": _install["error"].get(k)} for k, m in MODELS.items()}


def quiet():
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def work(job, timeout=4 * 3600):
    env = {k: v for k, v in os.environ.items() if k not in ("COLI_API_KEY", "COLI_UI_PASSWORD")}
    try:
        r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "speech_worker.py"), lib(job["do"])],
                           input=json.dumps(job).encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=timeout, env=env, **quiet())
    except subprocess.TimeoutExpired:
        raise ValueError("the model took too long")
    try:
        out = json.loads(r.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise ValueError("the model stopped: " + r.stderr.decode("utf-8", "replace").strip()[-400:])
    if out.get("error"):
        raise ValueError(out["error"])
    return out


def install(kind):
    if kind not in MODELS:
        raise ValueError("no such model")
    if not _one.acquire(blocking=False):
        raise ValueError("busy: try again when the job at work is done")
    _install.update(kind=kind)
    _install["error"].pop(kind, None)

    def go():
        try:
            mark, have = os.path.join(lib(kind), "installed.txt"), None
            if os.path.isfile(mark):
                with open(mark, encoding="utf-8") as f:
                    have = f.read()
            if have != wanted(kind):
                r = subprocess.run([sys.executable, "-I", "-m", "pip", "install", "--no-input", "--no-deps", "--upgrade",
                                    "--only-binary=:all:", "--target", lib(kind), "-r",
                                    os.path.join(HERE, "ocr-requirements.txt" if kind == "read" else "speech-requirements.txt")],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   timeout=3600, **quiet())
                if r.returncode:
                    raise ValueError(r.stdout.decode("utf-8", "replace").strip()[-400:])
                with open(mark, "w", encoding="utf-8") as f:
                    f.write(wanted(kind))
            if kind == "read":
                return
            path = work({"do": "fetch", "repo": MODELS[kind]["repo"], "revision": MODELS[kind]["revision"]})["path"]
            with open(home(kind + ".json"), "w", encoding="utf-8") as f:
                json.dump({"path": path}, f)
        except Exception as e:   # noqa: BLE001 - said on the page
            _install["error"][kind] = str(e)[:400] or type(e).__name__
        finally:
            _install.update(kind=None)
            _one.release()
    threading.Thread(target=go, daemon=True).start()
    return status()


def on_file(name, data, job):
    """a job on a copy of the file, removed after it"""
    fd, tmp = tempfile.mkstemp(suffix=os.path.splitext(name)[1])
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        with _one:
            return work(dict(job, file=tmp))
    finally:
        os.remove(tmp)


def read(name, data, pages=None):
    """{page number: its text} of a picture or of a PDF's pages, by OCR; `pages`: only these"""
    if not model("read"):
        raise ValueError("reading pictures is not installed: Settings, Voice, pictures and translation")
    return {int(k): v for k, v in on_file(name, data, {"do": "read", "pages": pages, "most": READ_PAGES})["pages"].items()}


def transcribe(name, data):
    """a recording's text, a line for each sentence with its time"""
    path = model("listen")
    if not path:
        raise ValueError("speech to text is not installed: Settings, Voice, pictures and translation")
    r = on_file(name, data, {"do": "listen", "model": path})
    return {"kind": "audio", "pages": 0, "text": r["text"], "images": [],
            "note": "%d:%02d, %s" % (r["seconds"] // 60, r["seconds"] % 60, r["language"])}


def schemas():
    if not model("translate"):
        return []
    return [tools.schema("translate_text", "Translate a text with a dedicated translation model on this computer. Languages: "
                         "two-letter codes (%s) or an NLLB code such as swh_Latn." % ", ".join(LANGUAGES),
                         text="the text", source="the text's language, for example ru", target="the language wanted, for example en")]


def prepare(args):
    text = tools.string(args, "text")
    if len(text) > TEXT_MAX:
        raise ValueError("text: at most %d characters at a time" % TEXT_MAX)
    codes = []
    for k in ("source", "target"):
        code = tools.string(args, k).strip()
        code = LANGUAGES.get(code.lower().split("-")[0], code)
        if not re.fullmatch(r"[a-z]{3}_[A-Z][a-z]{3}", code):
            raise ValueError(k + ": a two-letter language code, for example en")
        codes.append(code)

    def go():
        lines = [s for line in text.splitlines() for s in (re.split(r"(?<=[.!?。！？])\s+", line) if line.strip() else [""])]
        with _one:
            return work({"do": "translate", "model": model("translate"), "from": codes[0], "to": codes[1], "lines": lines})["text"]
    return "%s → %s" % tuple(codes), go
