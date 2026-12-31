"""Menus, dialogs and terminal controls shared by the suite's editors."""
from __future__ import annotations

import asyncio
import re
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar, cast

from prompt_toolkit.application import Application
from prompt_toolkit.application.current import get_app
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import PathCompleter
from prompt_toolkit.data_structures import Size
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition, Filter
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import AnyContainer, Dimension, Float, FloatContainer, HSplit, Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.menus import CompletionsMenu
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.output import Output, create_output
from prompt_toolkit.selection import SelectionState
from prompt_toolkit.styles import Style
from prompt_toolkit.utils import get_cwidth
from prompt_toolkit.widgets import Button, Dialog, Label, MenuContainer, MenuItem, RadioList, TextArea

from suite_files import RecentFiles, atomic_write

if TYPE_CHECKING:
    from superwrite.objects import EmbeddedImage

T = TypeVar("T")
TEXT_CASES = [(name, name.title()) for name in ("upper", "lower", "title", "swapcase")]
SPECIAL_CHARACTERS = [(char, f"{char}   {name}") for char, name in (
    ("—", "Em dash"), ("–", "En dash"), ("…", "Ellipsis"), ("©", "Copyright"), ("®", "Registered"),
    ("™", "Trademark"), ("°", "Degree"), ("±", "Plus/minus"), ("½", "One half"), ("€", "Euro"),
    ("£", "Pound"), ("\u00a0", "Nonbreaking space"),
)]

MENU_KEYS = {
    "File": "f", "Edit": "e", "Search": "s", "Insert": "r", "Format": "o",
    "View": "v", "Tools": "t", "Window": "w", "Help": "h",
}
MENU_HELP = "F10 opens menus. Use arrows and Enter to choose, or Esc to go back.\n"
MENU_ACCELERATORS = "Alt+F/E/S/R/O/V/T/W/H opens a menu directly.\n"
FILE_SHORTCUTS = {"new": "c-n", "open": "c-o", "save": "c-s", "save_as": "f4", "close": "f7", "quit": "c-q"}

EDITOR_CHROME = {
    "": "bg:#102236 #dce5ec", "workspace": "bg:#102236 #dce5ec",
    "title": "bg:#071521 #f2bc70 bold", "changed": "#f2bc70 bold",
    "menu-bar": "bg:#253e53 #d8e4ec", "menu-bar.selected-item": "bg:#f2bc70 #102236 bold",
    "menu": "bg:#253e53 #e4edf3", "menu.border": "#7894a7",
    "menu.selected-item": "bg:#f2bc70 #102236", "tabs": "bg:#172e42 #89a6bc",
    "tab-active": "bg:#345267 #ffffff bold", "toolbar": "bg:#172e42 #b6c9d8",
    "status": "bg:#253e53 #d7e5ee", "message": "bg:#071521 #f2bc70", "hint": "bg:#071521 #9bb4c7",
    "scrollbar.background": "bg:#172e42", "scrollbar.button": "bg:#527187",
    "selected-text": "bg:#46758d #ffffff", "dialog": "bg:#253e53 #edf3f7",
    "dialog frame.label": "bg:#253e53 #f2bc70 bold", "dialog.body": "bg:#253e53 #edf3f7",
    "dialog text-area": "bg:#102236 #ffffff", "button": "bg:#3c5b71 #ffffff",
    "button.focused": "bg:#f2bc70 #102236 bold", "radio.selected": "#f2bc70",
}


def editor_theme(surface: dict[str, str]) -> Style:
    return Style.from_dict({**EDITOR_CHROME, **surface})


def title_line(text: Callable[[], StyleAndTextTuples] | str) -> Window:
    return Window(FormattedTextControl(text), height=1, style="class:title", wrap_lines=False)


def editor_title(app: str, name: str, dirty: bool = False) -> StyleAndTextTuples:
    title: StyleAndTextTuples = [("", f"  {app}   /   {name}")]
    if dirty:
        title.append(("class:changed", "   • Unsaved"))
    return title


def editor_tabs(entries: Iterable[tuple[str, bool]], active: int,
                switch: Callable[[int], None]) -> StyleAndTextTuples:
    tabs: StyleAndTextTuples = []
    for index, (name, dirty) in enumerate(entries):
        tabs.extend(action_text(f"  {index+1} {name}{' •' if dirty else ''}  ",
                                lambda i=index: switch(i), "class:tab-active" if index == active else "class:tabs"))
    return tabs


