"""A focusable, scrollable font family dropdown for the Font dialog."""
from __future__ import annotations

from time import monotonic

from prompt_toolkit.application import get_app
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import Dimension, Window
from prompt_toolkit.layout.controls import UIContent, UIControl
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.utils import get_cwidth

from terminal_ui import clip_cells


class FontPicker(UIControl):
    def __init__(self, families: tuple[str, ...], current: str):
        existing = {name.casefold(): name for name in families}
        # Keep an imported document's family available when editing only its size.
        self.document_family = current if current and current.casefold() not in existing else None
        if self.document_family:
            existing[current.casefold()] = current
        self.families = sorted(existing.values(), key=str.casefold) or ["Courier New"]
        self.selected = self.families.index(existing.get(current.casefold(), self.families[0]))
        self.active = self.selected
        self.expanded = False
        self.top = 0
        self.rows = 1
        self.track_columns: list[int] = []
        self.thumb = (0, 0)
        self.drag_offset: int | None = None
        self.prefix = ""
        self.last_key = 0.0
        self.window = Window(self, height=self.height, wrap_lines=False, always_hide_cursor=True)
        self.keys = self.bindings()

    @property
    def value(self) -> str:
        return self.families[self.selected]

    def is_focusable(self) -> bool:
        return True

    def get_key_bindings(self) -> KeyBindings:
        return self.keys

    def height(self) -> Dimension:
        if self.expanded and not get_app().layout.has_focus(self):
            self.expanded = False
        count = 1 + min(8, len(self.families)) if self.expanded else 1
        return Dimension(min=1, preferred=count, max=count)

    def open(self):
        self.expanded = True
        self.active = self.selected
        self.top = max(0, self.active-3)
        self.prefix = ""
        self.drag_offset = None

    def choose(self, index: int):
        self.selected = index
        self.expanded = False

    def toggle(self):
        get_app().layout.focus(self)
        if self.expanded:
            self.expanded = False
        else:
            self.open()

    def move(self, delta: int):
        self.active = min(len(self.families)-1, max(0, self.active+delta))

    def scroll(self, delta: int):
        self.top = max(0, min(self.top+delta, len(self.families)-self.rows))
        self.active = max(self.top, min(self.active, self.top+self.rows-1))

    def bindings(self) -> KeyBindings:
        keys = KeyBindings()
        opened = Condition(lambda: self.expanded)

        @keys.add("enter")
        @keys.add(" ", filter=~opened)
        def toggle(event):
            if self.expanded:
                self.choose(self.active)
            else:
                self.open()

        @keys.add("escape", filter=opened, eager=True)
        def close(event):
            self.expanded = False

        for key, delta in (("up", -1), ("down", 1)):
            def arrow(event, step=delta):
                if self.expanded:
                    self.move(step)
                else:
                    self.open()
            keys.add(key)(arrow)

        for key, direction in (("pageup", -1), ("pagedown", 1), ("home", -2), ("end", 2)):
            def jump(event, step=direction):
                self.move(step*self.rows if abs(step) == 1 else step*len(self.families))
            keys.add(key, filter=opened)(jump)

        @keys.add(Keys.Any, filter=opened)
        def search(event):
            if not event.data.isprintable():
                return
            now = monotonic()
            self.prefix = (self.prefix if now-self.last_key < 1 else "") + event.data.casefold()
            self.last_key = now
            match = next((i for i, name in enumerate(self.families) if name.casefold().startswith(self.prefix)), None)
            if match is not None:
                self.active = match

        return keys

    def create_content(self, width: int, height: int) -> UIContent:
        focused = get_app().layout.has_focus(self)
        self.rows = max(1, height-1)
        self.track_columns.clear()
        limit = len(self.families)-self.rows
        has_scrollbar = self.expanded and height > 1 and width > 4 and limit > 0

        def row(style: str, name: str, mark: str, track: bool = False) -> StyleAndTextTuples:
            text = "".join(char if char.isprintable() else "�" for char in name)
            available = max(0, width-4-int(track))
            text = clip_cells(text, available)
            return [(style, f" {text}" + " "*max(0, available-get_cwidth(text)) + f" {mark} ")]

        lines = [row("class:font-picker.focused" if focused else "class:font-picker",
                     self.value, "↑" if self.expanded else "↓")]
        if self.expanded:
            self.top = max(0, min(self.top, self.active, limit))
            self.top = max(self.top, self.active-self.rows+1)
            end = min(len(self.families), self.top+height-1)
            if has_scrollbar:
                length = max(1, self.rows**2 // len(self.families))
                self.thumb = (round(self.top*(self.rows-length)/limit), length)
            start, length = self.thumb
            for index in range(self.top, end):
                name = self.families[index]
                if name == self.document_family:
                    name += " (document font)"
                mark = "✓" if index == self.selected else " "
                style = "class:font-picker.active" if index == self.active else "class:font-picker"
                line = row(style, name, mark, has_scrollbar)
                if has_scrollbar:
                    self.track_columns.append(len(line[0][1]))
                    thumb = start <= index-self.top < start+length
                    line.append(("class:font-picker.thumb" if thumb else "class:font-picker.track",
                                 "█" if thumb else "│"))
                lines.append(line)
        return UIContent(get_line=lines.__getitem__, line_count=len(lines), show_cursor=False)

    def mouse_handler(self, mouse_event: MouseEvent):
        kind, button = mouse_event.event_type, mouse_event.button
        x, y = mouse_event.position
        if self.expanded and kind in (MouseEventType.SCROLL_UP, MouseEventType.SCROLL_DOWN):
            self.scroll(-3 if kind == MouseEventType.SCROLL_UP else 3)
            return None
        if button not in (MouseButton.LEFT, MouseButton.NONE):
            return NotImplemented
        on_track = self.expanded and 0 < y <= len(self.track_columns) and x == self.track_columns[y-1]
        start, length = self.thumb
        if kind == MouseEventType.MOUSE_DOWN:
            self.drag_offset = None
            if on_track and start <= y-1 < start+length:
                self.drag_offset = y-1-start
            return None if on_track else NotImplemented
        if (kind == MouseEventType.MOUSE_MOVE and button == MouseButton.LEFT
                and self.expanded and self.drag_offset is not None):
            travel = self.rows-length
            if travel > 0:
                top = round((y-1-self.drag_offset)*(len(self.families)-self.rows)/travel)
                self.scroll(top-self.top)
            return None
        if kind != MouseEventType.MOUSE_UP:
            return NotImplemented
        if self.drag_offset is not None:
            self.drag_offset = None
            return None
        if on_track:
            if y-1 < start:
                self.scroll(-self.rows)
            elif y-1 >= start+length:
                self.scroll(self.rows)
            return None
        if y == 0:
            self.toggle()
        elif self.expanded:
            index = self.top+y-1
            if index < len(self.families):
                self.choose(index)
        return None
