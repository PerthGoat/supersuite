"""Embedded document objects and a shared fixed-cell text-flow compositor."""
from __future__ import annotations

import base64
import bisect
import binascii
import copy
import io
import re
import textwrap
from dataclasses import dataclass, field, replace
from functools import lru_cache
from html import escape
from itertools import groupby
from pathlib import Path
from typing import TYPE_CHECKING, cast

from PIL import Image, ImageOps
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.utils import get_cwidth

from true_render import FontFace, font

from .system_fonts import system_font_face

if TYPE_CHECKING:
    from .model import RichDocument


FLOWS = ("square", "left", "right", "top-bottom", "behind", "in-front")
BORDERS = ("single", "double", "none")


@dataclass(frozen=True)
class DocumentObject:
    kind: str = "textbox"
    name: str = "Textbox"
    anchor: int = 0
    x: int = 0
    y: int = 0
    width: int = 24
    height: int = 6
    flow: str = "square"
    border: str = "single"
    text: str = ""
    image: str = ""  # Normalized PNG, embedded rather than linked to a local file.

    def validate(self, text_length: int):
        if self.kind not in ("textbox", "image") or self.flow not in FLOWS or self.border not in BORDERS:
            raise ValueError("Invalid object kind, text flow or border.")
        if any(type(v) is not int for v in (self.anchor, self.x, self.y, self.width, self.height)):
            raise ValueError("Object position and size must be integers.")
        if not 0 <= self.anchor <= text_length or not 0 <= self.x < 200 or not 0 <= self.y <= 500:
            raise ValueError("Object position is outside the document limits.")
        if not 4 <= self.width <= 200 or not 3 <= self.height <= 100:
            raise ValueError("Object width must be 4–200 and height 3–100 cells.")
        if any(not isinstance(v, str) for v in (self.name, self.text, self.image)):
            raise ValueError("Object name, text and image must be strings.")
        if any(ord(c) < 32 for c in self.name) or any(ord(c) < 32 and c not in "\n\t" for c in self.text):
            raise ValueError("Object text must not contain terminal control characters.")
        if self.kind == "image":
            decode_image(self.image)


# Keep only a few decoded originals. A single RGBA image can occupy 16 MiB.
@lru_cache(maxsize=4)
def decode_image(encoded: str) -> Image.Image:
    if len(encoded) > 12_000_000:
        raise ValueError("Embedded image is too large (maximum 9 MB).")
    try:
        raw = base64.b64decode(encoded, validate=True)
        with Image.open(io.BytesIO(raw)) as image:
            if image.width * image.height > 4_194_304:
                raise ValueError("Embedded image exceeds 2048 × 2048 pixels.")
            return image.convert("RGBA")
    except (OSError, binascii.Error, Image.DecompressionBombError) as exc:
        raise ValueError("Invalid embedded image.") from exc


def import_image(path: str | Path) -> tuple[str, tuple[int, int]]:
    """Normalize orientation and embed a bounded, portable image copy."""
    try:
        with Image.open(Path(path).expanduser()) as source:
            image = ImageOps.exif_transpose(source).convert("RGBA")
            original = image.size
            image.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
            stream = io.BytesIO()
            image.save(stream, format="PNG")
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError(f"Could not open image: {exc}") from exc
    encoded = base64.b64encode(stream.getvalue()).decode("ascii")
    decode_image(encoded)
    return encoded, original


# xterm's color cube plus gray ramp. Error diffusion works in RGB channels.
LEVELS = (0, 95, 135, 175, 215, 255)
GRAYS = range(8, 239, 10)
PALETTE = tuple((r, g, b) for r in LEVELS for g in LEVELS for b in LEVELS) + tuple((v, v, v) for v in GRAYS)
NEAREST_LEVEL = tuple(min(LEVELS, key=lambda level: abs(value-level)) for value in range(256))
NEAREST_GRAY = tuple(min(GRAYS, key=lambda gray: abs(total-3*gray)) for total in range(766))