def menu_item(label: str, action: Callable[[], None], shortcut: str = "") -> MenuItem:
    keys = shortcut.split()
    if keys:
        *modifiers, key = keys[-1].split("-")
        names = {"up": "↑", "down": "↓", "insert": "Ins", "delete": "Del"}
        prefixes = {"c": "Ctrl", "s": "Shift", "alt": "Alt"}
        if keys[0] == "escape":
            modifiers.insert(0, "alt")
        label_key = "+".join([*(prefixes[modifier] for modifier in modifiers), names.get(key, key.upper())])
        label += " " * max(2, 30-get_cwidth(label)) + label_key
    return MenuItem(label, handler=action, shortcut=keys or None)


def select_buffer_text(buffer: Buffer):
    if buffer.text:
        buffer.cursor_position = len(buffer.text)
        selection = SelectionState(original_cursor_position=0)
        selection.enter_shift_mode()
        buffer.selection_state = selection


def copy_buffer_text(app: Application, buffer: Buffer, *, cut: bool = False):
    if buffer.selection_state:
        app.clipboard.set_data(buffer.cut_selection() if cut else buffer.copy_selection())


def replace_buffer_selection(buffer: Buffer, text: str):
    start, end = buffer.document.selection_range()
    buffer.set_document(Document(buffer.text[:start] + text + buffer.text[end:], start + len(text)))


def form_buttons(options: Iterable[str], finish: Callable[[str], None]) -> list[Button]:
    # Leave room for both delimiters, even for labels like "Replace next".
    return [Button(label, width=max(12, get_cwidth(label)+4), handler=lambda name=label: finish(name))
            for label in options]


class RecentMenu(MenuItem):
    """A File submenu shared by the three editors."""

    def __init__(self, config_dir: Path, open_file: Callable[[Path], None]):
        self.recent = RecentFiles(config_dir)
        self.open_file = open_file
        super().__init__("Open recent")
        self.refresh()

    def remember(self, *paths: Path):
        self.recent.remember(paths)
        self.refresh()

    def refresh(self):
        paths = self.recent.paths
        names = [path.name.casefold() for path in paths]
        self.children = []
        for path in paths:
            label = path.name
            if names.count(path.name.casefold()) > 1:
                # Keep the right end of a long directory path visible.
                directory = str(path.parent)[-22:]
                label = f"{clip_cells(label, 20)} · {directory}"
            label = "".join(char if char.isprintable() else "�" for char in label)
            self.children.append(menu_item(clip_cells(label, 38), lambda p=path: self.open_file(p)))
        if not self.children:
            self.children.append(MenuItem("No recent files", disabled=True))


class SuiteMenu(MenuContainer):
    """The editor menu bar, with common keyboard and pointer behavior."""

    def __init__(self, body: AnyContainer, groups: dict[str, list[MenuItem]], can_open: Filter):
        self.can_open = can_open
        super().__init__(body=body, menu_items=[MenuItem(name, children=groups[name]) for name in MENU_KEYS if name in groups])

    def bind_shortcuts(self, keys: KeyBindings, groups: tuple[str, ...], available: Filter):
        """Keep the displayed shortcuts and handlers in sync within each editing mode."""
        for group in self.menu_items:
            if group.text not in groups:
                continue
            for item in group.children:
                if item.shortcut and item.handler:
                    def invoke(event, action=item.handler):
                        action()
                    keys.add(*item.shortcut, filter=available)(invoke)

    def add_bindings(self, keys: KeyBindings, *, shortcut_groups: tuple[str, ...] = ("File",)):
        self.bind_shortcuts(keys, shortcut_groups, self.can_open)
        focused = Condition(lambda: get_app().layout.has_focus(self.window))

        @keys.add("f10", filter=self.can_open | focused)
        def toggle(event):
            if focused():
                event.app.layout.focus_last()
            else:
                self.selected_menu = [0, 0]
                event.app.layout.focus(self.window)

        @keys.add("escape", filter=focused)
        def close(event):
            if len(self.selected_menu) > 2:
                self.selected_menu.pop()
            else:
                event.app.layout.focus_last()

        for index, group in enumerate(self.menu_items):
            def open_group(event, i=index):
                self.selected_menu = [i, 0]
                if not focused():
                    event.app.layout.focus(self.window)
            keys.add("escape", MENU_KEYS[group.text], filter=self.can_open | focused)(open_group)

        def current_item():
            return self._get_menu(len(self.selected_menu)-1)

        has_submenu = Condition(lambda: len(self.selected_menu) == 2 and bool(current_item().children))

        @keys.add("enter", filter=focused & has_submenu, eager=True)
        @keys.add("right", filter=focused, eager=True)
        def right(event):
            depth = len(self.selected_menu)
            if has_submenu():
                self.selected_menu.append(0)
            elif depth <= 2:
                self.selected_menu = [(self.selected_menu[0]+1) % len(self.menu_items), 0]

        @keys.add("left", filter=focused, eager=True)
        def left(event):
            if len(self.selected_menu) > 2:
                self.selected_menu.pop()
            else:
                self.selected_menu = [(self.selected_menu[0]-1) % len(self.menu_items), 0]


