"""Render the visible spreadsheet viewport and translate mouse clicks."""
from __future__ import annotations

from collections.abc import Callable

from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.layout.controls import UIContent, UIControl
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType, MouseModifier
from prompt_toolkit.utils import get_cwidth

from terminal_ui import clip_cells

from .formulas import COLUMNS, ROWS, Address, CellError, column_name
from .sheet import DEFAULT_PROPERTIES, CellProperties, Sheet, Value

GUTTER, COLUMN = 6, 16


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
    def __init__(self, sheet: Callable[[], Sheet], select: Callable[[Address, bool], None],
                 move: Callable[[int, int], None]):
        self.sheet = sheet
        self.select = select
        self.move = move
        self.cursor: Address = (0, 0)
        self.anchor: Address | None = None
        self.top = self.left = 0
        self.height = self.columns = 1
        self.column_width = COLUMN
        self.rendered: dict[int, StyleAndTextTuples] = {}

    def is_focusable(self) -> bool:
        return True

    @property
    def bounds(self) -> tuple[int, int, int, int]:
        row, column = self.cursor
        anchor_row, anchor_column = self.anchor or self.cursor
        return min(row, anchor_row), min(column, anchor_column), max(row, anchor_row), max(column, anchor_column)

    def contains(self, address: Address) -> bool:
        top, left, bottom, right = self.bounds
        return top <= address[0] <= bottom and left <= address[1] <= right

    def create_content(self, width: int, height: int) -> UIContent:
        self.height = max(1, height-1)
        self.columns = max(1, (width-GUTTER)//COLUMN)
        self.column_width = max(5, (width-GUTTER)//self.columns)
        row, column = self.cursor
        self.top = min(max(0, self.top, row-self.height+1), row, max(0, ROWS-self.height))
        self.left = min(max(0, self.left, column-self.columns+1), column, max(0, COLUMNS-self.columns))
        self.rendered = {}
        return UIContent(get_line=self.get_line, line_count=min(height, ROWS+1), show_cursor=False)

    def get_line(self, y: int) -> StyleAndTextTuples:
        if y in self.rendered:
            return self.rendered[y]
        row = y-1 + self.top
        selected_row, selected_column = self.cursor
        header = y == 0
        heading = "class:grid-axis-active" if not header and row == selected_row else "class:grid-axis"
        line: StyleAndTextTuples = [(heading, "  #   " if header else f"{row+1:>5} ")]
        sheet = self.sheet()
        for column in range(self.left, min(self.left+self.columns, COLUMNS)):
            if header:
                style = "class:grid-axis-active" if column == selected_column else "class:grid-axis"
                label = column_name(column).center(self.column_width-1)
            else:
                address = row, column
                value = sheet.value(address)
                props = sheet.properties.get(address, DEFAULT_PROPERTIES)
                style = "class:grid-even" if row % 2 == 0 else "class:grid-odd"
                if address == self.cursor:
                    style = "class:grid-active"
                elif self.contains(address):
                    style = "class:grid-selected"
                elif isinstance(value, CellError):
                    style += " class:grid-error"
                style += " " + props.style()
                label = " " + fit(value_text(value, props), self.column_width-3, right=isinstance(value, float))
                label += "▸" if props.note else " "
            line.extend([(style, label), ("class:grid-rule", "│")])
        self.rendered[y] = line
        return line

    def mouse_handler(self, mouse_event: MouseEvent):
        event_type = mouse_event.event_type
        if event_type == MouseEventType.SCROLL_UP:
            self.move(-3, 0)
        elif event_type == MouseEventType.SCROLL_DOWN:
            self.move(3, 0)
        elif event_type == MouseEventType.MOUSE_UP and mouse_event.position.y > 0:
            x, y = mouse_event.position.x, mouse_event.position.y
            row = self.top+y-1
            # prompt_toolkit reports character offsets. Wide glyphs occupy two cells.
            text = "".join(fragment[1] for fragment in self.get_line(y))
            screen_x = get_cwidth(text[:x])
            if screen_x < GUTTER:
                return NotImplemented
            column = self.left + (screen_x-GUTTER)//self.column_width
            if row >= ROWS or column >= min(COLUMNS, self.left+self.columns):
                return NotImplemented
            if mouse_event.button in (MouseButton.LEFT, MouseButton.NONE):
                self.select((row, column), MouseModifier.SHIFT in mouse_event.modifiers)
            else:
                return NotImplemented
        else:
            return NotImplemented
        return None
