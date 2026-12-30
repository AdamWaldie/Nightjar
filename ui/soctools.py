"""Security tools for a project's threads (tools.py): indicators out of a text, decoding, file and email triage,
CVE facts. They only look: nothing is executed, no link is opened, and only a CVE's number leaves this machine
(cve_lookup: NIST NVD, FIRST EPSS, CISA KEV). Standard library only."""
import base64
import binascii
import email
import email.policy
import gzip
import hashlib
import ipaddress
import json
import math
import os
import re
import time
import urllib.parse
import urllib.request
import zipfile
import zlib

TEXT_MAX = 2 << 20
STRINGS_MAX = 16 << 20
UNPACK_MAX = 1 << 20
SHOWN = 100          # indicators of one kind
KEV = {"at": 0, "rows": {}}

SOURCE = {"text": "optional: the text itself", "path": "optional: or a file of the project"}


def schemas(folder):
    from tools import schema
    src = SOURCE if folder else {"text": "the text itself"}
    out = [schema("extract_iocs", "Extract the indicators (IPs, domains, URLs, emails, hashes, CVEs, ATT&CK techniques) from a "
                  "text, defanged or not. They come back defanged, with counts.", **src),
           schema("decode_text", "Decode obfuscated text layer by layer: base64, PowerShell -EncodedCommand, hex, URL encoding, "
                  "gzip. Nothing is executed.", text="the encoded text, or the command line that holds it"),
           schema("parse_email", "Triage an email's source: sender against return path, SPF/DKIM/DMARC results, hops, links, "
                  "attachments with hashes.", **src),
           schema("cve_lookup", "Facts about a CVE: description, CVSS, EPSS, and whether CISA lists it as exploited.",
                  cve="for example CVE-2021-44228")]
    if folder:
        out.append(schema("file_facts", "Hashes, type, entropy, archive content and telling strings of a file, without running "
                          "it.", path="the file"))
    return out


NAMES = {"extract_iocs", "decode_text", "parse_email", "cve_lookup", "file_facts"}


def prepare(name, args, inside):
    """(what the step shows, the function that does it)"""
    if args.get("path") and inside is None:
        raise ValueError("this project has no folder: pass the text")
    path = inside(args["path"]) if args.get("path") else None
    if path and not os.path.isfile(path):
        raise ValueError("no such file")
    label = os.path.basename(path) if path else ""

    def data():
        if path:
            with open(path, "rb") as f:
                return f.read(TEXT_MAX * 4)
        if not isinstance(args.get("text"), str) or not args["text"].strip():
            raise ValueError("text is missing")
        return args["text"].encode("utf-8", "replace")
    if name == "extract_iocs":
        return label, lambda: report(iocs(data()[:TEXT_MAX].decode("utf-8", "replace")))
    if name == "decode_text":
        return "", lambda: decode(str(args.get("text") or "")[:TEXT_MAX])
    if name == "parse_email":
        return label, lambda: triage(data())
    if name == "cve_lookup":
        cve = str(args.get("cve") or "").strip().upper()
        if not re.fullmatch(r"CVE-\d{4}-\d{4,7}", cve):
            raise ValueError("cve: like CVE-2021-44228")
        return cve, lambda: cve_facts(cve)
    if not path:
        raise ValueError("path is missing")
    return label, lambda: file_facts(path)


# ---------------------------------------------------------------- indicators
FILE_ENDS = {"exe", "dll", "sys", "ps1", "bat", "cmd", "vbs", "js", "jse", "hta", "lnk", "txt", "log", "json", "xml", "html",
             "htm", "php", "asp", "aspx", "jsp", "py", "doc", "docx", "docm", "xls", "xlsx", "xlsm", "ppt", "pptx", "pdf",
             "zip", "rar", "gz", "iso", "img", "msi", "jar", "png", "jpg", "jpeg", "gif", "ico", "css", "csv", "tmp", "dat",
             "bin", "conf", "cfg", "ini", "yml", "yaml", "md", "evtx", "pcap", "eml", "msg", "local", "lan", "internal"}


def refang(text):
    text = re.sub(r"\bh(?:xx|\*\*)p(s?)(?=\[?:)", r"http\1", text, flags=re.I)
    text = re.sub(r"\[(?:\.|dot)\]|\((?:\.|dot)\)|\{\.\}", ".", text, flags=re.I)
    return re.sub(r"\[(?:@|at)\]", "@", text, flags=re.I).replace("[:]", ":").replace("[://]", "://").replace("[/]", "/")


def defang(value):
    return re.sub(r"^http", "hxxp", value, flags=re.I).replace(".", "[.]").replace("@", "[@]")