def nearest_color(r: int, g: int, b: int) -> tuple[int, int, int]:
    # The RGB cube separates by channel. The nearest gray is nearest to the mean.
    cr, cg, cb = NEAREST_LEVEL[r], NEAREST_LEVEL[g], NEAREST_LEVEL[b]
    gray = NEAREST_GRAY[r+g+b]
    if (r-gray)**2 + (g-gray)**2 + (b-gray)**2 < (r-cr)**2 + (g-cg)**2 + (b-cb)**2:
        return gray, gray, gray
    return cr, cg, cb


Cell = tuple[str, str]  # character, prompt_toolkit style (also used by HTML export)
IMAGE_BACKGROUND = "#203b50"
RASTER_COLUMNS = 12  # subdivisions of one terminal column
RASTER_UNIT = 0.6  # raster pixels per subdivision, calibrated to 12 pt Courier New
CONTINUATION = "\0"  # remaining width of a scaled glyph


@lru_cache(maxsize=4096)
def raster_advance(char: str, size: int, face: FontFace | None) -> int:
    if face is None:
        return size
    # Measure at a larger size so the layout stays stable when the view zooms.
    measure_size = 120
    glyph = char if char.isprintable() or get_cwidth(char) == 1 else "?"
    advance = font(measure_size, False, False, True, face).getlength(glyph)
    return max(1, round(advance*size/(measure_size*RASTER_UNIT)))


def object_cells(item: DocumentObject) -> tuple[tuple[Cell, ...], ...]:
    # Moving or changing flow must reuse the rendered pixels during a drag.
    if item.kind == "image" and item.border == "none":
        return image_cells(item.image, item.width, item.height)
    return _render_object(replace(item, anchor=0, x=0, y=0, flow="square", name=""))


@dataclass(frozen=True)
class EmbeddedImage:
    data: str
    alt: str
    width: int
    height: int

    def validate(self):
        if not isinstance(self.data, str) or not isinstance(self.alt, str):
            raise ValueError("Invalid embedded image or alternative text.")
        if type(self.width) is not int or type(self.height) is not int or not (
            4 <= self.width <= 200 and 3 <= self.height <= 100
        ):
            raise ValueError("Image width must be 4–200 and height 3–100 terminal cells.")
        decode_image(self.data)

    def fit(self, width: int, height: int) -> tuple[int, int]:
        scale = min(1, width/self.width, height/self.height)
        return max(1, round(self.width*scale)), max(1, round(self.height*scale))

    def terminal_row(self, width: int, height: int, y: int) -> StyleAndTextTuples:
        return [(f"{color} bg:{IMAGE_BACKGROUND} nobold noitalic nounderline nostrike", char)
                for char, color in image_cells(self.data, width, height)[y]]

    def plain_lines(self) -> list[str]:
        return ["".join(char for char, _ in row) for row in image_cells(self.data, self.width, self.height)]

    def html(self) -> str:
        rows = ["".join(f'<span style="color:{color}">{escape("".join(char for char, _ in run))}</span>'
                        for color, run in groupby(row, lambda cell: cell[1]))
                for row in image_cells(self.data, self.width, self.height)]
        label = escape(self.alt or "Embedded image", quote=True)
        content = "\n".join(rows)
        return (f'<pre role="img" aria-label="{label}" style="background:{IMAGE_BACKGROUND};'
                'color:#ffffff;font:normal 1em/1.15 monospace;white-space:pre;'
                f'width:fit-content;max-width:100%;overflow:auto;text-align:left">{content}</pre>')


def image_height(width: int, source_width: int, source_height: int) -> int:
    if not 4 <= width <= 200:
        raise ValueError("Image width must be 4–200 terminal columns.")
    # Most terminal cells are about twice as tall as they are wide.
    return max(3, min(100, round(width*source_height/source_width/2)))