class SuiteDialogs:
    def __init__(self, app: Application, root: FloatContainer):
        self.app = app
        self.root = root
        self.cancel: Callable[[], None] | None = None

    async def save_path(self, kind: str, extension: str, source: Path | None,
                        open_paths: Iterable[Path | None]) -> Path | None:
        suggested = (source or Path("Untitled")).with_suffix(extension)
        if source and source.name.lower().endswith(extension + ".bak"):
            suggested = source.with_suffix("")
        result = await self.form(f"Save {kind}", f"File path ({extension})", ("Save", "Cancel"),
                                 (("", str(suggested)),), paths=True)
        if not result:
            return None
        value = result[1][0]
        if not value.strip():
            raise ValueError("Enter a file path.")
        path = Path(value).expanduser()
        if not path.suffix:
            path = path.with_suffix(extension)
        if path.suffix.lower() != extension:
            raise ValueError(f"Save the {kind} with a {extension} extension.")
        path = path.resolve()
        if path in open_paths:
            raise ValueError(f"That path is open in another {kind}.")
        if path != source and path.exists():
            if not await self.form("Replace file", f"Replace {path.name}?", ("Replace", "Cancel")):
                return None
        return path

    async def show(self, dialog: Dialog, result: asyncio.Future[T | None], focus=None, *, paths: bool = False) -> T | None:
        previous = self.app.layout.current_control
        floating = Float(content=dialog)

        def cancel():
            if not result.done():
                result.set_result(None)

        self.cancel = cancel
        self.root.floats.append(floating)
        completion = Float(xcursor=True, ycursor=True, content=CompletionsMenu(max_height=6)) if paths else None
        if completion is not None:
            self.root.floats.append(completion)
        self.app.layout.focus(focus or dialog)
        self.app.invalidate()
        try:
            return await result
        finally:
            self.cancel = None
            if completion is not None:
                self.root.floats.remove(completion)
            self.root.floats.remove(floating)
            self.app.layout.focus(previous)
            self.app.invalidate()

    async def form(self, title: str, prompt: str, options: tuple[str, ...],
                   fields: tuple[tuple[str, str], ...] = (), *, paths: bool = False, multiline: bool = False
                   ) -> tuple[str, list[str]] | None:
        result: asyncio.Future[tuple[str, list[str]] | None] = asyncio.get_running_loop().create_future()
        controls = [TextArea(text=value, multiline=multiline, focus_on_click=True,
                             height=Dimension(preferred=7, min=2) if multiline else 1,
                             complete_while_typing=False,
                             completer=PathCompleter(expanduser=True) if paths and (not name or "path" in name.lower()) else None)
                    for name, value in fields]
        path_controls = [control for control in controls if control.completer is not None]
        keys = KeyBindings()

        @keys.add("tab", filter=Condition(lambda: any(self.app.layout.has_focus(c) for c in path_controls)), eager=True)
        def complete(event):
            buffer = event.current_buffer
            if buffer.complete_state:
                buffer.complete_next()
            else:
                buffer.start_completion(select_first=True)

        content: list[Label | TextArea] = [Label(prompt)] if prompt else []
        for (name, _), control in zip(fields, controls):
            if name:
                content.append(Label(name))
            content.append(control)

        def finish(option: str):
            if not result.done():
                result.set_result(None if option == "Cancel" else (option, [c.text for c in controls]))

        for index, control in enumerate(controls):
            def accept(_buffer, index=index):
                if index + 1 < len(controls):
                    self.app.layout.focus(controls[index + 1])
                else:
                    finish(options[0])
                return True

            control.buffer.accept_handler = accept
            control.buffer.cursor_position = len(control.text)
        dialog = Dialog(title=title, body=HSplit(content, padding=1, key_bindings=keys), width=Dimension(preferred=68),
                        buttons=form_buttons(options, finish))
        return await self.show(dialog, result, controls[0] if controls else None, paths=paths)

    async def choose(self, title: str, choices: list[tuple[T, str]]) -> T | None:
        if not choices:
            await self.form(title, "No entries available.", ("Close",))
            return None
        result: asyncio.Future[T | None] = asyncio.get_running_loop().create_future()
        radio = RadioList(choices)
        keys = KeyBindings()

        def select():
            if not result.done():
                result.set_result(radio.values[radio._selected_index][0])

        @keys.add("enter", filter=Condition(lambda: self.app.layout.has_focus(radio)), eager=True)
        def enter(event):
            select()

        def cancel():
            if not result.done():
                result.set_result(None)

        dialog = Dialog(title=title, body=HSplit([radio], key_bindings=keys), width=Dimension(preferred=68),
                        buttons=[Button("Choose", handler=select), Button("Cancel", handler=cancel)])
        return await self.show(dialog, result, radio)

    async def image(self, current: EmbeddedImage | None, default_width: int) -> EmbeddedImage | None:
        from superwrite.objects import EmbeddedImage, decode_image, image_height, import_image

        path_label = "New image file path (blank keeps current image)" if current else "Image file path"
        result = await self.form("Image as color ASCII", "", ("Apply", "Cancel"), (
            (path_label, ""), ("Alternative text", current.alt if current else ""),
            ("Width (4–200 columns)", str(current.width if current else default_width)),
            ("Height (3–100 rows, blank fits aspect ratio)", str(current.height) if current else ""),
        ), paths=True)
        if result is None:
            return None
        filename, alt, columns, rows = (value.strip() for value in result[1])
        if filename:
            data, (source_width, source_height) = import_image(filename)
            alt = alt or Path(filename).name
        elif current is not None:
            data = current.data
            source_width, source_height = decode_image(data).size
        else:
            raise ValueError("Enter the path to an image.")
        try:
            width, height = int(columns), int(rows) if rows else None
        except ValueError as exc:
            raise ValueError("Enter whole numbers for the image size.") from exc
        if height is None:
            height = image_height(width, source_width, source_height)
        image = EmbeddedImage(data, alt, width, height)
        image.validate()
        return image