INTERNAL = [ipaddress.ip_network(n) for n in ("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
                                              "172.16.0.0/12", "192.168.0.0/16", "224.0.0.0/4", "240.0.0.0/4", "::1/128",
                                              "::/128", "fc00::/7", "fe80::/10", "ff00::/8")]


def ip_kind(a):
    a = ipaddress.ip_address(a)
    return "internal ips" if any(a in n for n in INTERNAL) else "ips"


def iocs(text):
    """{kind: {indicator: how often}}"""
    text, out = refang(text), {}

    def add(kind, value):
        rows = out.setdefault(kind, {})
        rows[value] = rows.get(value, 0) + 1
    for u in re.findall(r"\bhttps?://[^\s<>\"'`\\]{1,2000}", text, re.I):
        add("urls", u.rstrip(".,;:!?)]}"))
    for a in re.findall(r"(?<![\w.+-])[\w.+-]{1,64}@(?:[a-z0-9-]{1,63}\.){1,8}[a-z]{2,24}\b", text, re.I):
        add("emails", a.lower())
    for a in re.findall(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w]|\.\d)", text):
        try:
            add(ip_kind(a), a)
        except ValueError:
            pass
    for a in re.findall(r"(?<![\w:.])[0-9a-f:]{3,39}(?![\w:])", text, re.I):
        if a.count(":") >= 2:
            try:
                add(ip_kind(a), a.lower())
            except ValueError:
                pass
    for d in re.findall(r"(?<![\w.@-])(?:[a-z0-9_-]{1,63}\.){1,8}[a-z][a-z0-9-]{1,23}(?![\w-])", text, re.I):
        if d.rsplit(".", 1)[1].lower() not in FILE_ENDS:
            add("domains", d.lower())
    for h in re.findall(r"(?<![0-9a-z])(?:[0-9a-f]{64}|[0-9a-f]{40}|[0-9a-f]{32})(?![0-9a-z])", text, re.I):
        add({64: "sha256", 40: "sha1", 32: "md5"}[len(h)], h.lower())
    for c in re.findall(r"\bCVE-\d{4}-\d{4,7}\b", text, re.I):
        add("cves", c.upper())
    for t in re.findall(r"\bT1\d{3}(?:\.\d{3})?\b", text):
        add("att&ck techniques", t)
    return out


def report(found):
    parts = []
    for kind, rows in found.items():
        top = sorted(rows.items(), key=lambda x: -x[1])
        safe = kind in ("urls", "emails", "ips", "domains")
        parts.append("%s (%d):\n%s%s" % (kind, len(rows), "\n".join(
            "%s%s" % (defang(v) if safe else v, "  x%d" % n if n > 1 else "") for v, n in top[:SHOWN]),
            "\n[%d more]" % (len(top) - SHOWN) if len(top) > SHOWN else ""))
    return "\n\n".join(parts) or "No indicators found."


# ---------------------------------------------------------------- decoding
def unpack(data):
    """gzip or zlib data, at most UNPACK_MAX of it"""
    for bits in (31, 15, -15):
        try:
            out = zlib.decompressobj(bits).decompress(data, UNPACK_MAX)
            if out:
                return out
        except zlib.error:
            pass
    return None


def readable(data):
    """bytes as text when they are text"""
    if len(data) > 3 and data[1::2].count(0) > len(data) // 4:
        try:
            return data.decode("utf-16-le")
        except UnicodeDecodeError:
            return None
    try:
        s = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return s if s and sum(c.isprintable() or c in "\r\n\t" for c in s) > .9 * len(s) else None


def layer(text):
    """(how, the text one layer down) or None"""
    s = text.strip()
    if len(re.findall(r"%[0-9a-f]{2}", s, re.I)) > 2:
        return "URL encoding", urllib.parse.unquote(s)
    enc = re.search(r"-e(?:nc|ncodedcommand|c)?\s+[\"']?([A-Za-z0-9+/=]{16,})", s, re.I)
    whole = re.sub(r"\s+", "", s)
    tries = []
    if enc:
        tries.append(("PowerShell encoded command", enc.group(1)))
    if re.fullmatch(r"(?:0x|\\x)?(?:[0-9a-f]{2}(?:\\x|0x|,|:)?){8,}", whole, re.I):
        tries.append(("hex", whole))
    elif re.fullmatch(r"[A-Za-z0-9+/_-]{12,}={0,2}", whole):
        tries.append(("base64", whole))
    tries += [("base64 inside the text", b) for b in sorted(re.findall(r"[A-Za-z0-9+/]{24,}={0,2}", s), key=len)[:-4:-1]]
    for how, raw in tries:
        try:
            if how == "hex":
                data = bytes.fromhex(re.sub(r"\\x|0x|,|:", "", raw))
            else:
                raw = raw.rstrip("=").replace("-", "+").replace("_", "/")
                data = base64.b64decode(raw + "=" * (-len(raw) % 4))
        except (ValueError, binascii.Error):
            continue
        t = readable(data)
        if t is None:
            data = unpack(data) if data[:2] == b"\x1f\x8b" or how.startswith("base64") else None
            t, how = data and readable(data), how + " + compressed"
        if t:
            return how, t
    return None


