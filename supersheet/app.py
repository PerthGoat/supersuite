"""A terminal spreadsheet with a formula bar and scrollable grid."""
from __future__ import annotations

import csv
import math
from bisect import bisect_left
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import date
from io import StringIO
from itertools import chain
from pathlib import Path
from re import Match
from typing import cast

from prompt_toolkit import Application
from prompt_toolkit.clipboard import ClipboardData
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.input import Input
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import ConditionalContainer, Dimension, FloatContainer, HSplit, VSplit, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.output import Output
from prompt_toolkit.widgets import TextArea

from suite_files import Recovery, RecoveryStore
from terminal_ui import (FILE_SHORTCUTS, MENU_ACCELERATORS, MENU_HELP, SPECIAL_CHARACTERS, TEXT_CASES, RecentMenu, SuiteDialogs,
                         SuiteLayout, SuiteMenu, action_text, check_spelling, clip_cells,
                         copy_buffer_text, create_terminal_output, editor_tabs, editor_theme, editor_title,
                         literal_pattern, menu_item, refresh_terminal_background, replace_buffer_selection,
                         replacement_message, search_form, select_buffer_text, title_line)
from true_render import InlineRender, Scene, open_view

from .clipboard import CellBlock, SheetClipboard
from .columns import column_dialog, column_label, fitted_columns
from .formulas import (COLUMNS, ROWS, Address, Bounds, CellError, FormulaError, cell_name, column_name,
                       parse_address, range_name, reference_spans)
from .grid import Axis, Grid, selection_bounds, value_text, visible_text
from .sheet import EMPTY_CELL, NUMBER_FORMATS, Cell, Sheet, load_sheet, normalized

THEME = editor_theme({
    "address": "bg:#9debdc #0d3338 bold",
    "formula": "bg:#1c3038 #d8edf0",
    "formula-edit": "bg:#304952 #ffffff",
    "formula-link": "#f2bc70 underline",
    "formula-reference": "bg:#f2bc70 #192a35 bold",
    "fx": "#8fd8c9 bold",
    "grid-axis": "bg:#243d46 #a8c7d0 bold",
    "grid-axis-active": "bg:#3c676c #e1fff8 bold",
    "grid-even": "bg:#1d3039 #edf6f8",
    "grid-odd": "bg:#223640 #edf6f8",
    "grid-active": "bg:#9debdc #0d3338 bold",
    "grid-selected": "bg:#375a5d #e1fff8",
    "grid-reference": "bg:#76552f #fff1d9 bold",
    "grid-fill-preview": "bg:#5b4835 #fff1d9",
    "grid-fill-handle": "bg:#243d46 #f2bc70 bold",
    "grid-rule": "bg:#243d46 #4b656e",
    "grid-divider": "bg:#243d46 #8fd8c9 bold",
    "grid-error": "#ffc59d bold",
})

HELP = (
    "Arrows or click     Select a cell\n"
    "Tab / Enter        Move right / down\n"
    "F2 or click fx     Edit the selected cell\n"
    "Type               Start replacing a cell\n"
    "Enter / Esc        Commit / cancel an edit\n"
    "Alt+Enter          Insert a line break while editing\n"
    "Delete             Clear the selected cell\n"
    "Ctrl+Z / Ctrl+Y    Undo / redo cell changes\n"
    "Drag / Shift+arrows Select a cell range\n"
    "Click row or column headers to select whole rows or columns.\n"
    "Drag a column divider to resize. F9 formats selected columns.\n"
    "Format > AutoFit columns sizes each column to its contents.\n"
    "Insert > AutoSum totals a selection or numbers above or left.\n"
    "Ctrl+A             Select the used grid\n"
    "Ctrl+C/X/V         Copy / cut / paste a cell range\n"
    "Ctrl+D / Ctrl+R    Fill from the top row / left column of a range\n"
    "Ctrl+F / F3 / F8   Find / next / replace cell contents\n"
    "Ctrl+G             Go to a cell, for example AA20\n"
    "Ctrl+N / Ctrl+O    New sheet / open sheet or CSV\n"
    "Ctrl+S / F4        Save / save as\n"
    "Alt+P              Toggle live trueRender\n"
    "Alt+M              Switch trueRender between split and full pane\n"
    "Ctrl+P             Open read-only preview\n"
    "Ctrl+Q / F7        Quit / close sheet\n\n"
    + MENU_HELP + MENU_ACCELERATORS + "\n"
    "Start formulas with =, for example =A2*B2 or\n"
    "=SUM(C2:C8). Use +, -, *, / and parentheses.\n"
    "While editing a formula, click a cell or drag across a range\n"
    "to insert its reference at the caret. Click or drag over row\n"
    "and column headers for references like 3:3 or A:C.\n"
    "Click a reference in the formula bar to highlight its cells.\n"
    "While editing, the highlight follows the caret or selection.\n"
    "Select a formula cell and drag its square handle to fill up,\n"
    "down, left or right, replacing the destination cells. In $A1, the\n"
    "column stays fixed. In A$1, the row stays fixed. $A$1 locks both.\n"
    "Functions include SUM, AVERAGE, MIN, MAX and COUNT.\n"
    "Start a value with an apostrophe to keep it as text.\n\n"
    "Embed a color ASCII image in the selected cell. Cut and paste\n"
    "the cell to move it. Save as .ssheet or export ASCII to HTML."
)


@dataclass
class SheetTab:
    sheet: Sheet
    cursor: Address = (0, 0)
    anchor: Address | None = None
    scroll: Address = (0, 0)
    recovery: Recovery = field(default_factory=Recovery)
    axis: Axis | None = None