def replacement_message(count: int, cells: int | None = None) -> str:
    message = f"Replaced {count} occurrence" + ("" if count == 1 else "s")
    if cells is not None:
        message += f" in {cells} cell" + ("" if cells == 1 else "s")
    return message


def literal_pattern(query: str, case: bool, whole: bool) -> re.Pattern[str]:
    pattern = re.escape(query)
    if whole:
        pattern = rf"(?<!\w){pattern}(?!\w)"
    return re.compile(pattern, 0 if case else re.IGNORECASE)


async def search_form(dialogs: SuiteDialogs, previous: tuple[str, bool, bool], *, replace: bool = False
                      ) -> tuple[str, tuple[str, bool, bool], str] | None:
    query, case, whole = previous
    fields = (("Find", query),)
    if replace:
        fields += (("Replace with", ""),)
    fields += (("Case sensitive (yes/no)", "yes" if case else "no"),
               ("Whole word (yes/no)", "yes" if whole else "no"))
    options = ("Review next", "Replace all", "Cancel") if replace else ("Find", "Cancel")
    result = await dialogs.form("Replace" if replace else "Find", "", options, fields)
    if result is None:
        return None
    action, values = result
    query, case_text, whole_text = values[0], values[-2].strip().lower(), values[-1].strip().lower()
    if not query:
        raise ValueError("Enter text to find.")
    if case_text not in ("yes", "no") or whole_text not in ("yes", "no"):
        raise ValueError("Use yes or no for search options.")
    return action, (query, case_text == "yes", whole_text == "yes"), values[1] if replace else ""