@lru_cache(maxsize=16)
def image_cells(data: str, width: int, height: int) -> tuple[tuple[Cell, ...], ...]:
    source = decode_image(data)
    background = Image.new("RGBA", source.size, IMAGE_BACKGROUND)
    background.alpha_composite(source)
    resized = background.convert("RGB").resize((width, height), Image.Resampling.LANCZOS)
    pixels = [cast(tuple[int, int, int], resized.getpixel((x, y))) for y in range(height) for x in range(width)]
    values = [[float(c) for c in rgb] for rgb in pixels]
    cells: list[list[Cell]] = [[(" ", "") for _ in range(width)] for _ in range(height)]
    ramp = " .:-=+*#%@"
    for y in range(height):
        direction = 1 if y % 2 == 0 else -1
        for x in (range(width) if direction == 1 else range(width-1, -1, -1)):
            index = y*width+x
            rgb = tuple(max(0, min(255, round(c))) for c in values[index])
            color = nearest_color(*rgb)
            luminance = .2126*pixels[index][0] + .7152*pixels[index][1] + .0722*pixels[index][2]
            char = ramp[min(len(ramp)-1, round(luminance / 255 * (len(ramp)-1)))]
            cells[y][x] = char, "#%02x%02x%02x" % color
            error = [values[index][c]-color[c] for c in range(3)]
            for dx, dy, weight in ((direction, 0, 7/16), (-direction, 1, 3/16), (0, 1, 5/16), (direction, 1, 1/16)):
                nx, ny = x+dx, y+dy
                if 0 <= nx < width and ny < height:
                    for c in range(3):
                        values[ny*width+nx][c] += error[c]*weight
    return tuple(tuple(row) for row in cells)


@lru_cache(maxsize=16)
def _render_object(item: DocumentObject) -> tuple[tuple[Cell, ...], ...]:
    inset = int(item.border != "none")
    width, height = item.width - 2*inset, item.height - 2*inset
    cells: list[list[Cell]] = [[(" ", "") for _ in range(item.width)] for _ in range(item.height)]
    if item.kind == "image":
        for y, row in enumerate(image_cells(item.image, width, height), inset):
            cells[y][inset:inset+width] = row
    else:
        lines = []
        # Terminal-wide glyphs are represented by one '?' to retain cell geometry.
        value = "".join(c if get_cwidth(c) == 1 or c in "\n\t" else "?" for c in item.text)
        for part in value.expandtabs(4).split("\n"):
            lines.extend(textwrap.wrap(part, width, replace_whitespace=False) or [""])
        for y, line in enumerate(lines[:height]):
            for x, char in enumerate(line[:width]):
                cells[y+inset][x+inset] = (char, "")
    if inset:
        tl, tr, bl, br, h, v = ("┌", "┐", "└", "┘", "─", "│") if item.border == "single" else ("╔", "╗", "╚", "╝", "═", "║")
        cells[0] = [(tl, "")] + [(h, "")] * (item.width-2) + [(tr, "")]
        cells[-1] = [(bl, "")] + [(h, "")] * (item.width-2) + [(br, "")]
        for y in range(1, item.height-1):
            cells[y][0], cells[y][-1] = (v, ""), (v, "")
    return tuple(tuple(row) for row in cells)


@dataclass
class ObjectLayout:
    lines: list[list[Cell]]
    bounds: list[tuple[int, int, int, int, int]]  # object index, x, y, width, height
    row_lines: list[int]
    cursor_positions: list[tuple[int, int]]
    text_cells: dict[int, dict[int, int]] = field(repr=False)
    row_heights: dict[int, int] = field(default_factory=dict, repr=False)
    source_spans: dict[int, list[tuple[int, int, int]]] = field(default_factory=dict, repr=False)
    raster_rows: dict[int, list[tuple[int, str, str]]] = field(default_factory=dict, repr=False)

    def plain_lines(self) -> list[str]:
        return ["".join(c[0] for c in row).rstrip() for row in self.lines]

    def source_cell(self, x: int, y: int) -> int | None:
        spans = self.source_spans.get(y)
        if spans:
            i = bisect.bisect_right(spans, x, key=lambda span: span[0])-1
            if i >= 0 and x < spans[i][1]:
                return spans[i][2]
        return self.text_cells.get(y, {}).get(x)

    def source_at(self, x: int, y: int) -> int:
        """Find the source character or the nearest insertion point."""
        if not self.cursor_positions:
            return 0
        source = self.source_cell(x, y)
        if source is not None:
            return source
        positions = self.cursor_positions
        first = bisect.bisect_left(positions, (y, -1))
        last = bisect.bisect_left(positions, (y+1, -1))
        if first == last:
            if first == len(positions) or (first and y-positions[first-1][0] < positions[first][0]-y):
                return first-1
            return first
        after = bisect.bisect_left(positions, (y, x), first, last)
        if after == first or (after < last and positions[after][1]-x < x-positions[after-1][1]):
            return after
        return after-1


