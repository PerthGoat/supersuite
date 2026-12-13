"""Render the spreadsheet viewport and handle mouse range selection."""
from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.layout.controls import UIContent, UIControl
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType, MouseModifier
from prompt_toolkit.utils import get_cwidth

from terminal_ui import clip_cells

from .formulas import COLUMNS, ROWS, Address, Bounds, CellError, column_name
from .sheet import DEFAULT_PROPERTIES, CellProperties, Sheet, Value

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


def fit(text: str, width: int, *, right: bool = False) -> str:
    text = clip_cells(text, width)
    padding = " " * (width-get_cwidth(text))
    return padding + text if right else text + padding


class Grid(UIControl):
    def __init__(self, sheet: Callable[[], Sheet], select: Callable[[Address, Address, Axis | None, bool], None],
                 move: Callable[[int, int], None], *, preview_drag: Callable[[Bounds | None], None] | None = None):
        self.sheet = sheet
        self.select = select
        self.move = move
        self.preview_drag = preview_drag
        self.cursor: Address = (0, 0)
        self.anchor: Address | None = None
        self.axis: Axis | None = None
        self.reference: Bounds | None = None
        self.drag_start: tuple[Address, Axis | None] | None = None
        self.drag_bounds: Bounds | None = None
        self.top = self.left = 0
        self.height = self.columns = 1
        self.column_width = COLUMN
        self.rendered: dict[int, StyleAndTextTuples] = {}
        self.visible_rows: list[tuple[int, int]] = []

    def is_focusable(self) -> bool:
        return True

    @property
    def bounds(self) -> Bounds:
        return selection_bounds(self.anchor or self.cursor, self.cursor, self.axis)

    def clear_drag(self):
        self.drag_start = self.drag_bounds = None

    def cancel_drag(self):
        had_preview = self.drag_bounds is not None
        self.clear_drag()
        if had_preview and self.preview_drag is not None:
            self.preview_drag(None)

    def create_content(self, width: int, height: int) -> UIContent:
        self.height = max(1, height-1)
        self.columns = max(1, (width-GUTTER)//COLUMN)
        self.column_width = max(5, (width-GUTTER)//self.columns)
        row, column = self.cursor
        self.top = min(max(0, self.top, row-self.height+1), row, max(0, ROWS-self.height))
        self.left = min(max(0, self.left, column-self.columns+1), column, max(0, COLUMNS-self.columns))
        images = self.sheet().images
        columns = range(self.left, min(self.left+self.columns, COLUMNS))

        def row_height(index: int) -> int:
            if not images or self.height < 2:
                return 1
            return 1 + max((images[index, c].fit(self.column_width-3, self.height-1)[1]
                            for c in columns if (index, c) in images), default=0)

        # Keep the entire selected row on screen, including an attached image.
        remaining = self.height - row_height(row)
        first = row
        while first > self.top:
            remaining -= row_height(first-1)
            if remaining < 0:
                break
            first -= 1
        self.top = first
        self.visible_rows = []
        for index in range(self.top, min(self.top+self.height, ROWS)):
            count = min(row_height(index), self.height-len(self.visible_rows))
            self.visible_rows.extend((index, image_line) for image_line in range(count))
            if len(self.visible_rows) == self.height:
                break
        self.rendered = {}
        return UIContent(get_line=self.get_line, line_count=min(height, 1+len(self.visible_rows)), show_cursor=False)

    def get_line(self, y: int) -> StyleAndTextTuples:
        if y in self.rendered:
            return self.rendered[y]
        selected_row, selected_column = self.cursor
        header = y == 0
        row, image_line = (-1, 0) if header else self.visible_rows[y-1]
        top, left, bottom, right = self.drag_bounds or self.reference or self.bounds
        row_selected = top <= row <= bottom
        row_header_selected = row == selected_row or (row_selected and (top, bottom) != (0, ROWS-1))
        heading = "class:grid-axis-active" if row_header_selected else "class:grid-axis"
        axis = "  #   " if header else f"{row+1:>5} " if image_line == 0 else " " * GUTTER
        line: StyleAndTextTuples = [(heading, axis)]
        sheet = self.sheet()
        for column in range(self.left, min(self.left+self.columns, COLUMNS)):
            column_selected = left <= column <= right
            if header:
                column_header_selected = column == selected_column or (column_selected and (left, right) != (0, COLUMNS-1))
                style = "class:grid-axis-active" if column_header_selected else "class:grid-axis"
                label = column_name(column).center(self.column_width-1)
            else:
                address = row, column
                style = "class:grid-even" if row % 2 == 0 else "class:grid-odd"
                if address == self.cursor:
                    style = "class:grid-active"
                elif row_selected and column_selected:
                    style = "class:grid-selected"
                image = sheet.images.get(address)
                if image_line:
                    label = " " * (self.column_width-1)
                    if image is not None:
                        width, height = image.fit(self.column_width-3, self.height-1)
                        if image_line <= height:
                            line.append((style, " "))
                            line.extend(image.terminal_row(width, height, image_line-1))
                            label = " " * (self.column_width-2-width)
                else:
                    value = sheet.value(address)
                    props = sheet.properties.get(address, DEFAULT_PROPERTIES)
                    if isinstance(value, CellError) and not (row_selected and column_selected or address == self.cursor):
                        style += " class:grid-error"
                    style += " " + props.style()
                    display = "[Image]" if value is None and image is not None else value_text(value, props)
                    label = " " + fit(display, self.column_width-3, right=isinstance(value, float))
                    label += "▸" if props.note else " "
            line.extend([(style, label), ("class:grid-rule", "│")])
        self.rendered[y] = line
        return line

    def hit(self, x: int, y: int) -> tuple[Address, Axis | None] | None:
        if not 0 <= y <= len(self.visible_rows):
            return None
        # prompt_toolkit reports character offsets. Wide glyphs occupy two cells.
        text = "".join(fragment[1] for fragment in self.get_line(y))
        screen_x = get_cwidth(text[:x])
        if screen_x < GUTTER:
            return ((self.visible_rows[y-1][0], self.cursor[1]), "row") if y else None
        column = self.left + (screen_x-GUTTER)//self.column_width
        if column >= min(COLUMNS, self.left+self.columns):
            return None
        return ((self.visible_rows[y-1][0], column), None) if y else ((self.cursor[0], column), "column")

    def mouse_handler(self, mouse_event: MouseEvent):
        kind, button = mouse_event.event_type, mouse_event.button
        if kind in (MouseEventType.SCROLL_UP, MouseEventType.SCROLL_DOWN):
            self.cancel_drag()
            self.move(-3 if kind == MouseEventType.SCROLL_UP else 3, 0)
            return None
        if kind == MouseEventType.MOUSE_MOVE and button != MouseButton.LEFT and self.drag_start:
            self.cancel_drag()
            return None
        if button != MouseButton.LEFT and not (kind == MouseEventType.MOUSE_UP and button == MouseButton.NONE):
            return NotImplemented
        target = self.hit(*mouse_event.position)
        if kind == MouseEventType.MOUSE_DOWN:
            self.cancel_drag()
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