class SuperSheet:
    def __init__(self, sheet: Sheet | None = None, *, config_dir: Path | None = None,
                 input: Input | None = None, output: Output | None = None):
        self.tabs = [SheetTab(sheet if sheet is not None else Sheet())]
        self.active = 0
        self.recovery = RecoveryStore(config_dir or Path.home() / ".supersheet", ".ssheet")
        self.recent_menu = RecentMenu(self.recovery.directory.parent, lambda path: self.start(lambda: self.open_sheet(path=path)))
        self.search = ("", False, False)
        self.last_match: tuple[Sheet, int, Address, tuple[str, bool, bool], int] | None = None
        self._clipboard = SheetClipboard(system=input is None)
        self.grid = Grid(lambda: self.sheet, self.select_grid_range, self.move,
                         preview_drag=self.preview_grid_range, resize=self.resize_column,
                         fill=self.fill_from_handle,
                         can_fill=lambda: not self.editing and self.editor_focused(),
                         inspect_refs=self.inspected_references)
        self.summary_key = None
        self.summary = ""
        self.editing = False
        self.busy = False
        self.message = ""
        self.field = TextArea(height=1, wrap_lines=False, style="class:formula-edit")
        self.inspected_span: tuple[int, int] | None = None
        self.formula_drag: Document | None = None
        self.updating_formula_drag = False
        self.field.buffer.on_text_changed += lambda _: self.clear_formula_reference()
        self.field.buffer.on_cursor_position_changed += lambda _: self.formula_cursor_moved()
        self.raster = InlineRender(self.raster_scene)
        self.raster_key = None
        self.raster_frame: Scene | None = None

        grid_window = Window(self.grid, height=Dimension(min=1), always_hide_cursor=True)
        formula_bar = VSplit([
            Window(FormattedTextControl(self.address), width=10, height=1, style="class:address"),
            Window(FormattedTextControl(lambda: action_text("  fx  ", self.begin_edit, "class:fx")),
                   width=6, height=1, style="class:formula"),
            ConditionalContainer(self.field, filter=Condition(lambda: self.editing)),
            ConditionalContainer(Window(FormattedTextControl(self.raw_text), height=1, style="class:formula"),
                                 filter=Condition(lambda: not self.editing)),
        ])
        workspace = HSplit([
            ConditionalContainer(Window(FormattedTextControl(self.tab_bar), height=1, style="class:tabs"),
                                 filter=Condition(lambda: len(self.tabs) > 1)),
            formula_bar,
            self.raster.attach(grid_window, lambda: self.app.output.get_size().columns),
            Window(FormattedTextControl(self.status), height=1, style="class:status"),
            Window(FormattedTextControl(self.hints), height=1, style="class:hint"),
        ])
        self.menus = SuiteMenu(workspace, self.menu_items(), Condition(self.editor_focused))
        self.root = FloatContainer(HSplit([title_line(self.header), self.menus], style="class:workspace"), floats=[])
        self.app: Application[None] = Application(
            layout=SuiteLayout(self.root, focused_element=grid_window), key_bindings=self.bindings(),
            full_screen=True, mouse_support=True, style=THEME, input=input, clipboard=self._clipboard,
            output=output if output is not None else create_terminal_output(),
            after_render=refresh_terminal_background,
        )
        self.dialogs = SuiteDialogs(self.app, self.root)

    @property
    def sheet(self) -> Sheet:
        return self.tabs[self.active].sheet

    def header(self) -> StyleAndTextTuples:
        name = visible_text(self.sheet.source.name) if self.sheet.source else "Untitled sheet"
        return editor_title("SuperSheet", clip_cells(name, 45), self.sheet.dirty)

    def editor_focused(self) -> bool:
        return not self.busy and (self.app.layout.has_focus(self.grid) or self.app.layout.has_focus(self.field))

    def tab_bar(self) -> StyleAndTextTuples:
        def switch(index: int):
            if self.editor_focused() and index != self.active:
                self.finish_edit(True)
                self.switch_sheet(index)

        entries = ((clip_cells(visible_text(tab.sheet.source.name), 28) if tab.sheet.source else "Untitled", tab.sheet.dirty)
                   for tab in self.tabs)
        return editor_tabs(entries, self.active, switch)

    def address(self) -> str:
        return cell_name(self.grid.cursor).center(10)

    def raw_text(self) -> StyleAndTextTuples:
        raw = visible_text(self.sheet.raw(self.grid.cursor))
        fragments: StyleAndTextTuples = []
        end = 0
        for start, stop, _ in reference_spans(raw):
            fragments.extend(action_text(raw[end:start], self.begin_edit))
            span = start, stop
            style = "class:formula-reference" if self.inspected_span == span else "class:formula-link"
            fragments.extend(action_text(raw[start:stop], lambda span=span: self.inspect_reference(span), style))
            end = stop
        fragments.extend(action_text(raw[end:] or (" " if not raw else ""), self.begin_edit))
        return fragments

    def inspect_reference(self, span: tuple[int, int]):
        if self.editor_focused():
            self.inspected_span = span
            self.grid.cancel_drag()
            self.app.invalidate()

    def inspected_references(self) -> tuple[Bounds, ...]:
        if not self.editing:
            if self.inspected_span is None:
                return ()
            return tuple(bounds for start, end, bounds in reference_spans(self.sheet.raw(self.grid.cursor))
                         if (start, end) == self.inspected_span)
        document = self.field.buffer.document
        start, end = document.selection_range()
        if start != end:
            return tuple(bounds for left, right, bounds in reference_spans(document.text)
                         if start < right and left < end)
        return tuple(bounds for left, right, bounds in reference_spans(document.text) if left <= start <= right)

    def formula_cursor_moved(self):
        if not self.updating_formula_drag:
            self.grid.reference = None

    def hints(self) -> str:
        if self.editing:
            if self.field.text.startswith("="):
                return "  Click or drag cells or headers   Enter Commit   Esc Cancel"
            return "  Enter Commit   Esc Cancel   Alt+Enter New line   F10 Menus"
        if self.grid.fill_target is not None:
            return "  Release Fill   Esc Cancel"
        if self.inspected_span is not None:
            return "  Click another reference   F2 Edit   Esc Clear highlight"
        if self.grid.has_fill_handle:
            return "  Click a formula reference   Drag ■ to fill   F2 Edit   F10 Menus"
        return "  Arrows Move   F2 Edit   Del Clear   F9 Columns   F10 Menus   Ctrl+Q Quit"

    def selection_summary(self) -> str:
        bounds = self.grid.bounds
        key = (self.sheet, self.sheet.revision, bounds)
        if self.summary_key != key:
            addresses = self.sheet.occupied_in(bounds)
            numbers = [value for a in addresses if isinstance(value := self.sheet.value(a), float)]
            count = sum(a in self.sheet.cells for a in addresses)
            self.summary = f"  {range_name(bounds)} selected   │   Count {count}"
            if numbers:
                try:
                    total = math.fsum(numbers)
                    self.summary += f"   Sum {total:.12g}   Average {total/len(numbers):.12g}"
                except OverflowError:
                    self.summary += "   Sum #NUM!"
            self.summary_key = key
        return self.summary

    def status(self) -> str:
        if drag := self.grid.resizing:
            return f"  Column {column_name(drag.column)}   │   Width {drag.width}   •   Release to resize"
        if self.grid.fill_target is not None:
            bounds = selection_bounds(self.grid.cursor, self.grid.fill_target)
            return f"  Fill {range_name(bounds)}"
        if self.editing:
            return f"  Editing {cell_name(self.grid.cursor)}"
        if self.inspected_span is not None and (refs := self.inspected_references()):
            return f"  {cell_name(self.grid.cursor)}   │   Reference {range_name(refs[0])}"
        if self.message:
            return "  " + visible_text(self.message)
        top, left, bottom, right = self.grid.bounds
        if (top, left) != (bottom, right):
            return self.selection_summary()
        value = self.sheet.value(self.grid.cursor)
        cell = self.sheet.cell(self.grid.cursor)
        props = self.sheet.display_properties(self.grid.cursor)
        label = "Blank" if value is None else value_text(value, props)
        if cell.image is not None:
            image = f"Image: {visible_text(cell.image.alt or 'embedded image')}"
            label = image if value is None else f"{label}   • {image}"
        return f"  {cell_name(self.grid.cursor)}   │   {label}{'   • Note' if props.note else ''}"

    def select(self, address: Address, extend: bool = False):
        if self.editing:
            return
        self.grid.anchor = (self.grid.anchor or self.grid.cursor) if extend else None
        if not extend:
            self.grid.axis = None
        self.grid.clear_drag()
        self.inspected_span = None
        self.grid.cursor = address
        self.last_match = None
        self.message = ""
        self.app.invalidate()

    def select_grid_range(self, first: Address, last: Address, axis: Axis | None, extend: bool):
        if self.busy:
            return
        if self.editing:
            if self.field.text.startswith("="):
                bounds = selection_bounds(first, last, axis)
                # Save the draft from before the gesture so the drag is one undo step.
                self.preview_grid_range(None)
                buffer = self.field.buffer
                buffer.save_to_undo_stack()
                buffer.set_document(self.formula_with_reference(buffer.document, bounds))
                self.grid.reference = bounds
                self.app.invalidate()
                return
            if first == last == self.grid.cursor and axis is None:
                return
            self.finish_edit(True)
        if axis == "row":
            last = last[0], first[1]
        if axis == "column":
            last = first[0], last[1]
        extend = extend and self.grid.axis == axis
        self.select(last, extend)
        if not extend and first != last:
            self.grid.anchor = first
        self.grid.axis = axis
        self.app.layout.focus(self.grid)

    def select_cell(self, address: Address):
        if 0 <= address[0] < ROWS and 0 <= address[1] < COLUMNS:
            self.grid.cancel_drag()
            self.select_grid_range(address, address, None, False)

    @staticmethod
    def formula_with_reference(document: Document, bounds: Bounds) -> Document:
        start, end = document.selection_range()
        # Keep the formula marker when the caret or selection includes it.
        start, end = max(1, start), max(1, end)
        reference = range_name(bounds)
        return Document(document.text[:start] + reference + document.text[end:], start + len(reference))

    def preview_grid_range(self, bounds: Bounds | None):
        buffer = self.field.buffer
        if bounds is None:
            original = self.formula_drag
            if original is None:
                return
            document = original
            self.formula_drag = None
        else:
            if self.busy or not self.editing or not buffer.text.startswith("="):
                return
            if self.formula_drag is None:
                self.formula_drag = buffer.document
            document = self.formula_with_reference(self.formula_drag, bounds)

        self.updating_formula_drag = True
        try:
            buffer.set_document(document)
            buffer.selection_state = document.selection
        finally:
            self.updating_formula_drag = False
        self.app.invalidate()

    def clear_formula_reference(self):
        if self.updating_formula_drag:
            return
        self.formula_drag = None
        self.grid.reference = None
        self.inspected_span = None
        self.grid.clear_drag()

    def move(self, rows: int, columns: int, extend: bool = False):
        if self.busy:
            return
        row, column = self.grid.cursor
        self.select((max(0, min(ROWS-1, row+rows)), max(0, min(COLUMNS-1, column+columns))), extend)

    def begin_edit(self, replacement: str | None = None):
        if self.busy:
            return
        if self.editing:
            self.app.layout.focus(self.field)
            return
        value = self.sheet.raw(self.grid.cursor) if replacement is None else replacement
        self.clear_formula_reference()
        self.field.buffer.reset(Document(value, len(value)))
        self.grid.anchor = None
        self.grid.axis = None
        self.editing = True
        self.app.layout.focus(self.field)

    def finish_edit(self, commit: bool, rows: int = 0, columns: int = 0):
        if not self.editing:
            return
        if commit:
            self.sheet.edit(self.grid.cursor, self.field.text)
        self.clear_formula_reference()
        self.editing = False
        self.app.layout.focus(self.grid)
        self.move(rows, columns)

    def history(self, redo: bool):
        columns = self.sheet.columns.copy()
        address = self.sheet.redo() if redo else self.sheet.undo()
        if address is not None:
            self.select(address)
            kind = "column formatting" if columns != self.sheet.columns else "cell edit"
            self.message = ("Redid " if redo else "Undid ") + kind

    def start(self, operation: Callable[[], Awaitable[object]]):
        if self.busy:
            return
        if self.editing:
            self.finish_edit(True)
        self.busy = True

        async def run():
            try:
                await operation()
            except (OSError, ValueError, RecursionError) as exc:
                self.message = f"Could not complete action. {exc}"
            finally:
                self.busy = False
                self.app.invalidate()

        self.app.create_background_task(run())

    async def ask(self, title: str, prompt: str, buttons: tuple[str, ...],
                  *, value: str | None = None, path: bool = False) -> str | None:
        result = await self.dialogs.form(title, prompt, buttons, (("", value),) if value is not None else (), paths=path)
        return (result[1][0] if value is not None else result[0]) if result else None

    def replace_sheet(self, sheet: Sheet):
        self.tabs[self.active] = SheetTab(sheet)
        self.switch_sheet(self.active)

    def switch_sheet(self, index: int):
        tab = self.tabs[self.active]
        if index != self.active:
            tab.cursor, tab.anchor, tab.scroll = self.grid.cursor, self.grid.anchor, (self.grid.top, self.grid.left)
            tab.axis = self.grid.axis
        self.active = index
        tab = self.tabs[index]
        self.select(tab.cursor)
        self.grid.anchor = tab.anchor
        self.grid.axis = tab.axis
        self.grid.top, self.grid.left = tab.scroll
        self.summary_key = None
        self.raster.viewport.clear()
        self.raster_frame = self.raster_key = None

    def add_sheet(self, sheet: Sheet, recovery: Path | None = None):
        tab = SheetTab(sheet)
        tab.recovery.original = recovery
        self.tabs.append(tab)
        self.switch_sheet(len(self.tabs)-1)

    async def save(self, save_as: bool = False) -> bool:
        path = self.sheet.path
        if path is None or save_as:
            others = (tab.sheet.path for tab in self.tabs if tab.sheet is not self.sheet)
            path = await self.dialogs.save_path("sheet", ".ssheet", self.sheet.source, others)
            if path is None:
                return False
        self.message = f"Saved {self.sheet.save(path).name}"
        self.recovery.clear(self.tabs[self.active].recovery, keep=self.sheet.path)
        return True

    async def confirm_changes(self) -> bool:
        if not self.sheet.dirty:
            return True
        name = self.sheet.source.name if self.sheet.source else f"Untitled sheet {self.active+1}"
        choice = await self.ask("Unsaved changes", f"Save changes to {name}?", ("Save", "Discard", "Cancel"))
        return choice == "Discard" or (choice == "Save" and await self.save())

    async def new_sheet(self):
        if await self.confirm_changes():
            self.recovery.clear(self.tabs[self.active].recovery)
            self.replace_sheet(Sheet())
            self.message = "New sheet"

    async def open_sheet(self, new_tab: bool = False, *, path: Path | None = None):
        if path is None:
            value = await self.ask("Open sheet", "File path (.ssheet or .csv)", ("Open", "Cancel"), value="", path=True)
            if not value:
                return
            path = Path(value).expanduser().resolve()
        for index, tab in enumerate(self.tabs):
            if tab.sheet.source == path and (new_tab or index != self.active):
                self.switch_sheet(index)
                self.recent_menu.remember(path)
                return
        loaded = load_sheet(path)
        saved = self.sheet.saved
        if new_tab:
            self.add_sheet(loaded)
        elif await self.confirm_changes():
            if self.sheet.saved is not saved and self.sheet.path == path:
                loaded = load_sheet(path)
            self.recovery.clear(self.tabs[self.active].recovery)
            self.replace_sheet(loaded)
        else:
            return
        self.recent_menu.remember(path)
        self.message = f"Opened {path.name}" if loaded.path else f"Imported {path.name} • save as .ssheet"

    async def go_to(self):
        value = await self.ask("Go to cell", "Cell address (A1 through IV10000)", ("Go", "Cancel"),
                               value=cell_name(self.grid.cursor))
        if value is not None:
            try:
                self.select(parse_address(value))
            except FormulaError as exc:
                raise ValueError("Enter an address from A1 through IV10000.") from exc
            self.message = ""

    async def help(self):
        await self.ask("SuperSheet shortcuts", HELP, ("Close",))

    async def quit(self):
        original = self.active
        for index, tab in enumerate(self.tabs):
            if tab.sheet.dirty:
                if index != self.active:
                    self.switch_sheet(index)
                if not await self.confirm_changes():
                    if original != self.active:
                        self.switch_sheet(original)
                    return
        for tab in self.tabs:
            self.recovery.clear(tab.recovery)
        self.app.exit()

    async def close_sheet(self):
        if await self.confirm_changes():
            self.recovery.clear(self.tabs[self.active].recovery)
            self.tabs.pop(self.active)
            if not self.tabs:
                self.tabs.append(SheetTab(Sheet()))
            self.active = min(self.active, len(self.tabs)-1)
            self.switch_sheet(self.active)
            self.message = "Sheet closed"

    async def pick_sheet(self):
        index = await self.dialogs.choose("Switch sheet", [
            (i, f"{i+1}. {t.sheet.source.name if t.sheet.source else 'Untitled'}{' • Unsaved' if t.sheet.dirty else ''}")
            for i, t in enumerate(self.tabs)
        ])
        if index is not None and index != self.active:
            self.switch_sheet(index)

    async def new_tab(self):
        self.add_sheet(Sheet())
        self.message = "New sheet"

    async def template(self):
        name = await self.dialogs.choose("New from template", [("blank", "Blank sheet"), ("budget", "Budget"),
                                                                ("inventory", "Inventory")])
        if name is not None:
            cells = {
                "blank": {},
                "budget": {(0, 0): "Category", (0, 1): "Planned", (0, 2): "Actual", (0, 3): "Difference",
                           (1, 0): "Example", (1, 1): "100", (1, 2): "90", (1, 3): "=B2-C2"},
                "inventory": {(0, 0): "Item", (0, 1): "Quantity", (0, 2): "Unit cost", (0, 3): "Total",
                              (1, 0): "Example", (1, 1): "2", (1, 2): "5", (1, 3): "=B2*C2"},
            }[name]
            sheet = Sheet(cells)
            if cells:
                sheet.saved = None
            self.add_sheet(sheet)

    async def export(self):
        suffix = ".html" if self.sheet.images else ".csv"
        default = str((self.sheet.path or Path("Untitled")).with_suffix(suffix))
        value = await self.ask("Export a copy", "File path (.csv for values or .html with images)", ("Export", "Cancel"),
                               value=default, path=True)
        if value:
            path = Path(value).expanduser().resolve()
            if any(tab.sheet.source == path for tab in self.tabs):
                raise ValueError("Choose a different path from the open sheet.")
            if not path.exists() or await self.ask("Replace file", f"Replace {path.name}?", ("Replace", "Cancel")) == "Replace":
                self.sheet.export(path)
                self.message = f"Exported {path.name}"

    def autosave_once(self):
        for tab in self.tabs:
            if tab.sheet.dirty:
                source = str(tab.sheet.source or "Untitled sheet")
                self.recovery.write(tab.recovery, tab.sheet.native_bytes(source))
            else:
                self.recovery.clear(tab.recovery, include_original=False)

    async def recover(self):
        choices = self.recovery.entries(active=(tab.recovery for tab in self.tabs))
        path = await self.dialogs.choose("Recover autosave", choices)
        if path is not None:
            sheet = load_sheet(path)
            sheet.source = sheet.path = sheet.saved = None
            self.add_sheet(sheet, path)
            self.message = "Recovered sheet. Save it to keep your changes."

    def run(self):
        self.recent_menu.remember(*(tab.sheet.source for tab in self.tabs if tab.sheet.source is not None))

        def ready():
            self.app.create_background_task(self.recovery.run(self.autosave_once, self.report))
            if self.recovery.entries():
                self.report("Recovery snapshots available in File > Recover autosave.")

        self.app.run(pre_run=ready)

    def report(self, message: str):
        self.message = message
        self.app.invalidate()

    def select_all(self):
        if self.editing:
            select_buffer_text(self.field.buffer)
            return
        addresses = self.sheet.occupied()
        row = max((r for r, _ in addresses), default=0)
        column = max((c for _, c in addresses), default=0)
        self.select((0, 0))
        self.grid.anchor = (row, column)

    def clear(self):
        addresses = self.sheet.occupied_in(self.grid.bounds)
        self.sheet.edit_cells({address: "" for address in addresses if address in self.sheet.cells}, self.grid.cursor)
        self.message = ""

    def fill_from_handle(self, source: Address, target: Address):
        vertical = source[1] == target[1]
        bounds = selection_bounds(source, target)
        index = source[0] if vertical else source[1]
        self.sheet.fill(bounds, source, vertical=vertical, source=index)
        self.select_grid_range(source, target, None, False)
        self.report(f"Filled {range_name(bounds)}")

    def fill_selection(self, *, vertical: bool):
        top, left, bottom, right = bounds = self.grid.bounds
        if self.grid.axis is not None or (bottom == top if vertical else right == left):
            direction = "two rows" if vertical else "two columns"
            self.report(f"Select a cell range spanning at least {direction}")
            return
        self.grid.clear_drag()
        self.sheet.fill(bounds, self.grid.cursor, vertical=vertical, source=top if vertical else left)
        self.report(f"Filled {range_name(bounds)}")

    @property
    def clipboard(self) -> CellBlock | None:
        data = self._clipboard.data
        return data if isinstance(data, CellBlock) else None

    def copy(self, cut: bool = False):
        if self.editing:
            copy_buffer_text(self.app, self.field.buffer, cut=cut)
            return
        top, left, bottom, right = self.grid.bounds
        addresses = self.sheet.occupied_in((top, left, bottom, right))
        block = CellBlock(bottom-top+1, right-left+1,
                          {(r-top, c-left): self.sheet.cell((r, c)) for r, c in addresses})
        self.app.clipboard.set_data(block)
        if cut:
            self.sheet.edit_data(dict.fromkeys(addresses, Cell()), self.grid.cursor)
        self.message = f"{'Cut' if cut else 'Copied'} {cell_name((top, left))}:{cell_name((bottom, right))}"
        if self._clipboard.local_only:
            self.message += " (SuperSheet clipboard only)"

    def paste_clipboard(self):
        self.paste_data(self.app.clipboard.get_data())

    def paste_terminal(self, text: str):
        self.paste_data(self._clipboard.receive(text))

    def paste_data(self, data: ClipboardData):
        if self.editing:
            if data.text:
                replace_buffer_selection(self.field.buffer, data.text)
        elif isinstance(data, CellBlock):
            self.paste(data)
        elif "\t" in data.text:
            try:
                rows = csv.reader(StringIO(data.text, newline=""), delimiter="\t", strict=True)
                self.paste([[Cell(raw) for raw in row] for row in rows])
            except csv.Error as exc:
                self.report(f"Invalid tab-separated data: {exc}")
        elif data.text:
            self.begin_edit(data.text)

    def paste(self, data: CellBlock | list[list[Cell]]):
        if not data:
            return
        top, left, _, _ = self.grid.bounds
        height, width = (data.height, data.width) if isinstance(data, CellBlock) else (len(data), max(map(len, data)))
        if top+height > ROWS or left+width > COLUMNS:
            self.report("Paste would extend beyond IV10000")
            return
        if isinstance(data, CellBlock):
            # A blank in the copied rectangle clears the corresponding cell,
            # including any formatting or note at the destination.
            targets = self.sheet.occupied_in((top, left, top+height-1, left+width-1))
            changes = dict.fromkeys(targets, Cell())
            changes.update({(top+r, left+c): cell for (r, c), cell in data.cells.items()})
        else:
            changes = {(top+r, left+c): cell for r, row in enumerate(data) for c, cell in enumerate(row)}
        self.sheet.edit_data(changes, (top, left))
        self.report(f"Pasted into {cell_name((top, left))}")

    def match(self) -> tuple[Address, Match[str]] | None:
        pattern = literal_pattern(*self.search)
        cursor = self.grid.cursor
        last = self.last_match
        start = last[-1] if last and last[:4] == (self.sheet, self.sheet.revision, cursor, self.search) else 0
        addresses = sorted(self.sheet.cells)
        split = bisect_left(addresses, cursor)
        for address in chain(addresses[split:], addresses[:split]):
            match = pattern.search(self.sheet.raw(address), start if address == cursor else 0)
            if match:
                return address, match
        if start and (match := pattern.search(self.sheet.raw(cursor))):
            return cursor, match
        return None

    def show_match(self, address: Address, match: Match[str]):
        self.select(address)
        self.last_match = self.sheet, self.sheet.revision, address, self.search, match.end()
        self.message = f"Found in {cell_name(address)} at character {match.start()+1} • F3 for next"

    def find_next(self):
        if not self.search[0]:
            self.start(self.find)
            return
        result = self.match()
        if result is None:
            self.message = "No matches in this sheet"
        else:
            self.show_match(*result)

    async def find(self):
        form = await search_form(self.dialogs, self.search)
        if form:
            self.search = form[1]
            self.last_match = None
            self.find_next()

    async def replace_text(self):
        form = await search_form(self.dialogs, self.search, replace=True)
        if not form:
            return
        action, self.search, replacement = form
        replacement = normalized(replacement)
        pattern = literal_pattern(*self.search)
        if action == "Replace all":
            changed = {}
            count = 0
            for address, text in self.sheet.cells.items():
                value, matches = pattern.subn(lambda _: replacement, text)
                if matches:
                    changed[address] = value
                    count += matches
            self.sheet.edit_cells(changed, self.grid.cursor)
            self.message = replacement_message(count, len(changed))
            return
        result = self.match()
        if result is None:
            self.message = "No matches in this sheet"
            return
        address, match = result
        self.show_match(address, match)
        if await self.ask("Replace this occurrence?", f"Replace “{match.group()}” in {cell_name(address)}?",
                          ("Replace", "Cancel")) == "Replace":
            text = self.sheet.raw(address)
            self.sheet.edit(address, text[:match.start()] + replacement + text[match.end():])
            self.last_match = self.sheet, self.sheet.revision, address, self.search, match.start()+len(replacement)
            self.message = f"Replaced one occurrence in {cell_name(address)}"

    async def sort_rows(self):
        top, _, bottom, _ = self.grid.bounds
        if top == bottom:
            raise ValueError("Select a range spanning at least two rows.")
        pivot = self.grid.cursor[1]
        order = await self.dialogs.choose("Sort rows by column " + cell_name((0, pivot))[:-1],
                                          [("asc", "Ascending"), ("desc", "Descending")])
        if order is None:
            return
        keys = {row: self.sheet.value((row, pivot)) for row in range(top, bottom+1)}
        numbers = [row for row, value in keys.items() if isinstance(value, float)]
        text = [row for row, value in keys.items() if isinstance(value, str)]
        other = [row for row, value in keys.items() if value is None or isinstance(value, CellError)]
        descending = order == "desc"
        ordered = (sorted(numbers, key=lambda row: cast(float, keys[row]), reverse=descending)
                   + sorted(text, key=lambda row: cast(str, keys[row]).casefold(), reverse=descending) + other)
        # Move only populated cells, including cells with just a note, style or image.
        # Clearing the old positions first also handles rows sorted into empty space.
        destinations = {source: target for target, source in enumerate(ordered, top) if source != target}
        moved = [(row, col) for row, col in self.sheet.occupied_in(self.grid.bounds) if row in destinations]
        edits = dict.fromkeys(moved, EMPTY_CELL)
        edits.update({(destinations[row], col): self.sheet.cell((row, col)) for row, col in moved})
        self.sheet.edit_data(edits, self.grid.cursor)
        self.message = f"Sorted {len(ordered)} rows"

    def selected_columns(self) -> range:
        _, left, _, right = self.grid.bounds
        return range(left, right+1)

    def resize_column(self, column: int, width: int):
        if self.busy:
            return
        columns = self.selected_columns()
        if self.grid.axis != "column" or column not in columns:
            columns = range(column, column+1)
        self.sheet.edit_columns({c: replace(self.sheet.column(c), width=width) for c in columns}, self.grid.cursor)
        self.report(f"{column_label(columns)}   │   Width {width}")

    def autofit(self):
        columns = self.selected_columns()
        self.sheet.edit_columns(fitted_columns(self.sheet, columns), self.grid.cursor)
        self.report(f"Fitted {column_label(columns)} to contents")

    async def format_columns(self):
        columns = self.selected_columns()
        result = await column_dialog(self.dialogs, self.sheet, columns, self.grid.column_width)
        if result is not None:
            changes, reset_numbers = result
            self.sheet.edit_columns(changes, self.grid.cursor, reset_numbers=reset_numbers)
            self.report(f"Formatted columns {column_label(columns)}")

    def auto_sum(self):
        top, left, bottom, right = self.grid.bounds
        if self.grid.axis:
            used = [a for a in self.sheet.occupied_in(self.grid.bounds) if a in self.sheet.cells]
            if not used:
                self.report("Select numbers to total")
                return
            if self.grid.axis == "column":
                bottom = max(r for r, _ in used)
            else:
                right = max(c for _, c in used)
        target = bottom+1, right
        if top == bottom and left != right:
            target = bottom, right+1
        elif (top, left) == (bottom, right) and not self.sheet.raw((top, left)):
            # A blank active cell totals the contiguous run above, then to its left.
            target = top, left
            while top and isinstance(self.sheet.value((top-1, left)), float):
                top -= 1
            if top < bottom:
                bottom -= 1
            else:
                while left and isinstance(self.sheet.value((top, left-1)), float):
                    left -= 1
                if left == right:
                    self.report("Select numbers or choose a blank cell below or beside them")
                    return
                right -= 1
        if target[0] >= ROWS or target[1] >= COLUMNS or self.sheet.raw(target) or target in self.sheet.images:
            self.report("AutoSum needs an empty destination within the sheet")
            return
        formula = f"=SUM({range_name((top, left, bottom, right))})"
        self.sheet.edit(target, formula)
        self.select(target)

    def format_cells(self, **changes):
        top, left, bottom, right = self.grid.bounds
        edits = {}
        for row in range(top, bottom+1):
            for column in range(left, right+1):
                cell = self.sheet.cell((row, column))
                properties = replace(cell.properties, **changes)
                if properties != cell.properties:
                    edits[row, column] = replace(cell, properties=properties)
        self.sheet.edit_data(edits, self.grid.cursor)
        self.message = "Cell formatting updated"

    def toggle_style(self, attribute: str):
        self.format_cells(**{attribute: not getattr(self.sheet.cell(self.grid.cursor).properties, attribute)})

    async def number_format(self):
        options = NUMBER_FORMATS.copy()
        if self.grid.axis != "column" and any(self.sheet.column(c).number != "general" for c in self.selected_columns()):
            options["general"] = "Column default"
        choice = await self.dialogs.choose("Number format for selection", list(options.items()))
        if choice:
            if self.grid.axis == "column":
                self.sheet.edit_columns({c: replace(self.sheet.column(c), number=choice)
                                         for c in self.selected_columns()}, self.grid.cursor, reset_numbers=True)
            else:
                self.format_cells(number=choice)

    async def note(self):
        address = self.grid.cursor
        cell = self.sheet.cell(address)
        form = await self.dialogs.form("Cell note", "Tab moves to Save. Clear the note to remove it.",
                                       ("Save", "Cancel"), ((cell_name(address), cell.properties.note),), multiline=True)
        if form:
            note = replace(cell.properties, note=form[1][0])
            self.sheet.edit_data({address: replace(cell, properties=note)}, address)
            self.message = f"Note updated for {cell_name(address)}"

    async def insert_date(self):
        self.sheet.edit(self.grid.cursor, date.today().isoformat())
        self.message = f"Date inserted in {cell_name(self.grid.cursor)}"

    async def edit_image(self):
        address = self.grid.cursor
        cell = self.sheet.cell(address)
        span = self.sheet.column(address[1]).width or self.grid.column_width
        image = await self.dialogs.image(cell.image, max(4, span-3))
        if image is not None:
            self.sheet.edit_data({address: replace(cell, image=image)}, address)
            self.message = f"Image embedded in {cell_name(address)}"

    async def remove_image(self):
        address = self.grid.cursor
        cell = self.sheet.cell(address)
        if cell.image is None:
            self.message = "The selected cell has no image"
            return
        self.sheet.edit_data({address: replace(cell, image=None)}, address)
        self.message = f"Image removed from {cell_name(address)}"

    async def change_case(self):
        choice = await self.dialogs.choose("Change case of selected text cells", TEXT_CASES)
        if choice is not None:
            changes = {address: getattr(raw, choice)() for address in self.sheet.occupied_in(self.grid.bounds)
                       if (raw := self.sheet.raw(address)) and not raw.startswith("=") and
                       isinstance(self.sheet.value(address), str)}
            self.sheet.edit_cells(changes, self.grid.cursor)
            self.message = "Text case updated" if changes else "No text cells in selection"

    async def symbol(self):
        raw = self.sheet.raw(self.grid.cursor)
        if raw.startswith("="):
            raise ValueError("Select a text or blank cell to insert a special character.")
        char = await self.dialogs.choose("Append special character to cell", SPECIAL_CHARACTERS)
        if char is not None:
            self.sheet.edit(self.grid.cursor, raw + char)

    async def spelling(self):
        fields = [(address, f"Cell {cell_name(address)}", raw) for address, raw in sorted(self.sheet.cells.items())
                  if not raw.startswith("=") and isinstance(self.sheet.value(address), str)]

        def correct(address: Address, value: str):
            self.select(address)
            self.sheet.edit(address, value)

        count = await check_spelling(self.dialogs, self.recovery.directory.parent / "dictionary.txt", fields, correct)
        self.message = f"Spelling complete • {count} corrections" if count is not None else "Spelling check stopped"

    def menu_items(self):
        def dialog(label: str, action: Callable[[], Awaitable[object]], shortcut: str = ""):
            return menu_item(label, lambda: self.start(action), shortcut)

        def grid_action(label: str, action: Callable[[], None], shortcut: str = ""):
            def run():
                self.finish_edit(True)
                action()
            return menu_item(label, run, shortcut)

        return {
            "File": [dialog("New", self.new_sheet, FILE_SHORTCUTS["new"]),
                     dialog("New from template…", self.template), dialog("Open…", self.open_sheet, FILE_SHORTCUTS["open"]),
                     self.recent_menu,
                     dialog("Save", self.save, FILE_SHORTCUTS["save"]),
                     dialog("Save as…", lambda: self.save(save_as=True), FILE_SHORTCUTS["save_as"]),
                     dialog("Export…", self.export), menu_item("Print preview", self.preview, "c-p"),
                     dialog("Recover autosave…", self.recover),
                     dialog("Close", self.close_sheet, FILE_SHORTCUTS["close"]),
                     dialog("Exit", self.quit, FILE_SHORTCUTS["quit"])],
            "Edit": [grid_action("Undo", lambda: self.history(False), "c-z"),
                     grid_action("Redo", lambda: self.history(True), "c-y"),
                     menu_item("Cut", lambda: self.copy(cut=True), "c-x"), menu_item("Copy", self.copy, "c-c"),
                     menu_item("Paste", self.paste_clipboard, "c-v"), menu_item("Select all", self.select_all, "c-a"),
                     grid_action("Fill down", lambda: self.fill_selection(vertical=True), "c-d"),
                     grid_action("Fill right", lambda: self.fill_selection(vertical=False), "c-r"),
                     menu_item("Edit cell", self.begin_edit, "f2"), grid_action("Clear cell values", self.clear, "delete"),
                     dialog("Change case…", self.change_case), dialog("Sort selected rows…", self.sort_rows)],
            "Search": [dialog("Find…", self.find, "c-f"), grid_action("Find next", self.find_next, "f3"),
                       dialog("Replace…", self.replace_text, "f8"), dialog("Go to cell…", self.go_to, "c-g")],
            "Insert": [dialog("Today's date", self.insert_date), dialog("Image as color ASCII…", self.edit_image),
                       dialog("Remove cell image", self.remove_image), dialog("Special character…", self.symbol),
                       dialog("Cell note…", self.note), grid_action("AutoSum", self.auto_sum)],
            "Format": [grid_action("Bold", lambda: self.toggle_style("bold"), "c-b"),
                       grid_action("Italic", lambda: self.toggle_style("italic"), "escape i"),
                       grid_action("Underline", lambda: self.toggle_style("underline"), "c-u"),
                       grid_action("Strikethrough", lambda: self.toggle_style("strike")),
                       dialog("Number format…", self.number_format), dialog("Columns…", self.format_columns, "f9"),
                       grid_action("AutoFit columns", self.autofit)],
            "View": [menu_item("Print preview", self.preview, "c-p"),
                     menu_item("Toggle trueRender", self.true_render, "escape p"),
                     menu_item("Switch trueRender pane", lambda: self.raster.switch_pane(self.app), "escape m")],
            "Tools": [dialog("Check spelling", self.spelling, "f5")],
            "Window": [dialog("New sheet in a tab", self.new_tab),
                       dialog("Open sheet in a tab…", lambda: self.open_sheet(new_tab=True)),
                       dialog("Switch sheet…", self.pick_sheet)],
            "Help": [dialog("Guide", self.help, "f1")],
        }

    def true_render(self):
        if not self.busy:
            self.raster.toggle(self.app)
            if not self.raster.enabled:
                self.raster_frame = self.raster_key = None

    def preview(self):
        from .raster_preview import sheet_scene

        sheet = self.sheet.with_draft(self.grid.cursor, self.field.text) if self.editing else self.sheet
        open_view(self.app, self.root.floats, lambda _: sheet_scene(sheet, (0, 0), None), "SuperSheet preview")

    def raster_scene(self) -> tuple[object, Scene]:
        from .raster_preview import sheet_scene

        draft = self.field.text if self.editing else None
        cursor = self.grid.cursor
        bounds = self.grid.bounds
        refs = self.inspected_references()
        key = (self.sheet, self.sheet.revision, cursor, draft, bounds, refs)
        if self.raster_frame is None or key != self.raster_key:
            sheet = self.sheet.with_draft(cursor, draft) if draft is not None else self.sheet
            self.raster_frame = sheet_scene(sheet, cursor, self.select_cell, bounds, references=refs)
            self.raster_key = key
        return self.sheet, self.raster_frame

    def bindings(self) -> KeyBindings:
        keys = KeyBindings()
        idle = Condition(lambda: not self.editing and not self.busy and self.app.layout.has_focus(self.grid))
        editing = Condition(lambda: self.editing and not self.busy and self.app.layout.has_focus(self.field))
        modal = Condition(lambda: self.dialogs.cancel is not None)
        self.menus.add_bindings(keys, shortcut_groups=("File", "Help", "Tools"))
        self.menus.bind_shortcuts(keys, ("Edit", "Search", "Format"), idle)
        keys.add("escape", "p", filter=idle | editing)(lambda event: self.true_render())
        self.raster.add_bindings(keys, idle | editing)

        for key, command in (("c-g", self.go_to), ("c-f", self.find), ("f8", self.replace_text)):
            def launch(event, action=command):
                self.start(action)
            keys.add(key, filter=editing)(launch)

        for key, rows, columns in (
            ("up", -1, 0), ("down", 1, 0), ("left", 0, -1), ("right", 0, 1),
            ("tab", 0, 1), ("s-tab", 0, -1), ("enter", 1, 0),
            ("pageup", -1, 0), ("pagedown", 1, 0),
        ):
            def navigate(event, dy=rows, dx=columns, page=key.startswith("page")):
                visible = self.grid.visible_rows
                page_rows = visible[-1][0]-self.grid.top+1 if visible else 1
                self.move(dy * (page_rows if page else 1), dx)
            keys.add(key, filter=idle)(navigate)

        for key, rows, columns in (("s-up", -1, 0), ("s-down", 1, 0), ("s-left", 0, -1), ("s-right", 0, 1)):
            def extend(event, dy=rows, dx=columns):
                self.move(dy, dx, extend=True)
            keys.add(key, filter=idle)(extend)

        @keys.add("c-home", filter=idle)
        def first(event):
            self.select((0, 0))

        @keys.add("home", filter=idle)
        def first_column(event):
            self.select((self.grid.cursor[0], 0))

        @keys.add(Keys.Any, filter=idle)
        def type_text(event):
            if event.data.isprintable():
                self.begin_edit(event.data)

        @keys.add(Keys.BracketedPaste, filter=idle)
        def paste_terminal(event):
            self.paste_terminal(event.data)

        @keys.add("c-c", filter=editing)
        def copy(event):
            self.copy()

        @keys.add("c-x", filter=editing)
        def cut(event):
            self.copy(cut=True)

        @keys.add("c-v", filter=editing)
        def paste(event):
            self.paste_clipboard()

        @keys.add("backspace", filter=idle)
        def clear(event):
            self.clear()

        @keys.add("enter", filter=editing)
        def commit(event):
            self.finish_edit(True, rows=1)

        @keys.add("tab", filter=editing)
        def commit_next(event):
            self.finish_edit(True, columns=1)

        @keys.add("escape", "enter", filter=editing)
        def add_line(event):
            self.field.buffer.insert_text("\n")

        @keys.add("escape", filter=modal, eager=True)
        def dismiss(event):
            if self.dialogs.cancel:
                self.dialogs.cancel()

        @keys.add("escape", filter=editing)
        def cancel(event):
            self.finish_edit(False)

        @keys.add("escape", filter=idle & Condition(lambda: self.grid.fill_target is not None), eager=True)
        def cancel_fill(event):
            self.grid.cancel_drag()

        @keys.add("escape", filter=idle & Condition(lambda: self.inspected_span is not None))
        def clear_inspection(event):
            self.inspected_span = None

        @keys.add("c-a", filter=editing | modal)
        def select_text(event):
            select_buffer_text(event.current_buffer)

        return keys