def moved_position(doc, index: int, item: DocumentObject, x: int, top: int, row_lines: list[int]) -> dict[str, int]:
    """Reanchor a drag across paragraphs while keeping its visual destination."""
    top = max(0, top)
    row = max(0, bisect.bisect_right(row_lines, top)-1)
    starts, offset = [], 0
    for text in doc.text.split("\n"):
        starts.append(offset)
        offset += len(text)+1
    shadow = copy.copy(doc)
    shadow.objects = list(doc.objects)
    while True:
        anchor = item.anchor if doc.row_at(item.anchor) == row else starts[row]
        shadow.objects[index] = replace(item, anchor=anchor, x=x, y=0)
        row_top = compose(shadow).row_lines[row]
        if row_top <= top or row == 0:
            return dict(anchor=anchor, x=x, y=max(0, min(500, top-row_top)))
        row -= 1


def compose(doc: RichDocument, *, track_text: bool = False, raster: bool = False) -> ObjectLayout:
    """Reflow paragraphs around anchored objects, then paint them in z order.

    Anchors follow edits and offsets are relative to their paragraph's first
    visual line. Raster uses finer horizontal units to measure glyph advances.
    """
    units = RASTER_COLUMNS if raster else 1
    width = (doc.page.width-doc.page.left-doc.page.right)*units
    capacity = max(1, doc.page.height-doc.page.top-doc.page.bottom-int(bool(doc.page.header))
                   -int(bool(doc.page.footer) or doc.page.numbers))
    lines: list[list[Cell]] = []
    bounds: list[tuple[int, int, int, int, int]] = []
    row_lines: list[int] = []
    positions: dict[int, tuple[int, int]] = {}
    text_cells: dict[int, dict[int, int]] = {}
    row_heights: dict[int, int] = {}
    source_spans: dict[int, list[tuple[int, int, int]]] = {}
    raster_rows: dict[int, list[tuple[int, str, str]]] = {}
    anchors: dict[int, list[tuple[int, DocumentObject]]] = {}
    for index, item in enumerate(doc.objects):
        anchors.setdefault(doc.row_at(item.anchor), []).append((index, item))

    def ensure(y):
        while len(lines) <= y:
            lines.append([] if raster else [(" ", "")] * width)

    def free_spans(y, height):
        if not bounds:
            return [(0, width)]
        free = [True] * width
        for index, x, top, w, h in bounds:
            item = doc.objects[index]
            if y >= top+h or y+height <= top or item.flow in ("behind", "in-front"):
                continue
            left, right = max(0, x-units), min(width, x+w+units)
            if item.flow == "top-bottom":
                left, right = 0, width
            elif item.flow == "left":
                right = width
            elif item.flow == "right":
                left = 0
            free[left:right] = [False] * (right-left)
        spans, start = [], None
        for x, available in enumerate(free + [False]):
            if available and start is None:
                start = x
            elif not available and start is not None:
                spans.append((start, x))
                start = None
        return spans

    def wrap_line(value: str, cursor: int, spans: list[tuple[int, int]]):
        """Choose source slices for one line without splitting a raster glyph."""
        for left, right in spans:
            if cursor == len(value):
                break
            space = value.find(" ", cursor, cursor+width+1)
            word_length = (space if space >= 0 else len(value))-cursor
            if right-left < word_length <= width:
                continue
            end = min(cursor+right-left, len(value))
            while raster and end < len(value) and value[end] == CONTINUATION:
                end -= 1
            if end == cursor:
                continue
            following = end
            if end < len(value):
                split = value.rfind(" ", cursor, end+1)
                if split >= cursor:
                    end = following = min(end, split+1)
                    if (cursor < split < len(value)-1
                            and value[split-1] != " " and value[split+1] != " "):
                        end, following = split, split+1
            yield left, right, cursor, end, following
            cursor = following

    def table_advance(char: str, source: int) -> int:
        style = doc.styles[source]
        face = system_font_face(style.font, style.bold, style.italic)
        return min(width, raster_advance(char, style.size, face))

    y, offset = 0, 0
    paragraphs = doc.text.split("\n")
    table_lines = paragraphs
    if raster and any(para.kind == "table" for para in doc.paragraphs):
        # Measure the same tab-separated columns in raster units.
        table_lines = []
        start = 0
        for text, para in zip(paragraphs, doc.paragraphs):
            table_lines.append("".join("\t" if char == "\t" else "x"*table_advance(char, start+i)
                                       for i, char in enumerate(text)) if para.kind == "table" else "")
            start += len(text)+1
    table_widths = doc.iter_table_widths(table_lines)
    for row, (text, prefix) in enumerate(zip(paragraphs, doc.iter_prefixes())):
        original_length = len(text)
        row_lines.append(y)
        for index, item in anchors.get(row, []):
            w = min(width, item.width*units)
            x = min(item.x*units, width-w)
            bounds.append((index, x, y+item.y, w, item.height))
        para = doc.paragraphs[row]
        sources: list[int | None] = list(range(offset, offset+original_length))
        if para.kind == "table":
            widths = next(table_widths)
            cells = text.split("\t")
            padded, sources = [], []
            start = offset
            for col, cell in enumerate(cells):
                end = start+len(cell)
                has_tab = col+1 < len(cells)
                advance = sum(table_advance(char, start+i) for i, char in enumerate(cell)) if raster else len(cell)
                gap = widths[col]-advance+(3*units if has_tab else 0)
                padded.append(cell + " "*gap)
                sources.extend(range(start, end))
                sources.extend([end if has_tab else None]*gap)
                start = end+1
            text = "".join(padded)
        part_start = 0
        for part_number, part in enumerate(text.split("\f")):
            if part_number:
                y = ((y-1)//capacity+1)*capacity
            pieces = ["".join(c+CONTINUATION*(units-1) if c != " " else " "*units for c in prefix)]
            value_styles = [""] * (len(prefix)*units)
            value_sizes = bytearray([12]) * (len(prefix)*units) if raster else bytearray()
            value_sources: list[int | None] = [None] * (len(prefix)*units) if track_text else []
            column = 0
            heading = para.kind.startswith("heading")
            for index, char in enumerate(part):
                source = sources[part_start+index]
                token = "bold" if heading else ""
                size = 12
                face = None
                table_padding = (raster and para.kind == "table"
                                 and (source is None or doc.text[source] == "\t"))
                if (para.kind != "table" or raster) and source is not None and not table_padding:
                    style = doc.styles[source]
                    token = " ".join([style.color] + [key for key in ("bold", "italic", "underline", "strike") if getattr(style, key)] + [token]).strip()
                    if raster:
                        size = style.size
                        face = system_font_face(style.font, style.bold or heading, style.italic)
                        token = f"{token} pt{size}".strip() + "\t" + style.font
                expanded = (" " * (4-column % 4) if char == "\t" else
                            char if (raster and char.isprintable()) or get_cwidth(char) == 1 else "?")
                column += len(expanded)
                if raster:
                    if not table_padding:
                        advance = min(width, raster_advance(expanded[0], size, face))
                        expanded = (" "*(advance*len(expanded)) if expanded.isspace() and expanded != "\u00a0"
                                    else expanded+CONTINUATION*(advance-1))
                    value_sizes.extend(bytes([size])*len(expanded))
                pieces.append(expanded)
                value_styles.extend([token] * len(expanded))
                if track_text:
                    value_sources.extend([source] * len(expanded))
            part_end = sources[part_start+len(part)] if part_start+len(part) < len(text) else offset+original_length
            part_start += len(part)+1
            value = "".join(pieces)
            cursor = 0
            first = True
            end_position = None
            while cursor < len(value) or first:
                first = False
                ensure(y)
                spans = free_spans(y, 1)
                if not spans:
                    y += 1
                    first = True
                    continue
                extent = 1
                chunks = list(wrap_line(value, cursor, spans))
                if raster:
                    while chunks:
                        required = max(max(value_sizes[start:end], default=12) for _, _, start, end, _ in chunks)
                        required = min(capacity, (required+RASTER_COLUMNS-1)//RASTER_COLUMNS)
                        if extent >= required:
                            break
                        extent = required
                        spans = free_spans(y, extent)
                        chunks = list(wrap_line(value, cursor, spans))
                    if y%capacity+extent > capacity:
                        y += capacity-y%capacity
                        first = True
                        continue
                    if cursor < len(value) and not chunks:
                        y += 1
                        continue
                    row_heights[y] = extent
                    ensure(y+extent-1)
                if end_position is None and spans:
                    left, right = spans[0]
                    x = (left+right)//2 if para.align == "center" else right if para.align == "right" else left
                    end_position = (y, x)
                for left, right, cursor, end, next_cursor in chunks:
                    chunk = value[cursor:end]
                    chunk_styles = value_styles[cursor:end]
                    chunk_sources = value_sources[cursor:end]
                    cursor = next_cursor
                    gap = right-left-len(chunk)
                    if para.align == "center":
                        left += gap//2
                    elif para.align == "right":
                        left += gap
                    elif (para.align == "justify" and cursor < len(value) and " " in chunk
                          and len(words := list(re.finditer(r"\S+", chunk))) > 1):
                        spaces, extra = divmod(right-left-sum(len(word[0]) for word in words), len(words)-1)
                        chars, styles, indexes = [], [], []
                        for i, word in enumerate(words):
                            start, end = word.span()
                            chars.append(word[0])
                            styles.extend(chunk_styles[start:end])
                            indexes.extend(chunk_sources[start:end])
                            if i+1 < len(words):
                                count = spaces+(i<extra)
                                chars.append(" "*count)
                                styles.extend([chunk_styles[end]]*count)
                                if track_text:
                                    next_word = words[i+1].start()
                                    indexes.extend(chunk_sources[min(end+j, next_word-1)] for j in range(count))
                        chunk, chunk_styles, chunk_sources = "".join(chars), styles, indexes
                    if raster:
                        # Keep one string per style run instead of a tuple per raster column.
                        runs = raster_rows.setdefault(y, [])
                        offset_in_chunk = 0
                        for style, slots in groupby(chunk_styles):
                            finish = offset_in_chunk+sum(1 for _ in slots)
                            runs.append((left+offset_in_chunk, chunk[offset_in_chunk:finish], style))
                            offset_in_chunk = finish
                        x = left
                        for source, slots in groupby(chunk_sources):
                            finish = x+len(list(slots))
                            if source is not None:
                                positions.setdefault(source, (y, x))
                                source_spans.setdefault(y, []).append((x, finish, source))
                                end_position = (y, finish)
                            x = finish
                    else:
                        for x, char in enumerate(chunk, left):
                            if x < width:
                                lines[y][x] = (char, chunk_styles[x-left])
                                if track_text and (source := chunk_sources[x-left]) is not None:
                                    positions.setdefault(source, (y, x))
                                    text_cells.setdefault(y, {})[x] = source
                                    end_position = (y, x+1)
                    if not part and chunk:
                        end_position = (y, left+len(chunk))
                    for source in value_sources[end:cursor]:
                        if source is not None:
                            positions.setdefault(source, (y, left+len(chunk)))
                y += extent*para.spacing
            if track_text and part_end is not None and end_position is not None:
                positions[part_end] = end_position
        offset += original_length+1
    bounds.sort(key=lambda bound: (doc.objects[bound[0]].flow != "behind", bound[0]))
    # Behind objects leave body text visible; other objects cover their rectangle.
    body_rows: dict[int, str] = {}
    for index, x, top, w, h in bounds:
        ensure(top+h-1)
        if raster:
            continue
        item = doc.objects[index]
        for dy, row_cells in enumerate(object_cells(item)):
            y = top+dy
            body = None
            if item.flow == "behind":
                body = body_rows.get(y)
                if body is None:
                    body = body_rows[y] = "".join(char for char, _ in lines[y])
            sources_on_row = text_cells.get(y)
            for dx, cell in enumerate(row_cells[:w]):
                if body is None or body[x+dx] == " ":
                    lines[y][x+dx] = cell
                    if sources_on_row is not None:
                        sources_on_row.pop(x+dx, None)
    cursor_positions = []
    if track_text:
        previous = (0, 0)
        for index in range(len(doc.text)+1):
            previous = max(previous, positions.get(index, previous))
            cursor_positions.append(previous)
    return ObjectLayout(lines, bounds, row_lines, cursor_positions, text_cells, row_heights, source_spans, raster_rows)