def decode(text):
    if not text.strip():
        raise ValueError("text is missing")
    out = []
    for n in range(1, 9):
        down = layer(text)
        if not down or down[1] == text:
            break
        text = down[1]
        out.append("Layer %d (%s):\n%s" % (n, down[0], text[:20000]))
    if not out:
        return "No encoding recognised (base64, PowerShell, hex, URL encoding, gzip)."
    found = iocs(text)
    return "\n\n".join(out) + ("\n\nIndicators in the last layer:\n" + report(found) if found else "")


# ---------------------------------------------------------------- files and email
MAGIC = ((b"MZ", "Windows executable (PE)"), (b"\x7fELF", "Linux executable (ELF)"), (b"%PDF", "PDF"),
         (b"PK\x03\x04", "ZIP archive or Office document"), (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "OLE document (old Office, MSI, MSG)"),
         (b"\x1f\x8b", "gzip"), (b"7z\xbc\xaf\x27\x1c", "7-Zip archive"), (b"Rar!", "RAR archive"),
         (b"L\0\0\0\x01\x14\x02\0", "Windows shortcut (LNK)"), (b"ElfFile", "Windows event log (EVTX)"),
         (b"\xca\xfe\xba\xbe", "Java class or macOS universal binary"), (b"\xcf\xfa\xed\xfe", "macOS executable (Mach-O)"),
         (b"{\\rt", "RTF"), (b"#!", "script"), (b"SQLite format 3", "SQLite database"))
TELLING = re.compile(r"https?://|\\\\|HKEY_|\\Run|powershell|cmd\.exe|rundll32|regsvr32|mshta|certutil|schtasks|VirtualAlloc|"
                     r"WriteProcessMemory|CreateRemoteThread|URLDownload|WinExec|ShellExecute|FromBase64|AutoOpen|"
                     r"Document_Open|passw|\.onion|/bin/sh|/etc/passwd|curl |wget |cmd /c|User-Agent|\.pdb", re.I)


def entropy(data):
    n = len(data) or 1
    return -sum(k / n * math.log2(k / n) for k in (data.count(bytes([b])) for b in range(256)) if k)


def file_facts(path):
    sums, head, size = [hashlib.md5(), hashlib.sha1(), hashlib.sha256()], b"", 0
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            size += len(block)
            for h in sums:
                h.update(block)
            if len(head) < STRINGS_MAX:
                head += block
    kind = next((name for magic, name in MAGIC if head.startswith(magic)), "text" if readable(head[:4096]) else "unknown")
    out = ["file: %s" % os.path.basename(path), "size: %d bytes" % size, "type: " + kind]
    out += ["%s: %s" % (h.name, h.hexdigest()) for h in sums]
    e = entropy(head)
    out.append("entropy: %.2f of 8%s" % (e, " (packed, compressed or encrypted)" if e > 7.2 else ""))
    if zipfile.is_zipfile(path):
        try:
            with zipfile.ZipFile(path) as z:
                rows = z.infolist()
            out.append("archive, %d entries%s:\n%s" % (len(rows), ", password protected" if any(r.flag_bits & 1 for r in rows) else "",
                                                       "\n".join("  %s (%d bytes)" % (r.filename, r.file_size) for r in rows[:SHOWN])))
            if any(r.filename.lower().endswith("vbaproject.bin") for r in rows):
                out.append("contains VBA macros")
        except (OSError, ValueError, zipfile.BadZipFile) as e2:
            out.append("archive unreadable: %s" % e2)
    found = [s.decode("latin-1") for s in re.findall(rb"[\x20-\x7e]{6,}", head)]
    found += [s.decode("utf-16-le") for s in re.findall(rb"(?:[\x20-\x7e]\0){6,}", head)]
    telling = list(dict.fromkeys(s[:200] for s in found if TELLING.search(s)))
    out.append("strings: %d, of which telling:\n%s" % (len(found), "\n".join("  " + s for s in telling[:SHOWN]) or "  none"))
    return "\n".join(out)


