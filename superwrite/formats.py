"""Safe document persistence and portable exports. No legacy Corel code is used."""
from __future__ import annotations

import html
import json
import re
from collections.abc import Iterator
from pathlib import Path

from suite_files import atomic_write as atomic_write

from .model import Page, Paragraph, RichDocument, TextStyle
from .objects import compose


def native_bytes(doc):
    return (json.dumps(doc.to_dict(), ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def load_document(path):
    path = Path(path).expanduser().resolve()
    ext = path.suffix.lower()
    backup = path.name.lower().endswith(".twp.bak")
    if ext == ".twp" or backup:
        try:
            doc = RichDocument.from_dict(json.loads(path.read_text(encoding="utf-8-sig")))
        except (KeyError, TypeError, AttributeError, OverflowError) as exc:
            raise ValueError(f"Malformed SuperWrite document: {exc}") from exc
    elif ext == ".docx":
        doc = read_docx(path)
    elif ext in (".txt", ".md", ".text", ""):
        doc = RichDocument(path.read_text(encoding="utf-8-sig"))
    else:
        raise ValueError("Open supports .twp, .docx and UTF-8 .txt/.md. Legacy .wpd is not supported.")
    doc.path = path
    if backup:
        doc._saved = None
    elif ext != ".twp":
        doc.mark_saved()
    return doc


def save_document(doc, path):
    path = Path(path).expanduser()
    if path.suffix.lower() != ".twp":
        raise ValueError("Save rich documents as .twp; use Export for other formats.")
    path = atomic_write(path, native_bytes(doc), backup=True)
    doc.path = path
    doc.mark_saved()
    return path


def runs(doc: RichDocument, start: int, end: int) -> Iterator[tuple[str, TextStyle]]:
    index = start
    while index < end:
        style = doc.styles[index]
        last = index + 1
        while last < end and doc.styles[last] == style:
            last += 1
        yield doc.text[index:last], style
        index = last


def html_inline(doc, start, end):
    parts = []
    for text, style in runs(doc, start, end):
        value = html.escape(text).replace("\f", '<span class="page-break"></span>')
        if style.bold:
            value = f"<strong>{value}</strong>"
        if style.italic:
            value = f"<em>{value}</em>"
        if style.underline:
            value = f"<u>{value}</u>"
        if style.strike:
            value = f"<s>{value}</s>"
        # Escape font names inside a quoted CSS string as well as the HTML attribute.
        font = style.font.replace("\\", "\\\\").replace("'", "\\'").replace("\n", " ")
        parts.append(f'<span style="font-family:{html.escape(chr(39)+font+chr(39), quote=True)};'
                     f'font-size:{style.size}pt' + (f';color:{style.color}' if style.color else '') + f'">{value}</span>')
    return "".join(parts)


def to_html(doc):
    if doc.objects:
        layout = compose(doc)
        lines = []
        for row in layout.lines:
            parts = []
            for char, color in row:
                value = html.escape(char)
                tokens = color.split()
                css = ";".join(([f"color:{t}" for t in tokens if t.startswith("#")]) +
                               (["font-weight:bold"] if "bold" in tokens else []) +
                               (["font-style:italic"] if "italic" in tokens else []) +
                               (["text-decoration:" + " ".join(t for t, key in (("underline", "underline"), ("line-through", "strike")) if key in tokens)] if "underline" in tokens or "strike" in tokens else []))
                parts.append(f'<span style="{css}">{value}</span>' if css else value)
            lines.append("".join(parts))
        return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
                f'<title>{html.escape(doc.title or "SuperWrite document")}</title>'
                '<style>body{background:#203b50;color:#e4edf3;margin:2rem auto;width:fit-content;}'
                f'@page{{size:{doc.page.width/10}in {doc.page.height/6}in;margin:{doc.page.top/6}in {doc.page.right/10}in {doc.page.bottom/6}in {doc.page.left/10}in;}}'
                'pre{font:12pt/12pt "Courier New",monospace;white-space:pre;} '
                '@media print{body{margin:0;}pre{print-color-adjust:exact;}}</style></head><body>'
                f'<header>{html.escape(doc.page.header)}</header><pre class="object-layout">' + "\n".join(lines) +
                '</pre>' + ('<h2>Notes</h2><ol>' + ''.join('<li>'+html.escape(n)+'</li>' for n in doc.notes) + '</ol>' if doc.notes else '') +
                f'<footer>{html.escape(doc.page.footer)}</footer></body></html>')
    page = doc.page
    body, offset, in_table = [], 0, False
    for text, para, prefix in zip(doc.text.split("\n"), doc.paragraphs, doc.iter_prefixes()):
        if para.kind == "table":
            if not in_table:
                body.append("<table>")
                in_table = True
            cells, cell_offset = [], offset
            for cell in text.split("\t"):
                cells.append("<td>" + html_inline(doc, cell_offset, cell_offset + len(cell)) + "</td>")
                cell_offset += len(cell) + 1
            body.append("<tr>" + "".join(cells) + "</tr>")
        else:
            if in_table:
                body.append("</table>")
                in_table = False
            tag = {"heading1": "h1", "heading2": "h2"}.get(para.kind, "p")
            prefix = html.escape(prefix.lstrip())
            content = html_inline(doc, offset, offset + len(text)) or "<br>"
            body.append(f'<{tag} style="text-align:{para.align};margin-left:{para.indent}ch;'
                        f'line-height:{para.spacing * 1.3}">{prefix}{content}</{tag}>')
        offset += len(text) + 1
    if in_table:
        body.append("</table>")
    if doc.notes:
        body.append('<section class="notes"><h2>Notes</h2><ol>' + "".join(
            "<li>" + html.escape(note) + "</li>" for note in doc.notes) + "</ol></section>")
    if doc.comments:
        body.append("<!-- Document comments: " + html.escape(" | ".join(doc.comments)).replace("--", "—") + " -->")
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>{html.escape(doc.title or 'SuperWrite document')}</title>
<meta name="author" content="{html.escape(doc.author, quote=True)}">
<style>
@page {{size:{page.width / 10}in {page.height / 6}in; margin:{page.top / 6}in {page.right / 10}in {page.bottom / 6}in {page.left / 10}in;}}
body {{max-width:{page.width-page.left-page.right}ch;margin:3rem auto;font-family:monospace;color:#172538;line-height:1.3;}}
p {{white-space:pre-wrap;min-height:1em;margin:.4em 0;}} h1,h2 {{line-height:1.2;}}
table {{border-collapse:collapse;width:100%;}} td {{border:1px solid #607080;padding:.35em;white-space:pre-wrap;}}
header,footer {{color:#526579;}} .page-break {{display:block;break-after:page;}}
@media print {{body {{max-width:none;margin:0;}} header {{position:fixed;top:-2em;}} footer {{position:fixed;bottom:-2em;}}}}
</style></head><body><header>{html.escape(page.header)}</header>
{chr(10).join(body)}
<footer>{html.escape(page.footer)}</footer></body></html>'''


def to_markdown(doc: RichDocument) -> str:
    if doc.objects:
        text = "\n".join(compose(doc).plain_lines())
        fence = "~" * max(3, max((len(m.group())+1 for m in re.finditer(r"~+", text)), default=3))
        return fence + "text\n" + text + "\n" + fence + "\n" + ("\nNotes\n" + "\n".join(doc.notes) if doc.notes else "")
    lines, offset = [], 0
    for row, (text, prefix) in enumerate(zip(doc.text.split("\n"), doc.iter_prefixes())):
        para = doc.paragraphs[row]
        parts = []
        for value, style in runs(doc, offset, offset + len(text)):
            for character in ("\\", "*", "_", "[", "]", "<", ">", "`", "#"):
                value = value.replace(character, "\\" + character)
            if style.bold:
                value = "**" + value + "**"
            if style.italic:
                value = "*" + value + "*"
            if style.underline:
                value = "<u>" + value + "</u>"
            if style.strike:
                value = "~~" + value + "~~"
            parts.append(value)
        prefix = {"heading1": "# ", "heading2": "## "}.get(para.kind, prefix)
        value = prefix + "".join(parts).replace("\f", "\n\n---\n\n")
        if para.kind == "table":
            value = "| " + value.replace("|", "\\|").replace("\t", " | ") + " |"
            if row == 0 or doc.paragraphs[row-1].kind != "table":
                value += "\n| " + " | ".join(["---"] * (text.count("\t") + 1)) + " |"
        lines.append(value)
        offset += len(text) + 1
    if doc.notes:
        lines.extend(["", "## Notes"] + [f"{i}. {note}" for i, note in enumerate(doc.notes, 1)])
    return "\n".join(lines) + "\n"


def rtf_escape(value):
    result = []
    for char in value:
        if char in "\\{}":
            result.append("\\" + char)
        elif char == "\t":
            result.append("\\tab ")
        elif char == "\f":
            result.append("\\page ")
        elif char == "\n":
            result.append("\\line ")
        elif ord(char) >= 128:
            for i in range(0, len(encoded := char.encode("utf-16-le")), 2):
                code = int.from_bytes(encoded[i:i+2], "little", signed=True)
                result.append(f"\\u{code}?")
        elif ord(char) >= 32:
            result.append(char)
    return "".join(result)


def to_rtf(doc):
    if doc.objects:
        doc = flattened_objects(doc)
    fonts = sorted({s.font for s in doc.styles} | {"Courier New"})
    colors = sorted({s.color for s in doc.styles if s.color})
    page = doc.page
    content = [r"{\rtf1\ansi\deff0\uc1{\fonttbl" + "".join(
        f"{{\\f{i} {rtf_escape(font)};}}" for i, font in enumerate(fonts)) + "}",
        "{\\colortbl ;" + "".join(f"\\red{int(c[1:3],16)}\\green{int(c[3:5],16)}\\blue{int(c[5:7],16)};" for c in colors) + "}",
        f"\\paperw{page.width*144}\\paperh{page.height*240}"
        f"\\margl{page.left*144}\\margr{page.right*144}\\margt{page.top*240}\\margb{page.bottom*240}"]
    def field_text(value):
        return "".join(r"{\field{\*\fldinst " + ("PAGE" if chunk == "{page}" else "NUMPAGES")
                       + r"}{\fldrslt 1}}" if chunk in ("{page}", "{pages}") else rtf_escape(chunk)
                       for chunk in re.split(r"(\{pages?\})", value))
    if page.header:
        content.append("{\\header " + field_text(page.header) + "}")
    if page.footer or page.numbers:
        footer = field_text(page.footer or "{page}")
        content.append("{\\footer\\qc " + footer + "}")
    offset = 0
    for text, para, prefix in zip(doc.text.split("\n"), doc.paragraphs, doc.iter_prefixes()):
        alignment = {"left": "ql", "center": "qc", "right": "qr", "justify": "qj"}[para.align]
        content.append(f"\\pard\\{alignment}\\li{para.indent*144}\\sl{240*para.spacing} ")
        content.append(rtf_escape(prefix.lstrip()))
        for value, style in runs(doc, offset, offset + len(text)):
            bold = style.bold or para.kind.startswith("heading")
            content.append(f"{{\\f{fonts.index(style.font)}\\fs{style.size*2}"
                           f"\\cf{colors.index(style.color)+1 if style.color else 0}"
                           f"\\b{int(bold)}\\i{int(style.italic)}\\ul{int(style.underline)}"
                           f"\\strike{int(style.strike)} {rtf_escape(value)}}}")
        content.append("\\par\n")
        offset += len(text) + 1
    for i, note in enumerate(doc.notes, 1):
        content.append(f"\\pard [{i}] {rtf_escape(note)}\\par\n")
    content.append("}")
    return "".join(content)


def docx_bytes(doc):
    if doc.objects:
        doc = flattened_objects(doc)
    from io import BytesIO
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor

    result = Document()
    result.core_properties.title, result.core_properties.author = doc.title, doc.author
    section, page = result.sections[0], doc.page
    section.page_width, section.page_height = Inches(page.width/10), Inches(page.height/6)
    section.left_margin, section.right_margin = Inches(page.left/10), Inches(page.right/10)
    section.top_margin, section.bottom_margin = Inches(page.top/6), Inches(page.bottom/6)
    for container, value in ((section.header, page.header), (section.footer, page.footer or ("{page}" if page.numbers else ""))):
        paragraph = container.paragraphs[0]
        for chunk in re.split(r"(\{pages?\})", value):
            if chunk in ("{page}", "{pages}"):
                field = OxmlElement("w:fldSimple")
                field.set(qn("w:instr"), "PAGE" if chunk == "{page}" else "NUMPAGES")
                paragraph._p.append(field)
            else:
                paragraph.add_run(chunk)
    offset, table = 0, None
    previous_table = False
    for row, text in enumerate(doc.text.split("\n")):
        para = doc.paragraphs[row]
        if para.kind == "table":
            cells = text.split("\t")
            if table is None or not previous_table or len(table.columns) != len(cells):
                table = result.add_table(rows=0, cols=len(cells))
                table.style = "Table Grid"
            target_paragraphs = [cell.paragraphs[0] for cell in table.add_row().cells]
        else:
            cells = [text]
            name = {"heading1": "Heading 1", "heading2": "Heading 2", "bullet": "List Bullet", "numbered": "List Number"}.get(para.kind)
            target_paragraphs = [result.add_paragraph(style=name)]
        cell_offset = offset
        for cell_text, target in zip(cells, target_paragraphs):
            target.alignment = {"left": WD_ALIGN_PARAGRAPH.LEFT, "center": WD_ALIGN_PARAGRAPH.CENTER,
                                "right": WD_ALIGN_PARAGRAPH.RIGHT, "justify": WD_ALIGN_PARAGRAPH.JUSTIFY}[para.align]
            target.paragraph_format.left_indent = Inches(para.indent/10)
            target.paragraph_format.line_spacing = para.spacing
            for value, style in runs(doc, cell_offset, cell_offset + len(cell_text)):
                for index, part in enumerate(value.split("\f")):
                    run = target.add_run()
                    if index:
                        run.add_break(WD_BREAK.PAGE)
                    run.add_text(part)
                    run.bold, run.italic = style.bold or para.kind.startswith("heading"), style.italic
                    run.underline, run.font.strike = style.underline, style.strike
                    run.font.name, run.font.size = style.font, Pt(style.size)
                    if style.color:
                        run.font.color.rgb = RGBColor.from_string(style.color[1:])
            cell_offset += len(cell_text) + 1
        previous_table = para.kind == "table"
        offset += len(text) + 1
    for i, note in enumerate(doc.notes, 1):
        result.add_paragraph(f"[{i}] {note}")
    if doc.comments:
        result.add_heading("Document comments", 2)
        for comment in doc.comments:
            result.add_paragraph(comment)
    stream = BytesIO()
    result.save(stream)
    return stream.getvalue()


def read_docx(path):
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph as DocxParagraph
    from docx.oxml.ns import qn
    from docx.shared import Length

    source = Document(path)
    texts, styles, paragraphs = [], [], []

    def append_paragraph(p, table=False):
        char_styles, content = [], []
        for run in p.runs:
            style = TextStyle(bool(run.bold), bool(run.italic), bool(run.underline),
                              bool(run.font.strike), run.font.name or "Courier New",
                              max(6, min(72, int(run.font.size.pt))) if run.font.size else 12,
                              "#"+str(run.font.color.rgb) if run.font.color.rgb is not None else "")
            value = "".join(child.text or "" if child.tag == qn("w:t") else "\t" if child.tag == qn("w:tab")
                            else ("\f" if child.get(qn("w:type")) == "page" else "\n")
                            if child.tag in (qn("w:br"), qn("w:cr")) else "" for child in run._r)
            content.append(value)
            char_styles.extend([style] * len(value))
        text = "".join(content)
        # Hyperlinks and unsupported embedded objects may not be exposed as runs.
        if text.replace("\f", "") != p.text:
            text = p.text
            char_styles = [TextStyle()] * len(text)
        name = p.style.name if p.style else ""
        kind = "table" if table else {"Heading 1": "heading1", "Heading 2": "heading2",
                                     "List Bullet": "bullet", "List Number": "numbered"}.get(name, "body")
        align = {0: "left", 1: "center", 2: "right", 3: "justify"}.get(p.alignment, "left")
        indent = p.paragraph_format.left_indent
        para = Paragraph(align, max(0, min(40, round(indent.inches*10))) if indent else 0, kind,
                         2 if p.paragraph_format.line_spacing == 2 else 1)
        # Soft returns become editable logical paragraphs with the same format.
        offset = 0
        for line in text.split("\n"):
            texts.append(line)
            styles.extend(char_styles[offset:offset+len(line)] + [TextStyle()])
            paragraphs.append(para)
            offset += len(line) + 1

    for block in source.iter_inner_content():
        if isinstance(block, DocxParagraph):
            append_paragraph(block)
        elif isinstance(block, Table):
            for row in block.rows:
                cells = []
                cell_styles = []
                for cell in row.cells:
                    value = " ".join(p.text for p in cell.paragraphs).replace("\n", " ").replace("\t", " ")
                    cells.append(value)
                    cell_styles.extend([TextStyle()] * (len(value) + 1))
                texts.append("\t".join(cells))
                styles.extend(cell_styles)
                paragraphs.append(Paragraph(kind="table"))
    doc = RichDocument("\n".join(texts))
    if texts:
        doc.styles, doc.paragraphs = styles[:-1], paragraphs
    doc.title, doc.author = source.core_properties.title or "", source.core_properties.author or ""
    if not source.sections:
        return doc
    section = source.sections[0]
    def units(length: Length | None, per_inch: int, default: int) -> int:
        return round(length.inches * per_inch) if length is not None else default

    defaults = Page()
    page = Page(width=units(section.page_width, 10, defaults.width), height=units(section.page_height, 6, defaults.height),
                left=units(section.left_margin, 10, defaults.left), right=units(section.right_margin, 10, defaults.right),
                top=units(section.top_margin, 6, defaults.top), bottom=units(section.bottom_margin, 6, defaults.bottom),
                header=section.header.paragraphs[0].text, footer=section.footer.paragraphs[0].text)
    try:
        page.validate()
        doc.page = page
    except ValueError:
        pass
    return doc


def export_document(doc, path):
    ext = Path(path).suffix.lower()
    if ext == ".docx":
        payload = docx_bytes(doc)
    elif ext in (".html", ".htm"):
        payload = to_html(doc).encode("utf-8")
    elif ext == ".rtf":
        payload = to_rtf(doc).encode("ascii")
    elif ext == ".md":
        payload = to_markdown(doc).encode("utf-8")
    elif ext == ".txt":
        payload = ("\n".join(compose(doc).plain_lines()) if doc.objects else doc.text).encode("utf-8")
    elif ext == ".prn":
        payload = "\f\n".join(doc.paginate()[0]).encode("utf-8")
    else:
        raise ValueError("Export supports .txt, .md, .html, .rtf, .docx and paginated .prn.")
    return atomic_write(path, payload)


def flattened_objects(doc):
    """Portable fixed-pitch fallback for formats without this object model."""
    layout = compose(doc)
    result = RichDocument("\n".join(layout.plain_lines()))
    styles = []
    for row, text in zip(layout.lines, result.text.split("\n")):
        for _, token in row[:len(text)]:
            tokens = token.split()
            styles.append(TextStyle(bold="bold" in tokens, italic="italic" in tokens,
                                    underline="underline" in tokens, strike="strike" in tokens,
                                    color=next((t for t in tokens if t.startswith("#")), "")))
        styles.append(TextStyle())
    result.styles = styles[:-1]
    result.page = doc.page
    result.title, result.author = doc.title, doc.author
    result.notes, result.comments = list(doc.notes), list(doc.comments)
    return result
