"""Render the spreadsheet viewport and handle mouse range selection."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.layout.controls import UIContent, UIControl
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType, MouseModifier
from prompt_toolkit.utils import get_cwidth

from terminal_ui import clip_cells

from .formulas import COLUMNS, ROWS, Address, Bounds, CellError, column_name, nearest_cell
from .sheet import DEFAULT_PROPERTIES, MAX_WIDTH, MIN_WIDTH, CellProperties, Sheet, Value

GUTTER, COLUMN = 6, 16
Axis = Literal["row", "column"]


def selection_bounds(first: Address, last: Address, axis: Axis | None = None) -> Bounds:
    top, bottom = sorted((first[0], last[0]))
    left, right = sorted((first[1], last[1]))
    if axis == "row":
        left, right = 0, COLUMNS-1
    if axis == "column":
        top, bottom = 0, ROWS-1
    return top, left, bottom, right


def visible_text(text: str) -> str:
    def display(char: str) -> str:
        if char in "\r\n":
            return " "
        code = ord(char)
        return "�" if code < 32 or 127 <= code < 160 or 0xD800 <= code <= 0xDFFF else char

    return "".join(map(display, text))


def value_text(value: Value, properties: CellProperties = DEFAULT_PROPERTIES) -> str:
    if isinstance(value, CellError):
        return value.value
    if isinstance(value, str):
        return visible_text(value)
    return "" if value is None else properties.format_number(value)


def fit(text: str, width: int, *, right: bool = False, center: bool = False) -> str:
    text = clip_cells(text, width)
    padding = " " * (width-get_cwidth(text))
    if center:
        middle = len(padding)//2
        return padding[:middle] + text + padding[middle:]
    return padding + text if right else text + padding


@dataclass
class Resize:
    column: int
    start_x: int
    initial: int
    width: int


class Grid(UIControl):
    def __init__(self, sheet: Callable[[], Sheet], select: Callable[[Address, Address, Axis | None, bool], None],
                 move: Callable[[int, int], None], *, preview_drag: Callable[[Bounds | None], None] | None = None,
                 resize: Callable[[int, int], None] | None = None,
                 fill: Callable[[Address, Address], None] | None = None,
                 can_fill: Callable[[], bool] = lambda: True,
                 inspect_refs: Callable[[], tuple[Bounds, ...]] = tuple):
        self.sheet = sheet
        self.select = select
        self.move = move
        self.preview_drag = preview_drag
        self.resize = resize
        self.resizing: Resize | None = None
        self.fill = fill
        self.can_fill = can_fill
        self.fill_target: Address | None = None
        self.cursor: Address = (0, 0)
        self.anchor: Address | None = None
        self.axis: Axis | None = None
        self.reference: Bounds | None = None
        self.inspect_refs = inspect_refs
        self.inspections: tuple[Bounds, ...] = ()
        self.drag_start: tuple[Address, Axis | None] | None = None
        self.drag_bounds: Bounds | None = None
        self.top = self.left = 0
        self.height = 1
        self.column_width = COLUMN
        self.widths: dict[int, int] = {}
        self.dividers: dict[int, int] = {}
        self.clipped: int | None = None
        self.trailing = 0
        self.rendered: dict[int, StyleAndTextTuples] = {}
        self.visible_rows: list[tuple[int, int]] = []

    def is_focusable(self) -> bool:
        return True

    @property
    def bounds(self) -> Bounds:
        return selection_bounds(self.anchor or self.cursor, self.cursor, self.axis)

    def clear_drag(self):
        self.drag_start = self.drag_bounds = None
        self.resizing = None
        self.fill_target = None

    @property
    def has_fill_handle(self) -> bool:
        return (self.fill is not None and self.axis is None and self.anchor in (None, self.cursor)
                and self.cursor[1] in self.dividers.values() and self.can_fill()
                and self.sheet().raw(self.cursor).startswith("="))

    def cancel_drag(self):
        had_preview = self.drag_bounds is not None
        self.clear_drag()
        if had_preview and self.preview_drag is not None:
            self.preview_drag(None)

    def layout_columns(self, available: int, current: int, left: int) -> int:
        self.column_width = available // max(1, available//COLUMN)
        sheet = self.sheet()

        def size(c: int) -> int:
            if self.resizing and c == self.resizing.column:
                return min(available, self.resizing.width)
            return min(available, sheet.column(c).width or self.column_width)

        # Scroll just far enough to show the cursor. Keep the divider's origin
        # fixed while dragging, even if the cursor temporarily goes offscreen.
        if not self.resizing:
            left = min(left, current)
            used = size(current)
            start = current
            while start > left and used + size(start-1) <= available:
                start -= 1
                used += size(start)
            left = start
        self.widths = {}
        self.clipped = None
        remaining = available
        for c in range(left, COLUMNS):
            width = size(c)
            if width > remaining:
                if remaining >= MIN_WIDTH:
                    self.clipped = c
                    self.widths[c] = remaining
                    remaining = 0
                break
            self.widths[c] = width
            remaining -= width
        if COLUMNS-1 in self.widths and not self.resizing and self.clipped is None:
            while left and size(left-1) <= remaining:
                left -= 1
                remaining -= size(left)
            self.widths = {c: size(c) for c in range(left, COLUMNS)}
        self.trailing = remaining
        self.dividers = {}
        edge = GUTTER-1
        for c, span in self.widths.items():
            edge += span
            if c != self.clipped:
                self.dividers[edge] = c
        return left

    def layout_rows(self, row: int, top: int) -> int:
        top = min(max(0, top, row-self.height+1), row, max(0, ROWS-self.height))
        images = self.sheet().images

        def row_height(index: int) -> int:
            if not images or self.height < 2:
                return 1
            return 1 + max((images[index, c].fit(width-3, self.height-1)[1]
                            for c, width in self.widths.items() if (index, c) in images), default=0)

        # Keep the entire selected row on screen, including an attached image.
        remaining = self.height - row_height(row)
        first = row
        while first > top:
            remaining -= row_height(first-1)
            if remaining < 0:
                break
            first -= 1
        self.visible_rows = []
        for index in range(first, min(first+self.height, ROWS)):
            count = min(row_height(index), self.height-len(self.visible_rows))
            self.visible_rows.extend((index, image_line) for image_line in range(count))
            if len(self.visible_rows) == self.height:
                break
        return first

    def create_content(self, width: int, height: int) -> UIContent:
        self.height = max(1, height-1)
        available = max(MIN_WIDTH, width-GUTTER)
        row, col = self.cursor
        self.left = self.layout_columns(available, col, self.left)
        self.top = self.layout_rows(row, self.top)
        # Keep the inspection viewport stable while the mouse inserts a new reference.
        if self.drag_start is None and self.resizing is None:
            self.inspections = self.inspect_refs()
        if self.inspections and not self.resizing:
            top, left, bottom, right = self.inspections[0]
            focus_row, focus_col = nearest_cell(self.cursor, self.inspections[0])
            if right < self.left or left > next(reversed(self.widths)):
                self.layout_columns(available, focus_col, self.left)
                self.layout_rows(row, self.top)
            if bottom < self.visible_rows[0][0] or top > self.visible_rows[-1][0]:
                self.layout_rows(focus_row, self.top)
        self.rendered = {}
        return UIContent(get_line=self.get_line, line_count=min(height, 1+len(self.visible_rows)), show_cursor=False)

    def get_line(self, y: int) -> StyleAndTextTuples:
        if y in self.rendered:
            return self.rendered[y]
        selected_row, selected_column = self.cursor
        header = y == 0
        row, image_line = (-1, 0) if header else self.visible_rows[y-1]
        fill_bounds = selection_bounds(self.cursor, self.fill_target) if self.fill_target is not None else None
        top, left, bottom, right = fill_bounds or self.drag_bounds or self.reference or self.bounds
        inspections = self.inspections if not (fill_bounds or self.drag_bounds) else ()
        row_selected = top <= row <= bottom
        row_header_selected = row == selected_row or (row_selected and (top, bottom) != (0, ROWS-1))
        inspecting_row = any(t <= row <= b and (t, b) != (0, ROWS-1) for t, _, b, _ in inspections)
        heading = "class:grid-reference" if inspecting_row else "class:grid-axis-active" if row_header_selected else "class:grid-axis"
        axis = "  #   " if header else f"{row+1:>5} " if image_line == 0 else " " * GUTTER
        line: StyleAndTextTuples = [(heading, axis)]
        sheet = self.sheet()
        for column, span in self.widths.items():
            column_selected = left <= column <= right
            if header:
                column_header_selected = column == selected_column or (column_selected and (left, right) != (0, COLUMNS-1))
                style = "class:grid-axis-active" if column_header_selected else "class:grid-axis"
                if any(l <= column <= r and (l, r) != (0, COLUMNS-1) for _, l, _, r in inspections):
                    style = "class:grid-reference"
                label = column_name(column).center(span-1)
            else:
                address = row, column
                style = "class:grid-even" if row % 2 == 0 else "class:grid-odd"
                referenced = any(t <= row <= b and l <= column <= r for t, l, b, r in inspections)
                if referenced:
                    style = "class:grid-reference"
                elif address == self.cursor:
                    style = "class:grid-active"
                elif row_selected and column_selected:
                    style = "class:grid-fill-preview" if fill_bounds else "class:grid-selected"
                image = sheet.images.get(address)
                if image_line:
                    label = " " * (span-1)
                    if image is not None:
                        width, height = image.fit(span-3, self.height-1)
                        if image_line <= height:
                            line.append((style, " "))
                            line.extend(image.terminal_row(width, height, image_line-1))
                            label = " " * (span-2-width)
                else:
                    value = sheet.value(address)
                    props = sheet.display_properties(address)
                    if isinstance(value, CellError) and not (referenced or row_selected and column_selected or address == self.cursor):
                        style += " class:grid-error"
                    style += " " + props.style()
                    display = "[Image]" if value is None and image is not None else value_text(value, props)
                    alignment = sheet.column(column).align(value)
                    label = " " + fit(display, span-3, right=alignment == "right", center=alignment == "center")
                    label += "▸" if props.note else " "
            line.append((style, label))
            if not header and not image_line and (row, column) == self.cursor and self.has_fill_handle:
                line.append(("class:grid-fill-handle", "■"))
            else:
                rule = "…" if header and column == self.clipped else "│"
                line.append(("class:grid-divider" if header else "class:grid-rule", rule))
        if self.trailing:
            line.append(("class:grid-axis" if header else "", " " * self.trailing))
        self.rendered[y] = line
        return line

    def screen_x(self, x: int, y: int) -> int:
        # prompt_toolkit reports character offsets. Wide glyphs occupy two cells.
        text = "".join(fragment[1] for fragment in self.get_line(y))
        return get_cwidth(text[:x])

    def hit(self, x: int, y: int) -> tuple[Address, Axis | None] | None:
        if not 0 <= y <= len(self.visible_rows):
            return None
        screen_x = self.screen_x(x, y)
        if screen_x < GUTTER:
            return ((self.visible_rows[y-1][0], self.cursor[1]), "row") if y else None
        edge = GUTTER
        for column, span in self.widths.items():
            edge += span
            if screen_x < edge:
                return ((self.visible_rows[y-1][0], column), None) if y else ((self.cursor[0], column), "column")
        return None

    def mouse_handler(self, mouse_event: MouseEvent):
        kind, button = mouse_event.event_type, mouse_event.button
        if kind in (MouseEventType.SCROLL_UP, MouseEventType.SCROLL_DOWN):
            self.cancel_drag()
            self.move(-3 if kind == MouseEventType.SCROLL_UP else 3, 0)
            return None
        if (kind == MouseEventType.MOUSE_MOVE and button != MouseButton.LEFT
                and (self.drag_start or self.resizing or self.fill_target is not None)):
            self.cancel_drag()
            return None
        if button != MouseButton.LEFT and not (kind == MouseEventType.MOUSE_UP and button == MouseButton.NONE):
            return NotImplemented
        x, y = mouse_event.position
        if self.resizing and kind in (MouseEventType.MOUSE_MOVE, MouseEventType.MOUSE_UP):
            drag = self.resizing
            delta = self.screen_x(x, y) - drag.start_x
            drag.width = min(MAX_WIDTH, max(MIN_WIDTH, drag.initial + delta))
            if kind == MouseEventType.MOUSE_UP:
                self.clear_drag()
                if self.resize and drag.initial != drag.width:
                    self.resize(drag.column, drag.width)
            return None
        target = self.hit(x, y)
        if self.fill_target is not None and kind in (MouseEventType.MOUSE_MOVE, MouseEventType.MOUSE_UP):
            source = self.cursor
            end = source
            if target is not None and target[1] is None:
                row, column = target[0]
                if abs(row-source[0]) >= abs(column-source[1]):
                    end = row, source[1]
                else:
                    end = source[0], column
            self.fill_target = end
            if kind == MouseEventType.MOUSE_UP:
                self.clear_drag()
                if end != source and self.fill is not None and self.can_fill():
                    self.fill(source, end)
            return None
        if kind == MouseEventType.MOUSE_DOWN:
            self.cancel_drag()
            if self.resize and y == 0 and x in self.dividers:
                column = self.dividers[x]
                span = self.widths[column]
                self.resizing = Resize(column, x, span, span)
                return None
            if (target == (self.cursor, None) and self.visible_rows[y-1][1] == 0
                    and MouseModifier.SHIFT not in mouse_event.modifiers and self.has_fill_handle
                    and self.dividers.get(self.screen_x(x, y)) == self.cursor[1]):
                self.fill_target = self.cursor
                return None
            self.drag_start = target
            return None
        if kind == MouseEventType.MOUSE_MOVE and self.drag_start:
            first, axis = self.drag_start
            if target is not None and target[1] in (None, axis):
                bounds = selection_bounds(first, target[0], axis)
                if bounds != self.drag_bounds:
                    self.drag_bounds = bounds
                    if self.preview_drag is not None:
                        self.preview_drag(bounds)
            return None
        if kind == MouseEventType.MOUSE_UP:
            start = self.drag_start or target
            if start is not None and target is not None:
                first, axis = start
                last, end_axis = target
                if end_axis in (None, axis):
                    self.clear_drag()
                    extend = MouseModifier.SHIFT in mouse_event.modifiers
                    self.select(first, last, axis, extend)
                    return None
            self.cancel_drag()
            return None
        return NotImplemented