def triage(raw):
    m = email.message_from_bytes(raw, policy=email.policy.default)

    def head(name):
        try:
            return [str(v) for v in m.get_all(name) or []]
        except Exception:   # noqa: BLE001 - a header malformed on purpose
            return [v for k, v in m.raw_items() if k.lower() == name.lower()]
    if not (head("From") or head("Received") or head("Subject")):
        raise ValueError("not an email's source (a .eml, or the message with its headers)")
    out = ["%s: %s" % (h, v) for h in ("From", "Reply-To", "Return-Path", "To", "Subject", "Date", "Message-ID",
                                       "X-Originating-IP", "X-Mailer") for v in head(h)[:3]]

    def domain(name):
        found = re.search(r"@([\w.-]+)", (head(name) or [""])[0])
        return found and found.group(1).lower()
    for name in ("Reply-To", "Return-Path"):
        if domain(name) and domain("From") and domain(name) != domain("From"):
            out.append("NOTE: %s is at another domain than From" % name)
    auth = " ".join(head("Authentication-Results") + head("Received-SPF") + head("ARC-Authentication-Results"))
    out.append("authentication (as the headers claim; trust only your own gateway's): " + (", ".join(
        dict.fromkeys(re.findall(r"\b(?:spf|dkim|dmarc|arc|compauth)=\w+", auth, re.I))) or "no results in the headers"))
    hops = head("Received")
    if hops:
        out.append("hops, first to last:\n" + "\n".join("  " + re.sub(r"\s+", " ", h)[:300] for h in reversed(hops[:20])))
    links, files = {}, []
    for part in m.walk():
        if part.is_multipart():
            continue
        data = part.get_payload(decode=True) or b""
        if part.get_filename() or part.get_content_disposition() == "attachment":
            files.append("  %s (%s, %d bytes) sha256 %s" % (part.get_filename() or "(no name)", part.get_content_type(), len(data),
                                                           hashlib.sha256(data).hexdigest()))
        elif part.get_content_maintype() == "text":
            t = data[:TEXT_MAX].decode("utf-8", "replace")
            links.update(iocs(t).get("urls", {}))
            for url, words in re.findall(r"<a\b[^>]{0,2000}?href=[\"']([^\"']{1,2000})[\"'][^>]{0,2000}>([^<]{1,300})", t, re.I):
                shown, real = (urllib.parse.urlsplit(x).hostname if x.strip().startswith("http") else None for x in (words.strip(), url))
                if shown and real and shown != real:
                    out.append("NOTE: a link shows %s and goes to %s" % (defang(shown), defang(real)))
            body = re.sub(r"\s+", " ", re.sub(r"<[^<>]{0,5000}>", " ", t)).strip()
            out.append("%s body: %s" % (part.get_content_type(), body[:2000]))
    out.append("links:\n" + ("\n".join("  " + defang(u) for u in list(links)[:SHOWN]) or "  none"))
    out.append("attachments:\n" + ("\n".join(files) or "  none"))
    return "\n".join(out)


# ---------------------------------------------------------------- CVEs
def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "colibri", "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = r.read(32 << 20)
        return json.loads(gzip.decompress(data) if r.headers.get("Content-Encoding") == "gzip" else data)


def cve_facts(cve):
    def nvd():
        rows = fetch("https://services.nvd.nist.gov/rest/json/cves/2.0?cveId=" + cve).get("vulnerabilities") or []
        if not rows:
            return "NVD: not listed"
        c = rows[0]["cve"]
        lines = ["%s, published %s, %s" % (cve, c.get("published", "")[:10], c.get("vulnStatus", "")),
                 next((d["value"] for d in c.get("descriptions", []) if d.get("lang") == "en"), "")]
        for kind, scores in (c.get("metrics") or {}).items():
            s = scores[0].get("cvssData") or {}
            if not s.get("baseScore"):
                continue
            lines.append("%s: %s %s" % (kind, s.get("baseScore"), s.get("vectorString", "")))
        lines += ["weakness: " + d["value"] for w in c.get("weaknesses", [])[:3] for d in w.get("description", [])[:1]]
        return "\n".join(lines + ["reference: " + r["url"] for r in c.get("references", [])[:8]])

    def epss():
        rows = fetch("https://api.first.org/data/v1/epss?cve=" + cve).get("data") or []
        return "EPSS: %.1f%% chance of exploitation in 30 days, above %.0f%% of all CVEs" % (
            float(rows[0]["epss"]) * 100, float(rows[0]["percentile"]) * 100) if rows else "EPSS: no score"

    def kev():
        if time.time() - KEV["at"] > 6 * 3600:
            d = fetch("https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json")
            KEV.update(at=time.time(), rows={v["cveID"]: v for v in d["vulnerabilities"]})
        v = KEV["rows"].get(cve)
        return "CISA KEV: exploited in the wild, added %s, due %s, ransomware use: %s. %s" % (
            v["dateAdded"], v["dueDate"], v.get("knownRansomwareCampaignUse"), v["requiredAction"]) if v else "CISA KEV: not listed"
    out = []
    for name, get in (("NVD", nvd), ("EPSS", epss), ("CISA KEV", kev)):
        try:
            out.append(get())
        except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
            out.append("%s: no answer (%s), so unknown" % (name, e))
    return "\n\n".join(out)
