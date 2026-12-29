"""Word, Excel and PowerPoint files from the text a model writes: Markdown to .docx and .pptx, CSV to .xlsx.
What a thread saves with write_file under such a name, and an answer downloaded from the page. Only what Markdown
says: headings, lists, tables, code, bold, italic; no pictures, no template. Standard library only."""
import csv
import io
import re
import zipfile
from xml.sax.saxutils import escape

NS = "http://schemas.openxmlformats.org/"
REL = NS + "officeDocument/2006/relationships"
HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
W = 'xmlns:w="%swordprocessingml/2006/main"' % NS
P = 'xmlns:a="%sdrawingml/2006/main" xmlns:r="%s" xmlns:p="%spresentationml/2006/main"' % (NS, REL, NS)
MIME = "application/vnd.openxmlformats-officedocument."
BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]|[\ud800-\udfff]")       # XML cannot hold them


def xml(s):
    return escape(BAD.sub("", s), {'"': "&quot;"})


def pack(parts, types):
    """the zip: its parts, and the content type of each that is not a .rels"""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", HEAD + '<Types xmlns="%spackage/2006/content-types"><Default Extension="rels" '
                   'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>%s</Types>' % (NS, "".join(
                       '<Override PartName="/%s" ContentType="%s%s+xml"/>' % (p, MIME, t) for p, t in types)))
        for name, body in parts.items():
            z.writestr(name, HEAD + body)
    return out.getvalue()


def rels(*targets):
    return '<Relationships xmlns="%spackage/2006/relationships">%s</Relationships>' % (NS, "".join(
        '<Relationship Id="rId%d" Type="%s/%s" Target="%s"/>' % (i, REL, t, to) for i, (t, to) in enumerate(targets, 1)))


