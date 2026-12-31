"""Column sizing and the selected-columns dialog."""
from __future__ import annotations

import asyncio
from dataclasses import replace

from prompt_toolkit.layout import Dimension, HSplit, VSplit
from prompt_toolkit.utils import get_cwidth
from prompt_toolkit.widgets import Dialog, Label, RadioList, TextArea

from terminal_ui import SuiteDialogs, form_buttons, select_buffer_text

from .formulas import column_name
from .grid import value_text
from .sheet import ALIGNMENTS, MAX_WIDTH, MIN_WIDTH, NUMBER_FORMATS, ColumnProperties, Sheet


def column_label(columns: range) -> str:
    first = column_name(columns[0])
    return first if len(columns) == 1 else f"{first}:{column_name(columns[-1])}"


def fitted_columns(sheet: Sheet, columns: range) -> dict[int, ColumnProperties]:
    widths = dict.fromkeys(columns, MIN_WIDTH)
    for address in sheet.cells:
        c = address[1]
        if c in widths and widths[c] < MAX_WIDTH:
            text = value_text(sheet.value(address), sheet.display_properties(address))
            widths[c] = min(MAX_WIDTH, max(widths[c], get_cwidth(text)+3))
    for (_, c), image in sheet.images.items():
        if c in widths:
            widths[c] = min(MAX_WIDTH, max(widths[c], image.width+3, len("[Image]")+3))
    return {c: replace(sheet.column(c), width=w) for c, w in widths.items()}


async def column_dialog(dialogs: SuiteDialogs, sheet: Sheet, columns: range,
                        default_width: int) -> tuple[dict[int, ColumnProperties], bool] | None:
    result: asyncio.Future[tuple[dict[int, ColumnProperties], bool] | None] = asyncio.get_running_loop().create_future()
    settings = [sheet.column(c) for c in columns]
    widths = {str(props.width or "default") for props in settings}
    width = TextArea(text=next(iter(widths)) if len(widths) == 1 else "", multiline=False,
                     focus_on_click=True, height=1)
    select_buffer_text(width.buffer)

    def choices(items: dict[str, str], current: set[str]) -> RadioList[str]:
        if len(current) == 1:
            return RadioList(list(items.items()), default=next(iter(current)), select_on_focus=True, show_scrollbar=False)
        return RadioList([("", "Mixed (keep)"), *items.items()], select_on_focus=True, show_scrollbar=False)

    alignment = choices({key: key.title() for key in ALIGNMENTS}, {p.alignment for p in settings})
    formats = {p.number for p in settings}
    formats.update(p.number for (_, c), p in sheet.properties.items() if c in columns and p.number != "general")
    number = choices(NUMBER_FORMATS, formats)
    help_text = "Tab moves between fields. Use arrows or click to choose."
    feedback = Label(help_text)

    def clear_error(_buffer):
        feedback.text = help_text

    width.buffer.on_text_changed += clear_error

    def finish(option: str):
        if result.done():
            return
        if option == "Cancel":
            result.set_result(None)
            return
        entry = width.text.strip().lower()
        if entry and entry != "default" and not (entry.isdecimal() and len(entry) <= 3
                                                 and MIN_WIDTH <= int(entry) <= MAX_WIDTH):
            feedback.text = f"Enter {MIN_WIDTH}–{MAX_WIDTH}, default, or leave the width blank."
            dialogs.app.layout.focus(width)
            select_buffer_text(width.buffer)
            return
        changes = {}
        for c, props in zip(columns, settings):
            size = props.width if not entry else None if entry == "default" else int(entry)
            changes[c] = ColumnProperties(size, alignment.current_value or props.alignment,
                                          number.current_value or props.number)
        # Only an explicit choice in a mixed selection needs to clear overrides
        # in columns whose default already matches the requested format.
        reset_numbers = len(formats) > 1 and bool(number.current_value)
        result.set_result((changes, reset_numbers))

    def accept(_buffer):
        finish("Apply")
        return True

    width.buffer.accept_handler = accept
    body = HSplit([
        Label(f"Width ({MIN_WIDTH}–{MAX_WIDTH} characters)   •   default = {default_width}   •   blank to keep"),
        width,
        VSplit([HSplit([Label("Alignment"), alignment]), HSplit([Label("Number format"), number])], padding=3),
        feedback,
    ], padding=1)
    dialog = Dialog(title="Format columns  " + column_label(columns), body=body, width=Dimension(preferred=70),
                    buttons=form_buttons(("Apply", "Cancel"), finish))
    return await dialogs.show(dialog, result, width)
