"""Pick an installed app and run it in the current terminal."""
from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass

from prompt_toolkit import Application
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.input import Input
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import Dimension, HSplit, VSplit, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.output import Output
from prompt_toolkit.styles import Style

from terminal_ui import SuiteLayout, action_text, create_terminal_output, refresh_terminal_background


@dataclass(frozen=True)
class SuiteApp:
    name: str
    description: str
    module: str


APPS = (
    SuiteApp("SuperWrite", "Write, format, and export documents", "superwrite"),
    SuiteApp("SuperSlide", "Create, edit, and present slides", "superslide"),
    SuiteApp("SuperSheet", "Create and edit spreadsheets", "supersheet"),
)

THEME = Style.from_dict({
    "workspace": "bg:#102236 #dce5ec",
    "title": "bg:#071521 #f2bc70 bold",
    "heading": "#b6c9d8 bold",
    "apps": "bg:#203b50 #e4edf3",
    "active-app": "bg:#f2bc70 #102236 bold",
    "message": "#f2bc70",
    "hint": "bg:#071521 #b6c9d8",
})


def create_menu(entries: tuple[SuiteApp, ...], selected: int = 0, message: str = "",
                *, input: Input | None = None, output: Output | None = None) -> Application[int | None]:
    bindings = KeyBindings()

    @bindings.add("up")
    @bindings.add("down")
    def move(event):
        nonlocal selected
        step = -1 if event.key_sequence[-1].key == "up" else 1
        selected = (selected + step) % len(entries)

    @bindings.add("enter")
    def launch(event):
        event.app.exit(result=selected)

    @bindings.add("escape")
    @bindings.add("c-q")
    @bindings.add("c-c")
    def quit_menu(event):
        event.app.exit()

    def rows() -> StyleAndTextTuples:
        fragments: StyleAndTextTuples = []
        for index, entry in enumerate(entries):
            active = index == selected
            if active:
                fragments.append(("[SetCursorPosition]", ""))
            marker = ">" if active else " "
            fragments.extend(action_text(f" {marker} {entry.name:<14} {entry.description}",
                                         lambda choice=index: app.exit(result=choice),
                                         "class:active-app" if active else ""))
            fragments.append(("", "\n"))
        return fragments[:-1]

    options = Window(FormattedTextControl(rows, focusable=True),
                     height=Dimension(min=1, max=len(entries)*2), style="class:apps",
                     wrap_lines=True, always_hide_cursor=True, dont_extend_height=True)
    panel_items = [
        Window(FormattedTextControl("  Applications"), height=1, style="class:heading"),
        options,
    ]
    if message:
        panel_items.append(Window(FormattedTextControl("  " + message), wrap_lines=True, style="class:message",
                                  dont_extend_height=True))
    panel = HSplit(panel_items, width=Dimension(max=58, preferred=58), padding=1)
    root = HSplit([
        Window(FormattedTextControl("  SuperSuite"), height=1, style="class:title"),
        Window(height=2),
        VSplit([Window(width=2, height=0), panel, Window(height=0)]),
        Window(),
        Window(FormattedTextControl("  ↑/↓ Select   Enter Open   Esc Exit"), height=1, style="class:hint"),
    ], style="class:workspace")
    app: Application[int | None] = Application(
        layout=SuiteLayout(root, focused_element=options), key_bindings=bindings, style=THEME,
        full_screen=True, mouse_support=True, input=input,
        output=output if output is not None else create_terminal_output(),
        after_render=refresh_terminal_background,
    )
    return app


def run_launcher():
    selected, message = 0, ""
    while True:
        choice = create_menu(APPS, selected, message).run()
        if choice is None:
            return
        selected = choice
        entry = APPS[choice]
        # The picker releases the terminal before the child takes over.
        try:
            status = subprocess.run([sys.executable, "-m", entry.module], check=False).returncode
            message = f"{entry.name} exited with status {status}." if status else ""
        except OSError as exc:
            message = f"Could not start {entry.name}: {exc}"
