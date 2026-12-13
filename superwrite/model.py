"""Rich document model, independent of the terminal interface."""
from __future__ import annotations

import re
import textwrap
from collections.abc import Iterator
from dataclasses import asdict, dataclass, replace
from itertools import groupby
from pathlib import Path
from typing import TypeAlias

from suite_files import Recovery
from terminal_ui import literal_pattern

from .objects import DocumentObject, compose


@dataclass(frozen=True)
class TextStyle:
    bold: bool = False
    italic: bool = False
    underline: bool = False
    strike: bool = False
    font: str = "Courier New"
    size: int = 12
    color: str = ""

    def validate(self):
        if type(self.size) is not int or not 6 <= self.size <= 72 or not isinstance(self.font, str):
            raise ValueError("Invalid font settings.")
        if not isinstance(self.color, str) or (self.color and not re.fullmatch(r"#[0-9a-fA-F]{6}", self.color)):
            raise ValueError("Invalid text color.")
        if any(type(value) is not bool for value in (self.bold, self.italic, self.underline, self.strike)):
            raise ValueError("Invalid text attributes.")


@dataclass(frozen=True)
class Paragraph:
    align: str = "left"
    indent: int = 0
    kind: str = "body"
    spacing: int = 1

    def prefix(self, number: int = 0) -> str:
        indent = " " * self.indent
        return indent + (f"{number}. " if number else "• " if self.kind == "bullet" else "")

    def validate(self):
        if (self.align not in ("left", "center", "right", "justify")
                or self.kind not in ("body", "heading1", "heading2", "bullet", "numbered", "table")
                or type(self.indent) is not int or not 0 <= self.indent <= 40
                or type(self.spacing) is not int or self.spacing not in (1, 2)):
            raise ValueError("Invalid paragraph formatting.")


@dataclass(frozen=True)
class Page:
    width: int = 80
    height: int = 60
    left: int = 8
    right: int = 8
    top: int = 4
    bottom: int = 4
    header: str = ""
    footer: str = ""
    numbers: bool = True

    def validate(self):
        if any(type(v) is not int for v in (self.width, self.height, self.left, self.right, self.top, self.bottom)):
            raise ValueError("Page dimensions and margins must be integers.")
        if not isinstance(self.header, str) or not isinstance(self.footer, str) or type(self.numbers) is not bool:
            raise ValueError("Invalid page header, footer or numbering.")
        if not 30 <= self.width <= 200 or not 15 <= self.height <= 150:
            raise ValueError("Page width must be 30–200; height must be 15–150.")
        if any(v < 0 for v in (self.left, self.right, self.top, self.bottom)):
            raise ValueError("Margins cannot be negative.")
        if self.width - self.left - self.right < 20:
            raise ValueError("Leave at least 20 text columns between margins.")
        if self.height - self.top - self.bottom < 5:
            raise ValueError("Leave at least 5 text lines between margins.")


DocumentState: TypeAlias = tuple[
    str, TextStyle | tuple[TextStyle, ...], Paragraph | tuple[Paragraph, ...], Page, str, str,
    tuple[str, ...], tuple[str, ...], tuple[tuple[str, int], ...],
    tuple[DocumentObject, ...],
]
HistoryEntry: TypeAlias = tuple[DocumentState, int]


