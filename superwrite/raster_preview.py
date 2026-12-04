"""Draw print pages, including the original embedded pictures."""
from __future__ import annotations

import math
import textwrap
from bisect import bisect_right
from collections.abc import Callable

from true_render import Raster, Scene

from .model import RichDocument
from .objects import CONTINUATION, RASTER_COLUMNS, RASTER_UNIT, compose, decode_image
from .system_fonts import system_font_face

CELL, LINE = RASTER_COLUMNS*RASTER_UNIT, 13
PAPER, INK, RULE = "#f9f6eb", "#233643", "#597884"


class DocumentPages:
    def __init__(self, doc: RichDocument):
        self.doc = doc
        self.layout = compose(doc, track_text=True, raster=True)
        self.row_starts = sorted(self.layout.row_heights)
        page = doc.page
        self.width = page.width-page.left-page.right
        self.top = page.top+int(bool(page.header))
        self.capacity = page.height-self.top-page.bottom-int(bool(page.footer) or page.numbers)
        self.notes = []
        if doc.notes:
            self.notes = ["", "Notes"]
            for index, note in enumerate(doc.notes, 1):
                self.notes.extend(textwrap.wrap(f"[{index}] {note}", self.width) or [""])
        self.count = max(1, math.ceil((len(self.layout.lines)+len(self.notes))/self.capacity))

    def scene(self, index: int, cursor: int, selected_object: int | None,
              select: Callable[[int, int | None], None], selection: tuple[int, int] | None = None) -> Scene:
        page = self.doc.page
        left, top = page.left*CELL, self.top*LINE
        start, end = index*self.capacity, (index+1)*self.capacity
        width = self.width*CELL
        cursor_row, cursor_column = self.layout.cursor_positions[cursor]
        caret_height = self.layout.row_heights.get(cursor_row, 1)*LINE
        focus = None
        if start <= cursor_row < end:
            focus = (left+cursor_column*RASTER_UNIT, top+(cursor_row-start)*LINE+caret_height/2)
        selected = next((bound for bound in self.layout.bounds if bound[0] == selected_object), None)
        if selected is not None:
            _, x, y, w, h = selected
            fragment_top, fragment_bottom = max(start, y), min(end, y+h)
            focus = ((left+(x+w/2)*RASTER_UNIT, top+((fragment_top+fragment_bottom)/2-start)*LINE)
                     if fragment_top < fragment_bottom else None)

        objects = self.layout.bounds

        def hit(x: float, y: float):
            if not top <= y < top+self.capacity*LINE:
                return
            column = max(0, min(self.width*RASTER_COLUMNS, math.floor((x-left)/RASTER_UNIT)))
            row = start+math.floor((y-top)/LINE)
            line_index = bisect_right(self.row_starts, row)-1
            line = self.row_starts[line_index] if line_index >= 0 else row
            if row >= line+self.layout.row_heights.get(line, 1):
                line = row
            source = self.layout.source_cell(column, line)
            text_hit = source is not None and not self.doc.text[source].isspace()
            item = next((n for n, bx, by, w, h in reversed(objects)
                         if bx <= column < bx+w and by <= row < by+h
                         and (self.doc.objects[n].flow != "behind" or not text_hit)), None)
            select(self.layout.source_at(column, line), item)

        def label(value: str) -> str:
            return value.replace("{page}", str(index+1)).replace("{pages}", str(self.count))[:self.width]

        def paint(canvas: Raster):
            if page.header:
                canvas.text(left, page.top*LINE, label(page.header), 10, RULE, mono=True)
            if page.footer or page.numbers:
                footer = label(page.footer or "— {page} —")
                canvas.text(left + max(0, self.width-len(footer))*CELL/2,
                            (page.height-page.bottom-1)*LINE, footer, 10, RULE, mono=True)
            canvas.layer((left, top, left+width, top+self.capacity*LINE), paint_body)

        def draw_objects(canvas: Raster, behind: bool):
            for item_index, x, y, w, h in objects:
                item = self.doc.objects[item_index]
                if (item.flow == "behind") != behind or y+h <= start or y >= end:
                    continue
                bx, by = left+x*RASTER_UNIT, top+(y-start)*LINE
                right, bottom = bx+w*RASTER_UNIT, by+h*LINE
                columns = w//RASTER_COLUMNS
                vx, vy, vr, vb = canvas.visible
                if right <= vx or bottom <= vy or bx >= vr or by >= vb:
                    continue
                border = item.border != "none"
                canvas.rect((bx, by, right, bottom), "#e7eff0", outline=RULE if border else None, stroke=1.3)
                inset = 3 if border else 0
                if item.border == "double":
                    canvas.rect((bx+2.5, by+2.5, right-2.5, bottom-2.5), "#e7eff0", outline=RULE)
                    inset = 5
                if item.kind == "image":
                    canvas.picture((bx+inset, by+inset, right-inset, bottom-inset), decode_image(item.image))
                else:
                    lines = [line for part in item.text.split("\n")
                             for line in (textwrap.wrap(part.expandtabs(4), max(1, columns-2)) or [""])]
                    for n, line in enumerate(lines[:max(1, h-1)]):
                        canvas.text(bx+CELL, by+4+n*LINE, line, 11, INK, mono=True)

        def paint_body(canvas: Raster):
            draw_objects(canvas, True)
            vx, y, vr, bottom = canvas.visible
            first = max(start, start+math.floor((y-top)/LINE))
            preceding = bisect_right(self.row_starts, first)-1
            if preceding >= 0:
                row = self.row_starts[preceding]
                if start <= row and row+self.layout.row_heights[row] > first:
                    first = row
            last = min(end, start+math.ceil((bottom-top)/LINE))
            for row in range(first, last):
                line_top = top+(row-start)*LINE
                if row >= len(self.layout.lines):
                    note = row-len(self.layout.lines)
                    if note < len(self.notes):
                        canvas.text(left, line_top, self.notes[note], 11, INK, mono=True)
                    continue
                runs = self.layout.raster_rows.get(row)
                if not runs:
                    continue
                height = self.layout.row_heights[row]*LINE
                baseline = line_top+height*0.79
                if selection is not None:
                    first_source, last_source = selection
                    for begin, finish, source in self.layout.source_spans.get(row, ()):
                        if first_source <= source < last_source:
                            canvas.rect((left+begin*RASTER_UNIT, line_top, left+finish*RASTER_UNIT, line_top+height), "#c5e5de")
                for column, value, style in runs:
                    attributes, _, family = style.partition("\t")
                    flags = attributes.split()
                    color = next((item for item in flags if item.startswith("#")), INK)
                    size = next((int(item[2:]) for item in flags if item.startswith("pt")), 12)
                    bold, italic = "bold" in flags, "italic" in flags
                    face = system_font_face(family, bold, italic)
                    x = left + column*RASTER_UNIT
                    for offset, char in enumerate(value):
                        if char != CONTINUATION and not char.isspace():
                            gx = x+offset*RASTER_UNIT
                            if gx < vr+size and gx+2*size > vx:
                                canvas.text(gx, baseline, char, size, color, bold=bold,
                                            italic=italic, mono=True, anchor="ls", face=face)
                    if value.strip():
                        for mark, offset in (("underline", .12), ("strike", -.28)):
                            if mark in flags:
                                rule_y = baseline+offset*size
                                canvas.rect((x, rule_y, x+len(value)*RASTER_UNIT, rule_y+max(1, size/14)), color)
            draw_objects(canvas, False)
            if selected is not None:
                _, x, y, w, h = selected
                bx, by = left+x*RASTER_UNIT, top+(y-start)*LINE
                canvas.rect((bx, by, bx+w*RASTER_UNIT, by+h*LINE), None, outline="#287c70", stroke=2)
            elif start <= cursor_row < end:
                x = min(left+width-canvas.pixel, left+cursor_column*RASTER_UNIT)
                y = top+(cursor_row-start)*LINE
                canvas.rect((x, y, x+max(1.5, canvas.pixel), y+caret_height), "#287c70")

        return Scene(page.width*CELL, page.height*LINE, paint, PAPER, focus, hit)
