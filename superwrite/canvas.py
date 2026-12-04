"""Editable document surface for text flowed around embedded objects."""
from __future__ import annotations

from bisect import bisect_left
from copy import copy
from dataclasses import dataclass, replace
from time import monotonic
from typing import TYPE_CHECKING
from weakref import ref

from prompt_toolkit.buffer import Buffer
from prompt_toolkit.data_structures import Point
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.layout.controls import BufferControl, UIContent
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType

from .model import RichDocument
from .objects import DocumentObject, ObjectLayout, compose, moved_position

if TYPE_CHECKING:
    from .app import SuperWrite


@dataclass
class ObjectDrag:
    doc: RichDocument
    index: int
    start: Point
    original: DocumentObject
    resize: bool
    top: int
    row_lines: list[int]
    preview: DocumentObject


class ObjectCanvas(BufferControl):
    def __init__(self, owner: SuperWrite, buffer: Buffer):
        super().__init__(buffer=buffer)
        self.owner = owner
        self.layout: ObjectLayout | None = None
        self.drag: ObjectDrag | None = None
        self.scroll_y: int | None = None
        self.text_drag = False
        self.last_click: tuple[int, Point, float] | None = None
        self.layout_key = None
        self.cached_layout: ObjectLayout | None = None

    def clear_pointer(self):
        self.drag = None
        self.text_drag = False
        self.last_click = None

    def release_layout(self):
        self.layout = self.cached_layout = self.layout_key = None

    def preview_document(self) -> RichDocument:
        doc = self.owner.doc
        if self.drag and self.drag.preview != self.drag.original:
            doc = copy(doc)
            doc.objects = list(doc.objects)
            doc.objects[self.drag.index] = self.drag.preview
        return doc

    def document_layout(self) -> ObjectLayout:
        doc = self.preview_document()
        key = (doc.text, tuple(doc.styles), tuple(doc.paragraphs), doc.page, tuple(doc.objects))
        if self.cached_layout is None or key != self.layout_key:
            self.cached_layout = compose(doc, track_text=True)
            self.layout_key = key
        return self.cached_layout

    def create_content(self, width: int, height: int, preview_search: bool = False) -> UIContent:
        owner = self.owner
        layout = self.layout = self.document_layout()
        selected = owner.selected_object
        bounds = next((b for b in layout.bounds if b[0] == selected), None)
        start, end = owner.range()
        page_width = owner.doc.page.width-owner.doc.page.left-owner.doc.page.right
        # The Window keeps several UIContent instances for margin rendering.
        # Only the active canvas should keep a full composed document alive.
        layout_ref = ref(layout)

        def get_line(y: int) -> StyleAndTextTuples:
            layout = layout_ref()
            if layout is None:
                return [("class:editor", " "*(page_width+1))]
            row = layout.lines[y] if y < len(layout.lines) else [(" ", "")]*page_width
            sources = layout.text_cells.get(y, {})
            fragments: StyleAndTextTuples = []
            for x, (char, style) in enumerate(row):
                source = sources.get(x, -1)
                style = "class:editor " + style
                if bounds:
                    _, bx, by, bw, bh = bounds
                    if bx <= x < bx+bw and by <= y < by+bh and (x in (bx, bx+bw-1) or y in (by, by+bh-1)):
                        style = "class:object-selected"
                        if x == bx+bw-1 and y == by+bh-1:
                            char = "◆"
                elif start <= source < end:
                    style += " class:selected-text"
                fragments.append((style, char))
            fragments.append(("class:editor", " "))
            return fragments

        y, x = layout.cursor_positions[self.buffer.cursor_position]
        if bounds:
            _, x, y, _, box_height = bounds
            y += min(box_height, max(1, height))-1
        show_cursor = bounds is None
        if self.scroll_y is not None:
            top = min(self.scroll_y, max(0, len(layout.lines)-height))
            if bounds or not top <= y < top+height:
                x, y = owner.canvas_window.horizontal_scroll, top
                show_cursor = False
        return UIContent(get_line=get_line, line_count=max(1, height, len(layout.lines)),
                         cursor_position=Point(x=x, y=y), show_cursor=show_cursor)

    def move_visual(self, rows: int):
        layout = self.document_layout()
        positions = layout.cursor_positions
        y, x = positions[self.buffer.cursor_position]
        column = self.buffer.preferred_column
        if column is None:
            column = x
        self.scroll_y = None
        target = min(max(0, y+rows), len(layout.lines)-1)
        index = bisect_left(positions, (target if rows > 0 else target+1, -1))
        index = min(index, len(positions)-1) if rows > 0 else max(0, index-1)
        if (row := positions[index][0]) != y:
            self.buffer.cursor_position = layout.source_at(column, row)
        self.buffer.preferred_column = column

    def mouse_handler(self, mouse_event: MouseEvent):
        if self.layout is None:
            return NotImplemented
        owner = self.owner
        window = owner.canvas_window
        position = mouse_event.position
        x, y = position.x, position.y
        kind, button = mouse_event.event_type, mouse_event.button
        if kind == MouseEventType.MOUSE_DOWN and button == MouseButton.LEFT:
            self.drag = None
            self.text_drag = False
            owner.app.layout.focus(self)
            # A behind-text object leaves visible body characters clickable.
            text_hit = x in self.layout.text_cells.get(y, {})
            hit = next((b for b in reversed(self.layout.bounds)
                        if b[1] <= x < b[1]+b[3] and b[2] <= y < b[2]+b[4]
                        and (owner.doc.objects[b[0]].flow != "behind" or not text_hit
                             or (owner.selected_object == b[0] and (x, y) == (b[1]+b[3]-1, b[2]+b[4]-1)))), None)
            self.buffer.exit_selection()
            if hit:
                index, bx, by, bw, bh = hit
                resize = owner.selected_object == index and (x, y) == (bx+bw-1, by+bh-1)
                owner.selected_object = index
                item = owner.doc.objects[index]
                self.drag = ObjectDrag(owner.doc, index, position, item, resize, by, self.layout.row_lines, item)
                self.scroll_y = window.vertical_scroll
                owner.notify("Drag to move • ◆ resizes • Enter or double-click edits")
            else:
                self.scroll_y = None
                self.last_click = None
                self.text_drag = True
                if owner.selected_object is not None:
                    owner.selected_object = None
                    owner.notify("Text editing • click an object to select it")
                self.buffer.cursor_position = self.layout.source_at(x, y)
        elif self.drag and kind in (MouseEventType.MOUSE_MOVE, MouseEventType.MOUSE_UP):
            drag = self.drag
            if (drag.doc is not owner.doc or owner.current_object() is not drag.original
                    or (kind == MouseEventType.MOUSE_MOVE and button != MouseButton.LEFT)):
                self.clear_pointer()
            else:
                dx, dy = x-drag.start.x, y-drag.start.y
                item = drag.original
                changes = {}
                if dx or dy:
                    width = owner.doc.page.width-owner.doc.page.left-owner.doc.page.right
                    if drag.resize:
                        changes = dict(width=max(4, min(width-item.x, item.width+dx)),
                                       height=max(3, min(100, item.height+dy)))
                    else:
                        changes = moved_position(owner.doc, drag.index, item,
                                                 max(0, min(width-min(item.width, width), item.x+dx)),
                                                 drag.top+dy, drag.row_lines)
                if kind == MouseEventType.MOUSE_UP:
                    moved = drag.preview != item or bool(dx or dy)
                    self.drag = None
                    owner.doc.update_object(drag.index, **changes)
                    if moved:
                        self.last_click = None
                        item = owner.doc.objects[drag.index]
                        owner.notify(f"{item.name} · {item.width}×{item.height} at {item.x},{item.y} · {item.flow}")
                    elif not drag.resize:
                        now = monotonic()
                        last = self.last_click
                        if last and last[:2] == (drag.index, position) and now-last[2] < .35:
                            self.last_click = None
                            owner.start(owner.edit_object)
                        else:
                            self.last_click = (drag.index, position, now)
                else:
                    drag.preview = replace(item, **changes)
        elif self.text_drag and kind in (MouseEventType.MOUSE_MOVE, MouseEventType.MOUSE_UP):
            if kind == MouseEventType.MOUSE_UP or button == MouseButton.LEFT:
                index = self.layout.source_at(x, y)
                if index != self.buffer.cursor_position:
                    if self.buffer.selection_state is None:
                        self.buffer.start_selection()
                    self.buffer.cursor_position = index
            if kind == MouseEventType.MOUSE_UP or button != MouseButton.LEFT:
                self.text_drag = False
        elif kind in (MouseEventType.SCROLL_DOWN, MouseEventType.SCROLL_UP):
            delta = 3 if kind == MouseEventType.SCROLL_DOWN else -3
            height = window.render_info.window_height if window.render_info else 1
            top = max(0, min(window.vertical_scroll+delta, len(self.layout.lines)-height))
            window.vertical_scroll = self.scroll_y = top
        else:
            return NotImplemented
        owner.app.invalidate()
        return None
