"""Terminal output adjustments shared by full-screen apps."""
from __future__ import annotations

import asyncio
import re
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar, cast

from prompt_toolkit.application import Application
from prompt_toolkit.completion import PathCompleter
from prompt_toolkit.data_structures import Size
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import Dimension, Float, FloatContainer, HSplit, Layout, Window
from prompt_toolkit.layout.menus import CompletionsMenu
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.output import Output, create_output
from prompt_toolkit.utils import get_cwidth
from prompt_toolkit.widgets import Button, Dialog, Label, RadioList, TextArea

from suite_files import atomic_write

if TYPE_CHECKING:
    from superwrite.objects import EmbeddedImage

T = TypeVar("T")
TEXT_CASES = [(name, name.title()) for name in ("upper", "lower", "title", "swapcase")]
SPECIAL_CHARACTERS = [(char, f"{char}   {name}") for char, name in (
    ("—", "Em dash"), ("–", "En dash"), ("…", "Ellipsis"), ("©", "Copyright"), ("®", "Registered"),
    ("™", "Trademark"), ("°", "Degree"), ("±", "Plus/minus"), ("½", "One half"), ("€", "Euro"),
    ("£", "Pound"), ("\u00a0", "Nonbreaking space"),
)]


class SuiteDialogs:
    def __init__(self, app: Application, root: FloatContainer):
        self.app = app
        self.root = root
        self.cancel: Callable[[], None] | None = None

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
                        buttons=[Button(option, handler=lambda name=option: finish(name)) for option in options])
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
