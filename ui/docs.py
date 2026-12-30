"""Documents for the chat (local): the text of a PDF, Word, OpenDocument, PowerPoint, HTML or
plain-text file, so the model reads it in the message. A picture and a PDF page with no text (a scan)
are read by OCR (speech.py) where the user installed it; the page also comes back as a picture, for a
model with a vision tower; at most SCAN_PAGES of them."""
import base64
import html.parser
import io
import os
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
import xml.parsers.expat

MAX_BYTES = 80 << 20
SOUNDS = (".mp3", ".wav", ".m4a", ".ogg", ".opus", ".flac", ".aac", ".wma", ".webm", ".mp4", ".mkv", ".mov")
PICTURES = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif")
PART_MAX = 64 << 20       # an Office part's text once unpacked, and all of a file's parts together
ARCHIVE_MAX = 256 << 20
SCAN_PAGES = 6
SCAN_SIDE = 1280          # the longer side of a scanned page's picture, as the page shrinks a photo
TEXT_MIN = 20             # a PDF page with fewer characters than this is read as a scan

TEXT_EXT = {".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".jsonl", ".xml", ".log", ".yaml", ".yml",
            ".toml", ".ini", ".cfg", ".py", ".js", ".ts", ".tsx", ".jsx", ".c", ".h", ".cc", ".cpp", ".hpp",
            ".java", ".go", ".rs", ".sh", ".bat", ".ps1", ".sql", ".tex", ".rst", ".srt", ".vtt", ".css"}


def _pdf(data):
    """its text page by page; a page without any (a scan) is read by OCR when that is installed (speech.py), and is
    attached as a picture too where PyMuPDF is there to draw it"""
    import speech
    try:
        import pymupdf as fitz
    except ImportError:
        try:
            import fitz
        except ImportError:
            fitz = None
    images = {}
    if fitz is None:
        texts = [t.strip() for t in _reader().pdf_text(data)]
    else:
        doc = fitz.open(stream=data, filetype="pdf")
        texts = [page.get_text("text").strip() for page in doc]
        for i in [i for i, t in enumerate(texts) if len(t) < TEXT_MIN][:SCAN_PAGES]:
            r = doc[i].rect
            zoom = SCAN_SIDE / max(r.width, r.height, 1)
            jpg = doc[i].get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False).tobytes("jpeg", jpg_quality=85)
            images[i + 1] = "data:image/jpeg;base64," + base64.b64encode(jpg).decode()
        doc.close()
    scans = [i + 1 for i, t in enumerate(texts) if len(t) < TEXT_MIN]
    seen, failed = {}, ""
    if scans and speech.model("read"):
        try:
            seen = speech.read("scan.pdf", data, scans)
        except ValueError as e:         # the pages with text are still worth having
            failed = ": " + str(e)
    parts = []
    for i, t in enumerate(texts, 1):
        if i not in scans:
            parts.append("[Pagina %d]\n%s" % (i, t))
        elif seen.get(i):
            parts.append("[Pagina %d, letta da una scansione]\n%s" % (i, seen[i]))
        elif i in images:
            parts.append("[Pagina %d: una scansione, allegata come immagine n. %d]" % (i, list(images).index(i) + 1))
        elif t:
            parts.append("[Pagina %d]\n%s" % (i, t))
    left = [i for i in scans if not seen.get(i)]
    note = ""
    if scans:
        note = "%d pagine senza testo (scansioni): %d lette, %d allegate come immagini%s" % (
            len(scans), len(scans) - len(left), len(images), failed)
    if left and not parts:
        raise ValueError("e una scansione: per leggerla installa la lettura delle immagini, in Impostazioni" + failed)
    return {"kind": "pdf", "pages": len(texts), "text": "\n\n".join(parts), "images": list(images.values()), "note": note}


def _picture(name, data):
    import speech
    pages = {k: v for k, v in speech.read(name, data).items() if v.strip()}
    text = next(iter(pages.values())) if len(pages) == 1 else "\n\n".join("[Pagina %d]\n%s" % p for p in pages.items())
    return {"kind": "image", "pages": 0, "text": text or "(no text in this picture)", "images": [], "note": ""}


def _local(tag):
    return tag.rsplit("}", 1)[-1]


class _Parts:
    """an Office file's zip, its parts read whole up to PART_MAX each and ARCHIVE_MAX in all: the
    sizes the archive declares are what zipfile unpacks at most"""
    def __init__(self, data):
        self.z = zipfile.ZipFile(io.BytesIO(data))
        self.left = ARCHIVE_MAX

    def namelist(self):
        return self.z.namelist()

    def read(self, name):
        info = self.z.getinfo(name)
        if info.file_size > PART_MAX or info.file_size > self.left:
            raise ValueError("documento troppo grande una volta decompresso (%s: %d MB)" % (name, info.file_size >> 20))
        self.left -= info.file_size
        return self.z.read(info)


def _xml(data):
    """an Office XML part as ElementTree's: a document type (which Office XML never has) is
    refused first, so no entity of one is ever expanded"""
    def refuse(*_):
        raise ValueError("documento non valido (una DTD nel suo XML)")
    check = xml.parsers.expat.ParserCreate()
    check.StartDoctypeDeclHandler = refuse
    check.EntityDeclHandler = refuse
    check.Parse(data, True)
    return ET.fromstring(data)