class RichDocument:
    def __init__(self, text: str = ""):
        self.text = text.replace("\r\n", "\n").replace("\r", "\n")
        self.styles = [TextStyle()] * len(self.text)
        self.paragraphs = [Paragraph()] * (self.text.count("\n") + 1)
        self.page = Page()
        self.title = ""
        self.author = ""
        self.notes: list[str] = []
        self.comments: list[str] = []
        self.bookmarks: dict[str, int] = {}
        self.objects: list[DocumentObject] = []
        self.path: Path | None = None
        self.recovery = Recovery()
        self.cursor = 0
        self._undo: list[HistoryEntry] = []
        self._redo: list[HistoryEntry] = []
        self._saved: DocumentState | None = self.state()
        self._word_count = (-1, "")

    def state(self) -> DocumentState:
        # Plain documents share a single style across all characters. Store it
        # once in each snapshot instead of retaining a pointer per character.
        styles = self.styles[0] if self.styles and self.styles.count(self.styles[0]) == len(self.styles) else tuple(self.styles)
        para = self.paragraphs[0]
        paragraphs = para if self.paragraphs.count(para) == len(self.paragraphs) else tuple(self.paragraphs)
        return (self.text, styles, paragraphs, self.page,
                self.title, self.author, tuple(self.notes), tuple(self.comments),
                tuple(self.bookmarks.items()), tuple(self.objects))

    @property
    def dirty(self):
        saved = self._saved
        return saved is None or self.text != saved[0] or self.state() != saved

    def mark_saved(self):
        self._saved = self.state()

    def checkpoint(self, entry: HistoryEntry | None = None):
        self._undo.append((self.state(), self.cursor) if entry is None else entry)
        if len(self._undo) > 300:
            del self._undo[0]
        self._redo.clear()

    def _restore(self, entry: HistoryEntry):
        state, self.cursor = entry
        (self.text, styles, paras, self.page, self.title, self.author,
         notes, comments, bookmarks, objects) = state
        self.styles = [styles]*len(self.text) if isinstance(styles, TextStyle) else list(styles)
        self.paragraphs = [paras]*(self.text.count("\n")+1) if isinstance(paras, Paragraph) else list(paras)
        self.notes, self.comments = list(notes), list(comments)
        self.bookmarks = dict(bookmarks)
        self.objects = list(objects)

    def undo(self):
        return self._step_history(self._undo, self._redo)

    def redo(self):
        return self._step_history(self._redo, self._undo)

    def _step_history(self, source: list[HistoryEntry], destination: list[HistoryEntry]) -> bool:
        if not source:
            return False
        destination.append((self.state(), self.cursor))
        self._restore(source.pop())
        return True

    def row_at(self, position):
        return self.text.count("\n", 0, max(0, min(position, len(self.text))))

    def replace(self, start, end, value, style=None, record=True):
        """Replace a range, preserving the surrounding character/paragraph styles."""
        if not 0 <= start <= end <= len(self.text):
            raise ValueError("Invalid edit range.")
        value = value.replace("\r\n", "\n").replace("\r", "\n")
        if record:
            self.checkpoint()
        first, last = self.row_at(start), self.row_at(end)
        para = self.paragraphs[first]
        inherited = style or (self.styles[start] if end > start else self.styles[start - 1] if start else TextStyle())
        self.styles[start:end] = [inherited] * len(value)
        self.paragraphs[first:last + 1] = [para] * (value.count("\n") + 1)
        self.text = self.text[:start] + value + self.text[end:]
        delta = len(value) - (end - start)
        self.bookmarks = {k: (v if v < start else v + delta if v >= end else start)
                          for k, v in self.bookmarks.items()}
        for index, item in enumerate(self.objects):
            if item.anchor >= start:
                anchor = item.anchor + delta if item.anchor >= end else start
                if anchor != item.anchor:
                    self.objects[index] = replace(item, anchor=anchor)
        self.cursor = start + len(value)

    def add_object(self, item: DocumentObject):
        if len(self.objects) >= 500:
            raise ValueError("A document can contain at most 500 objects.")
        item.validate(len(self.text))
        self.checkpoint()
        self.objects.append(item)
        return len(self.objects)-1

    def update_object(self, index: int, **changes):
        item = replace(self.objects[index], **changes)
        item.validate(len(self.text))
        if item != self.objects[index]:
            self.checkpoint()
            self.objects[index] = item

    def delete_object(self, index: int):
        self.checkpoint()
        del self.objects[index]

    def format_text(self, start, end, *, record=True, **changes):
        if start == end:
            return
        updated = {}
        styles = self.styles[start:end]
        for i, style in enumerate(styles):
            if style not in updated:
                updated[style] = replace(style, **changes)
                updated[style].validate()
            styles[i] = updated[style]
        if record:
            self.checkpoint()
        self.styles[start:end] = styles

    def format_paragraph(self, start, end, *, record=True, **changes):
        first = self.row_at(start)
        last = self.row_at(end - 1 if end > start else end)
        paragraphs = [replace(para, **changes) for para in self.paragraphs[first:last+1]]
        for para in paragraphs:
            para.validate()
        if record:
            self.checkpoint()
        self.paragraphs[first:last+1] = paragraphs

    def find(self, query: str, start: int = 0, case: bool = False, whole: bool = False) -> tuple[int, int] | None:
        if not query:
            return None
        pattern = literal_pattern(query, case, whole)
        match = pattern.search(self.text, start) or pattern.search(self.text)
        return match.span() if match else None

    def replace_all(self, query, replacement, case=False, whole=False):
        if not query:
            return 0
        matches = literal_pattern(query, case, whole).finditer(self.text)
        replacement = replacement.replace("\r\n", "\n").replace("\r", "\n")
        newlines = replacement.count("\n")
        # Copy each unchanged span once. New text inherits the first matched
        # character's style and each inserted break inherits its paragraph.
        text: list[str] = []
        styles: list[TextStyle] = []
        paragraphs = [self.paragraphs[0]]
        anchors = sorted(set(self.bookmarks.values()) | {item.anchor for item in self.objects}, reverse=True)
        mapped: dict[int, int] = {}
        cursor = self.cursor
        previous = row = delta = count = 0
        for match in matches:
            start, end = match.span()
            if not count:
                cursor = start + len(replacement)
            count += 1
            text.extend((self.text[previous:start], replacement))
            styles.extend(self.styles[previous:start])
            styles.extend([self.styles[start]] * len(replacement))
            first = row + self.text.count("\n", previous, start)
            paragraphs.extend(self.paragraphs[row+1:first+1])
            paragraphs.extend([self.paragraphs[first]] * newlines)
            row = first + self.text.count("\n", start, end)
            while anchors and anchors[-1] < end:
                position = anchors.pop()
                mapped[position] = min(position, start) + delta
            delta += len(replacement) - (end-start)
            previous = end
        if not count:
            return 0
        self.checkpoint()
        text.append(self.text[previous:])
        styles.extend(self.styles[previous:])
        paragraphs.extend(self.paragraphs[row+1:])
        self.text, self.styles, self.paragraphs = "".join(text), styles, paragraphs
        self.bookmarks = {key: mapped.get(pos, pos+delta) for key, pos in self.bookmarks.items()}
        self.objects = [replace(item, anchor=mapped.get(item.anchor, item.anchor+delta)) for item in self.objects]
        self.cursor = cursor
        return count

    def word_count(self) -> int:
        count, text = self._word_count
        if count < 0 or text != self.text:
            count = sum(1 for _ in re.finditer(r"\b\w+(?:[’'-]\w+)*\b", self.text))
            self._word_count = count, self.text
        return count

    def stats(self):
        return {"Words": self.word_count(),
                "Characters": len(self.text), "Without spaces": sum(not c.isspace() for c in self.text),
                "Paragraphs": len(self.paragraphs), "Pages": len(self.paginate()[0])}

    def prefix(self, row: int) -> str:
        para = self.paragraphs[row]
        if para.kind != "numbered":
            return para.prefix()
        first = row
        while first > 0 and self.paragraphs[first-1].kind == "numbered":
            first -= 1
        return para.prefix(row-first+1)

    def iter_prefixes(self) -> Iterator[str]:
        number = 0
        for para in self.paragraphs:
            number = number+1 if para.kind == "numbered" else 0
            yield para.prefix(number)

    def table_widths(self, row):
        lines = self.text.split("\n")
        first, last = row, row
        while first > 0 and self.paragraphs[first-1].kind == "table":
            first -= 1
        while last+1 < len(lines) and self.paragraphs[last+1].kind == "table":
            last += 1
        return self.measure_table(lines[first:last+1])

    @staticmethod
    def measure_table(lines: list[str]) -> list[int]:
        widths: list[int] = []
        for line in lines:
            cells = line.split("\t")
            widths.extend([0] * (len(cells)-len(widths)))
            for col, cell in enumerate(cells):
                widths[col] = max(widths[col], len(cell))
        return widths

    def iter_table_widths(self, lines: list[str]) -> Iterator[list[int]]:
        """Yield column widths for each table row, measuring each table once."""
        start = 0
        for is_table, group in groupby(self.paragraphs, key=lambda para: para.kind == "table"):
            end = start + sum(1 for _ in group)
            if is_table:
                widths = self.measure_table(lines[start:end])
                for _ in range(start, end):
                    yield widths
            start = end

    def paginate(self):
        """Fixed-pitch print layout. Return pages and logical paragraph page numbers."""
        page = self.page
        page.validate()
        width = page.width - page.left - page.right
        capacity = page.height - page.top - page.bottom
        # Reserve header/footer lines inside the printable region.
        capacity -= int(bool(page.header)) + int(bool(page.footer) or page.numbers)
        capacity = max(1, capacity)
        pages, current, row_pages = [], [], []

        def flush():
            nonlocal current
            pages.append(current)
            current = []

        if self.objects:
            layout = compose(self)
            row_pages = [y//capacity+1 for y in layout.row_lines]
            for line in layout.plain_lines():
                if len(current) >= capacity:
                    flush()
                current.append(" " * page.left + line)

        lines = self.text.split("\n") if not self.objects else []
        table_widths = self.iter_table_widths(lines)
        for row, (text, prefix) in enumerate(zip(lines, self.iter_prefixes())):
            if len(current) >= capacity:
                flush()
            row_pages.append(len(pages) + 1)
            para = self.paragraphs[row]
            if para.kind == "table":
                widths = next(table_widths)
                cells = text.split("\t")
                text = "   ".join(cell.ljust(widths[col]) for col, cell in enumerate(cells))
            for part_index, part in enumerate(text.split("\f")):
                if part_index:
                    flush()
                lines = textwrap.wrap(part.expandtabs(4), max(1, width - len(prefix)),
                                      replace_whitespace=False, drop_whitespace=True) or [""]
                for number, line in enumerate(lines):
                    value = (prefix if number == 0 else " " * len(prefix)) + line
                    if para.align == "center":
                        value = value.center(width)
                    elif para.align == "right":
                        value = value.rjust(width)
                    elif para.align == "justify" and number < len(lines) - 1:
                        words = value.split()
                        if len(words) > 1:
                            spaces, extra = divmod(width - sum(map(len, words)), len(words) - 1)
                            value = "".join(w + (" " * (spaces + (i < extra)) if i < len(words)-1 else "")
                                            for i, w in enumerate(words))
                    if len(current) >= capacity:
                        flush()
                    current.append(" " * page.left + value)
                    if para.spacing == 2 and len(current) < capacity:
                        current.append("")
        if current or not pages:
            flush()
        if self.notes:
            for line in ["", "Notes"] + [f"[{n}] {note}" for n, note in enumerate(self.notes, 1)]:
                for wrapped in textwrap.wrap(line, width) or [""]:
                    if len(pages[-1]) >= capacity:
                        pages.append([])
                    pages[-1].append(" " * page.left + wrapped)
        rendered = []
        for index, lines in enumerate(pages, 1):
            head = page.header.replace("{page}", str(index)).replace("{pages}", str(len(pages)))
            foot = page.footer.replace("{page}", str(index)).replace("{pages}", str(len(pages)))
            result = [""] * page.top
            if page.header:
                result.append(" " * page.left + head[:width])
            result.extend(lines)
            while len(result) < page.height - page.bottom - int(bool(foot) or page.numbers):
                result.append("")
            if foot or page.numbers:
                result.append(" " * page.left + (foot or f"— {index} —").center(width))
            result.extend([""] * page.bottom)
            rendered.append("\n".join(result))
        return rendered, row_pages

    def clone(self):
        result = RichDocument()
        result._restore((self.state(), self.cursor))
        return result

    def merge(self, records):
        """Substitute {{field}} CSV merge fields, retaining style on inserted text."""
        matches = list(re.finditer(r"\{\{\s*([^{}]+?)\s*\}\}", self.text))
        fields = {match[1] for match in matches}
        result = []
        for record in records:
            missing = fields - record.keys()
            if missing:
                raise ValueError("Missing CSV columns: " + ", ".join(sorted(missing)))
            doc = self.clone()
            for match in reversed(matches):
                doc.replace(*match.span(), record[match[1]], record=False)
            doc._saved = None
            result.append(doc)
        return result

    def to_dict(self):
        runs, start = [], 0
        for style, group in groupby(self.styles):
            end = start + sum(1 for _ in group)
            runs.append({"start": start, "end": end, "style": asdict(style)})
            start = end
        # Keep the original on-disk identifier so older editors can read saves.
        return {"format": "termword", "version": 2, "text": self.text, "runs": runs,
                "paragraphs": [asdict(p) for p in self.paragraphs], "page": asdict(self.page),
                "title": self.title, "author": self.author, "notes": self.notes.copy(),
                "comments": self.comments.copy(), "bookmarks": self.bookmarks.copy(),
                "objects": [asdict(item) for item in self.objects]}

    @classmethod
    def from_dict(cls, data):
        if (not isinstance(data, dict) or data.get("format") != "termword"
                or type(data.get("version")) is not int or data["version"] not in (1, 2)):
            raise ValueError("This is not a supported SuperWrite document (versions 1 and 2).")
        if not isinstance(data.get("text"), str):
            raise ValueError("Document text must be a string.")
        doc = cls(data["text"])
        if doc.text != data["text"]:
            raise ValueError("Native documents must use LF newlines.")
        expected = 0
        for run in data["runs"]:
            start, end = run["start"], run["end"]
            if type(start) is not int or type(end) is not int or start != expected or not start < end <= len(doc.text):
                raise ValueError("Invalid text style ranges.")
            style = TextStyle(**run["style"])
            style.validate()
            doc.styles[start:end] = [style] * (end - start)
            expected = end
        if expected != len(doc.text):
            raise ValueError("Incomplete text styles.")
        doc.paragraphs = [Paragraph(**p) for p in data["paragraphs"]]
        if len(doc.paragraphs) != doc.text.count("\n") + 1:
            raise ValueError("Invalid paragraph count.")
        for para in doc.paragraphs:
            para.validate()
        doc.page = Page(**data["page"])
        doc.page.validate()
        for name in ("title", "author"):
            value = data.get(name, "")
            if not isinstance(value, str):
                raise ValueError("Invalid document metadata.")
            setattr(doc, name, value)
        for name in ("notes", "comments"):
            value = data.get(name, [])
            if not isinstance(value, list) or any(not isinstance(s, str) for s in value):
                raise ValueError("Invalid notes or comments.")
            setattr(doc, name, value.copy())
        bookmarks = data.get("bookmarks", {})
        if not isinstance(bookmarks, dict) or any(not isinstance(k, str) or type(v) is not int
                or not 0 <= v <= len(doc.text) for k, v in bookmarks.items()):
            raise ValueError("Invalid bookmarks.")
        doc.bookmarks = bookmarks.copy()
        objects = data.get("objects", [])
        if not isinstance(objects, list) or len(objects) > 500:
            raise ValueError("Invalid document objects (maximum 500).")
        doc.objects = [DocumentObject(**item) for item in objects]
        for item in doc.objects:
            item.validate(len(doc.text))
        doc.mark_saved()
        return doc