async def check_spelling(dialogs: SuiteDialogs, dictionary: Path, fields: Iterable[tuple[T, str, str]],
                         update: Callable[[T, str], None]) -> int | None:
    from spellchecker import SpellChecker

    checker = SpellChecker()
    personal = set(dictionary.read_text(encoding="utf-8").splitlines()) if dictionary.exists() else set()
    checker.word_frequency.load_words(personal)
    ignored: set[str] = set()
    corrections = 0
    words = re.compile(r"\b[A-Za-z]+(?:'[A-Za-z]+)?\b")
    for key, label, text in fields:
        pos = 0
        while match := words.search(text, pos):
            word = match.group()
            lower = word.lower()
            pos = match.end()
            if lower in checker or lower in ignored:
                continue
            candidates = sorted(checker.candidates(lower) or (), key=lambda name: (-checker.word_frequency[name], name))[:5]
            suggestion = candidates[0] if candidates else word
            if word.isupper():
                suggestion = suggestion.upper()
            elif word.istitle():
                suggestion = suggestion.title()
            form = await dialogs.form("Check spelling", f"{label}\nSuggestions: {', '.join(candidates) or 'none'}",
                                      ("Replace", "Ignore", "Add", "Cancel"), ((f"Replace “{word}” with", suggestion),))
            if not form:
                return None
            action, values = form
            if action == "Replace":
                text = text[:match.start()] + values[0] + text[match.end():]
                pos = match.start() + len(values[0])
                update(key, text)
                corrections += 1
            elif action == "Add":
                personal.add(lower)
                dictionary.parent.mkdir(parents=True, exist_ok=True)
                atomic_write(dictionary, ("\n".join(sorted(personal)) + "\n").encode("utf-8"))
                checker.word_frequency.add(lower)
            else:
                ignored.add(lower)
    return corrections


def action_text(label: str, action: Callable[[], None], style: str = "") -> StyleAndTextTuples:
    def click(event: MouseEvent):
        if event.event_type == MouseEventType.MOUSE_UP and event.button in (MouseButton.LEFT, MouseButton.NONE):
            action()
            return None
        return NotImplemented

    return [(style, label, click)]


def clip_cells(text: str, width: int) -> str:
    if width <= 0:
        return ""
    if get_cwidth(text) <= width:
        return text
    cells = 0
    for index, char in enumerate(text):
        cells += get_cwidth(char)
        if cells >= width:
            return text[:index] + "…"
    return text


class SuiteLayout(Layout):
    def update_parents_relations(self) -> None:
        super().update_parents_relations()
        if len(self._stack) < 2:
            return
        # prompt_toolkit appends every focus change to this stack. Keep the
        # most recent visit to each live window and release dismissed dialogs.
        live = set(self.find_all_windows())
        recent: list[Window] = []
        for window in reversed(self._stack):
            if window in live:
                recent.append(window)
                live.remove(window)
        if recent:
            self._stack[:] = reversed(recent)


def create_terminal_output() -> Output:
    output = create_output()
    if sys.platform == "win32":
        from prompt_toolkit.output.windows10 import Windows10_Output

        if isinstance(output, Windows10_Output):
            class FullWidthWindowsOutput(Windows10_Output):
                def get_size(self) -> Size:
                    # Windows10_Output delegates sizing to the legacy Win32
                    # backend, which reserves the last column to avoid wrapping.
                    # ANSI output disables autowrap while drawing, so it can
                    # safely paint that column (including the bottom-right cell).
                    info = self.win32_output.get_win32_screen_buffer_info()
                    return Size(
                        rows=max(1, info.srWindow.Bottom - info.srWindow.Top + 1),
                        columns=max(1, info.srWindow.Right - info.srWindow.Left + 1),
                    )

            return cast(Output, FullWidthWindowsOutput(
                output.win32_output.stdout,
                default_color_depth=output.default_color_depth,
            ))
    return output


def refresh_terminal_background(app: Application) -> None:
    """Ask the native Windows console to repaint after a completed frame.

    Its text buffer can be correct while its window still shows a dismissed
    popup's background. prompt_toolkit provides this workaround in Win32Output,
    but does not call it from its renderer.
    """
    if sys.platform == "win32":
        from ctypes import windll

        from prompt_toolkit.output.win32 import Win32Output
        from prompt_toolkit.output.windows10 import Windows10_Output

        output = app.output
        console = (output.win32_output if isinstance(output, Windows10_Output)
                   else output if isinstance(output, Win32Output) else None)
        if console is not None and windll.kernel32.GetConsoleWindow():
            console.win32_refresh_window()