def cells(line):
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def blocks(md):
    """(kind, value) of a Markdown text: h1..h6, p, li (level, mark, text), code, table (rows), rule"""
    lines, i, para = md.replace("\r\n", "\n").split("\n"), 0, []

    def flush():
        if para:
            yield "p", " ".join(para)
            para.clear()
    while i < len(lines):
        s = lines[i]
        fence, head = re.match(r"\s*(```+|~~~+)", s), re.match(r"(#{1,6})\s+(.*?)\s*#*$", s)
        item = re.match(r"(\s*)([-*+]|\d+[.)])\s+(.*)", s)
        if fence:
            yield from flush()
            end = i + 1
            while end < len(lines) and not lines[end].strip().startswith(fence[1]):
                end += 1
            yield "code", "\n".join(lines[i + 1:end])
            i = end
        elif head:
            yield from flush()
            yield "h%d" % len(head[1]), head[2]
        elif re.fullmatch(r"\s*([-*_])(\s*\1){2,}\s*", s):
            yield from flush()
            yield "rule", ""
        elif item:
            yield from flush()
            yield "li", (len(item[1].expandtabs(4)) // 2, "•" if item[2] in "-*+" else item[2], item[3])
        elif "|" in s and i + 1 < len(lines) and re.fullmatch(r"\s*\|?(\s*:?-+:?\s*\|)+\s*(:?-+:?\s*)?", lines[i + 1]):
            yield from flush()
            rows, i = [cells(s)], i + 2
            while i < len(lines) and "|" in lines[i]:
                rows.append(cells(lines[i]))
                i += 1
            yield "table", rows
            continue
        elif s.strip():
            para.append(s.strip().lstrip("> "))
        else:
            yield from flush()
        i += 1
    yield from flush()


def runs(text):
    """(text, bold, italic, code) pieces of a line; a link keeps its address"""
    text = re.sub(r"!?\[([^\]]*)\]\(([^)\s]+)[^)]*\)", lambda m: m[1] if m[1] == m[2] else "%s (%s)" % (m[1], m[2]), text)
    for part in re.split(r"(\*\*.+?\*\*|`[^`]+`|(?<![\w*])\*[^*\s][^*]*\*(?!\w))", text):
        if part.startswith("**") and len(part) > 4:
            yield part[2:-2], True, False, False
        elif part[:1] == "`" and len(part) > 2:
            yield part[1:-1], False, False, True
        elif part[:1] == "*" and len(part) > 2:
            yield part[1:-1], False, True, False
        elif part:
            yield part, False, False, False


def docx(md):
    def par(text, style="", mark="", indent=0, bold=False):
        pr = ('<w:pStyle w:val="%s"/>' % style if style else "") + ('<w:ind w:left="%d" w:hanging="300"/>' % indent if indent else "")
        body = '<w:r><w:t>%s</w:t></w:r><w:r><w:tab/></w:r>' % xml(mark) if mark else ""
        for t, b, i, code in runs(text) if style != "Code" else [(text, False, False, False)]:
            look = ('<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:cs="Consolas"/>' if code else "") + \
                   ("<w:b/>" if b or bold else "") + ("<w:i/>" if i else "")
            body += '<w:r>%s<w:t xml:space="preserve">%s</w:t></w:r>' % ("<w:rPr>%s</w:rPr>" % look if look else "", xml(t))
        return "<w:p>%s%s</w:p>" % ("<w:pPr>%s</w:pPr>" % pr if pr else "", body)
    out = []
    for kind, v in blocks(md):
        if kind[0] == "h":
            out.append(par(v, "Heading" + kind[1]))
        elif kind == "p":
            out.append(par(v))
        elif kind == "li":
            out.append(par(v[2], "", v[1], 300 * (v[0] + 1)))
        elif kind == "code":
            out += [par(line, "Code") for line in v.split("\n")]
        elif kind == "table":
            wide = max(map(len, v))
            edge = "".join('<w:%s w:val="single" w:sz="4" w:color="A0A0A0"/>' % e for e in ("top", "left", "bottom", "right", "insideH", "insideV"))
            out.append('<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/><w:tblBorders>%s</w:tblBorders></w:tblPr><w:tblGrid>%s</w:tblGrid>%s'
                       "</w:tbl><w:p/>" % (edge, '<w:gridCol w:w="%d"/>' % (9638 // wide) * wide, "".join(
                           "<w:tr>%s</w:tr>" % "".join("<w:tc><w:tcPr><w:tcW w:w=\"%d\" w:type=\"dxa\"/></w:tcPr>%s</w:tc>" % (
                               9638 // wide, par(c, bold=n == 0)) for c in row + [""] * (wide - len(row))) for n, row in enumerate(v))))
    font = '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/>'
    styles = '<w:docDefaults><w:rPrDefault><w:rPr>%s<w:sz w:val="22"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:spacing ' \
             'w:after="120" w:line="264" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>' % font
    styles += '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
    for n, size in enumerate((36, 30, 26, 24, 22, 22), 1):
        styles += '<w:style w:type="paragraph" w:styleId="Heading%d"><w:name w:val="heading %d"/><w:basedOn w:val="Normal"/><w:next ' \
                  'w:val="Normal"/><w:pPr><w:keepNext/><w:spacing w:before="240"/><w:outlineLvl w:val="%d"/></w:pPr><w:rPr><w:b/><w:sz ' \
                  'w:val="%d"/></w:rPr></w:style>' % (n, n, n - 1, size)
    styles += '<w:style w:type="paragraph" w:styleId="Code"><w:name w:val="Code"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing ' \
              'w:after="0"/></w:pPr><w:rPr><w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:cs="Consolas"/><w:sz w:val="18"/></w:rPr></w:style>'
    return pack({
        "_rels/.rels": rels(("officeDocument", "word/document.xml")),
        "word/_rels/document.xml.rels": rels(("styles", "styles.xml")),
        "word/styles.xml": "<w:styles %s>%s</w:styles>" % (W, styles),
        "word/document.xml": '<w:document %s><w:body>%s<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1134" w:right="1134" '
                             'w:bottom="1134" w:left="1134" w:header="708" w:footer="708" w:gutter="0"/></w:sectPr></w:body></w:document>'
                             % (W, "".join(out) or "<w:p/>")},
        [("word/document.xml", "wordprocessingml.document.main"), ("word/styles.xml", "wordprocessingml.styles")])


def xlsx(text):
    """a sheet from CSV (or from a Markdown table); a number is a number, everything else is text: no formula is ever made"""
    table = next((v for kind, v in blocks(text) if kind == "table"), None) if text.lstrip().startswith("|") else None
    rows = table or list(csv.reader(io.StringIO(text), delimiter="\t" if "\t" in text.partition("\n")[0] else ","))
    out = []
    for r, row in enumerate(rows, 1):
        line = ""
        for c, v in enumerate(row):
            name, n = "", c
            while n >= 0:
                name, n = chr(65 + n % 26) + name, n // 26 - 1
            # more digits than Excel holds, or a zero in front (an id, a phone number), stay as they were written
            if re.fullmatch(r"-?(0|[1-9]\d{0,14})(\.\d{1,10})?", v.strip()) and r > 1:
                line += '<c r="%s%d"><v>%s</v></c>' % (name, r, v.strip())
            else:
                line += '<c r="%s%d" t="inlineStr"%s><is><t xml:space="preserve">%s</t></is></c>' % (name, r, ' s="1"' if r == 1 else "", xml(v[:32767]))
        out.append('<row r="%d">%s</row>' % (r, line))
    main = 'xmlns="%sspreadsheetml/2006/main"' % NS
    wide = [min(60, max([len(row[c]) for row in rows[:200] if c < len(row)] + [8]) + 2) for c in range(max(map(len, rows), default=0))]
    cols = "".join('<col min="%d" max="%d" width="%d" customWidth="1"/>' % (i, i, w) for i, w in enumerate(wide, 1))
    return pack({
        "_rels/.rels": rels(("officeDocument", "xl/workbook.xml")),
        "xl/_rels/workbook.xml.rels": rels(("worksheet", "worksheets/sheet1.xml"), ("styles", "styles.xml")),
        "xl/workbook.xml": '<workbook %s xmlns:r="%s"><sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>' % (main, REL),
        "xl/styles.xml": '<styleSheet %s><fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name '
                         'val="Calibri"/></font></fonts><fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill '
                         'patternType="gray125"/></fill></fills><borders count="1"><border/></borders><cellStyleXfs count="1"><xf/></cellStyleXfs>'
                         '<cellXfs count="2"><xf/><xf fontId="1" applyFont="1"/></cellXfs></styleSheet>' % main,
        "xl/worksheets/sheet1.xml": '<worksheet %s><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane='
                                    '"bottomLeft" state="frozen"/></sheetView></sheetViews>%s<sheetData>%s</sheetData></worksheet>' % (
                                        main, "<cols>%s</cols>" % cols if cols else "", "".join(out))},
        [("xl/workbook.xml", "spreadsheetml.sheet.main"), ("xl/styles.xml", "spreadsheetml.styles"),
         ("xl/worksheets/sheet1.xml", "spreadsheetml.worksheet")])


def pptx(md):
    """a slide for each # or ## heading (or after ---): its heading and the text, lists and tables under it"""
    slides = []
    for kind, v in blocks(md):
        if kind in ("h1", "h2") or kind == "rule" or not slides:
            if not (kind in ("h1", "h2") and slides and slides[-1] == ["", []]):
                slides.append(["", []])
            if kind in ("h1", "h2"):
                slides[-1][0] = v
            if kind in ("h1", "h2", "rule"):
                continue
        if kind == "li":
            slides[-1][1].append((v[0], v[1], v[2]))
        elif kind == "table":
            slides[-1][1] += [(0, "", "  |  ".join(row)) for row in v]
        elif kind == "code":
            slides[-1][1] += [(0, "", line) for line in v.split("\n")]
        elif kind != "rule":
            slides[-1][1].append((0, "", v))
    slides = [s for s in slides if s != ["", []]] or [["", []]]

    def par(text, size, level=0, mark="", bold=False):
        look = "".join('<a:r><a:rPr lang="en-US" sz="%d"%s%s/><a:t>%s</a:t></a:r>' % (
            size, ' b="1"' if b or bold else "", ' i="1"' if i else "", xml(t)) for t, b, i, _ in runs(text))
        pr = '<a:pPr marL="%d" indent="-285750"><a:buChar char="•"/></a:pPr>' % (285750 * (level + 1)) if mark == "•" else "<a:pPr><a:buNone/></a:pPr>"
        return "<a:p>%s%s%s</a:p>" % (pr, '<a:r><a:rPr lang="en-US" sz="%d"/><a:t>%s </a:t></a:r>' % (size, xml(mark)) if mark not in ("", "•") else "", look)

    def shape(n, name, role, y, h, body):
        return ('<p:sp><p:nvSpPr><p:cNvPr id="%d" name="%s"/><p:cNvSpPr/><p:nvPr><p:ph type="%s"%s/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm><a:off '
                'x="685800" y="%d"/><a:ext cx="10820400" cy="%d"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr><p:txBody>'
                '<a:bodyPr><a:normAutofit/></a:bodyPr><a:lstStyle/>%s</p:txBody></p:sp>' % (
                    n, name, role, ' idx="1"' if role == "body" else "", y, h, body or "<a:p/>"))
    tree = '<p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>%s</p:spTree></p:cSld>'
    empty = tree % (shape(2, "Title", "title", 457200, 1143000, "") + shape(3, "Text", "body", 1752600, 4572000, ""))
    keep = "<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>"
    parts, types = {}, []
    for i, (title, body) in enumerate(slides, 1):
        size = 2000 if sum(1 + len(t) // 90 for _, _, t in body) <= 11 else 1400
        parts["ppt/slides/slide%d.xml" % i] = "<p:sld %s>%s%s</p:sld>" % (P, tree % (
            shape(2, "Title", "title", 457200, 1143000, par(title, 3200, bold=True)) +
            shape(3, "Text", "body", 1752600, 4572000, "".join(par(t, size, lv, mark) for lv, mark, t in body))), keep)
        parts["ppt/slides/_rels/slide%d.xml.rels" % i] = rels(("slideLayout", "../slideLayouts/slideLayout1.xml"))
        types.append(("ppt/slides/slide%d.xml" % i, "presentationml.slide"))
    line = '<a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>'
    fill = '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    colours = "".join('<a:%s><a:srgbClr val="%s"/></a:%s>' % (n, c, n) for n, c in zip(
        "dk1 lt1 dk2 lt2 accent1 accent2 accent3 accent4 accent5 accent6 hlink folHlink".split(),
        "1A1A1A FFFFFF 333F48 EEF1F2 2F6F8F B5562B 5B7F3A 8A6D1F 7A4B63 4A5A66 2F6F8F 7A4B63".split()))
    face = '<a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/>'
    parts.update({
        "_rels/.rels": rels(("officeDocument", "ppt/presentation.xml")),
        "ppt/presentation.xml": '<p:presentation %s><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst><p:sldIdLst>%s'
                                '</p:sldIdLst><p:sldSz cx="12192000" cy="6858000"/><p:notesSz cx="6858000" cy="9144000"/></p:presentation>' % (
                                    P, "".join('<p:sldId id="%d" r:id="rId%d"/>' % (255 + i, i + 1) for i in range(1, len(slides) + 1))),
        "ppt/_rels/presentation.xml.rels": rels(("slideMaster", "slideMasters/slideMaster1.xml"),
                                                *[("slide", "slides/slide%d.xml" % i) for i in range(1, len(slides) + 1)]),
        "ppt/slideMasters/slideMaster1.xml": '<p:sldMaster %s>%s<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" '
            'accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/><p:sldLayoutIdLst><p:sldLayoutId '
            'id="2147483649" r:id="rId1"/></p:sldLayoutIdLst></p:sldMaster>' % (P, empty),
        "ppt/slideMasters/_rels/slideMaster1.xml.rels": rels(("slideLayout", "../slideLayouts/slideLayout1.xml"), ("theme", "../theme/theme1.xml")),
        "ppt/slideLayouts/slideLayout1.xml": '<p:sldLayout %s type="obj">%s%s</p:sldLayout>' % (P, empty, keep),
        "ppt/slideLayouts/_rels/slideLayout1.xml.rels": rels(("slideMaster", "../slideMasters/slideMaster1.xml")),
        "ppt/theme/theme1.xml": '<a:theme xmlns:a="%sdrawingml/2006/main" name="Plain"><a:themeElements><a:clrScheme name="Plain">%s</a:clrScheme>'
            '<a:fontScheme name="Plain"><a:majorFont>%s</a:majorFont><a:minorFont>%s</a:minorFont></a:fontScheme><a:fmtScheme name="Plain"><a:fillStyleLst>%s'
            '</a:fillStyleLst><a:lnStyleLst>%s</a:lnStyleLst><a:effectStyleLst>%s</a:effectStyleLst><a:bgFillStyleLst>%s</a:bgFillStyleLst></a:fmtScheme>'
            '</a:themeElements></a:theme>' % (NS, colours, face, face, fill * 3, line * 3, "<a:effectStyle><a:effectLst/></a:effectStyle>" * 3, fill * 3)})
    return pack(parts, types + [("ppt/presentation.xml", "presentationml.presentation.main"), ("ppt/theme/theme1.xml", "theme"),
                                ("ppt/slideMasters/slideMaster1.xml", "presentationml.slideMaster"),
                                ("ppt/slideLayouts/slideLayout1.xml", "presentationml.slideLayout")])


MAKE = {".docx": docx, ".xlsx": xlsx, ".pptx": pptx}