def _xml_text(data, para_tags, text_tags, tab_tags=(), br_tags=(), cell_tags=(), row_tags=()):
    """the paragraphs of an Office XML part in document order, a table row on one line"""
    root = _xml(data)
    out = []

    def collect(node, sep):
        buf = []
        for el in node.iter():
            name = _local(el.tag)
            if name in text_tags:
                buf.append(el.text or "")
            elif name in tab_tags:
                buf.append("\t")
            elif name in br_tags:
                buf.append("\n")
            elif name in para_tags and el is not node and buf:
                buf.append(sep)
        return "".join(buf)

    def walk(node):
        for child in node:
            name = _local(child.tag)
            if name in row_tags:
                cells = [collect(c, " ").strip() for c in child if _local(c.tag) in cell_tags]
                out.append(" | ".join(cells))
            elif name in para_tags:
                out.append(collect(child, "\n"))
            else:
                walk(child)

    walk(root)
    return "\n".join(line.rstrip() for line in out if line.strip())


def _docx(data):
    z = _Parts(data)
    text = _xml_text(z.read("word/document.xml"), {"p"}, {"t"}, {"tab"}, {"br", "cr"}, {"tc"}, {"tr"})
    return {"kind": "docx", "pages": 0, "text": text, "images": [], "note": ""}


def _odt(data):
    z = _Parts(data)
    root = _xml(z.read("content.xml"))
    lines = []
    for node in root.iter():
        name = _local(node.tag)
        if name in ("p", "h"):
            lines.append("".join(node.itertext()).rstrip())
    return {"kind": "odt", "pages": 0, "text": "\n".join(l for l in lines if l.strip()), "images": [], "note": ""}


def _pptx(data):
    z = _Parts(data)
    names = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                   key=lambda n: int(re.search(r"(\d+)", n.rsplit("/", 1)[-1]).group(1)))
    parts = []
    for i, n in enumerate(names):
        t = _xml_text(z.read(n), {"p"}, {"t"}, (), {"br"})
        parts.append("[Diapositiva %d]\n%s" % (i + 1, t))
    return {"kind": "pptx", "pages": len(names), "text": "\n\n".join(parts), "images": [], "note": ""}


class _HTMLText(html.parser.HTMLParser):
    SKIP = {"script", "style", "noscript", "template", "svg"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "pre", "table"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def _decode(data):
    if b"\x00" in data[:65536]:
        raise ValueError("non e un file di testo (PDF, Word, OpenDocument, PowerPoint o testo)")
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _reader():
    """the gateway's reader: documents.py, one folder up installed, in c/ in a checkout"""
    up = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    folder = up if os.path.isfile(os.path.join(up, "documents.py")) else os.path.join(up, "c")
    if folder not in sys.path:
        sys.path.append(folder)
    import documents
    return documents


def _gateway(name, data):
    text, _ = _reader().extract(name, "", data)
    return {"kind": os.path.splitext(name.lower())[1][1:], "pages": 0, "text": text, "images": [], "note": ""}


def extract(name, data):
    if len(data) > MAX_BYTES:
        raise ValueError("file troppo grande (%d MB, al massimo %d)" % (len(data) >> 20, MAX_BYTES >> 20))
    ext = os.path.splitext(name.lower())[1]
    if data[:5] == b"%PDF-" or ext == ".pdf":
        out = _pdf(data)
    elif ext == ".docx":
        out = _docx(data)
    elif ext == ".odt":
        out = _odt(data)
    elif ext == ".pptx":
        out = _pptx(data)
    elif ext in (".xlsx", ".ods", ".odp", ".epub", ".rtf"):
        out = _gateway(name, data)
    elif ext in (".html", ".htm", ".xhtml"):
        p = _HTMLText()
        p.feed(_decode(data))
        text = re.sub(r"\n\s*\n+", "\n\n", "".join(p.out)).strip()
        out = {"kind": "html", "pages": 0, "text": text, "images": [], "note": ""}
    elif ext in PICTURES:
        out = _picture(name, data)
    elif ext in SOUNDS:
        import speech
        out = speech.transcribe(name, data)
    elif ext in (".doc", ".xls", ".ppt"):
        raise ValueError("il vecchio formato %s non si legge: salvalo come %sx o PDF" % (ext, ext))
    else:
        out = {"kind": "text", "pages": 0, "text": _decode(data).strip(), "images": [], "note": ""}
    out["text"] = out["text"].replace("\x00", "")
    out["name"] = name
    out["chars"] = len(out["text"])
    if not out["text"].strip() and not out["images"]:
        raise ValueError("nel file non c'e testo da leggere")
    return out


if __name__ == "__main__":
    # `python docs.py FILE`: the reader for colibri-tui (c/tui.c), one JSON object on stdout,
    # ASCII only (a Windows console's code page cannot garble it): extract()'s, or {"error": ...}
    import json
    if len(sys.argv) != 2:
        sys.exit("usage: docs.py FILE")
    try:
        with open(sys.argv[1], "rb") as f:
            print(json.dumps(extract(os.path.basename(sys.argv[1]), f.read())))
    except Exception as error:   # the reader's own refusals and an unreadable file alike
        print(json.dumps({"error": str(error)}))
        sys.exit(1)
