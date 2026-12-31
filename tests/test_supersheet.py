import asyncio
import csv
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.utils import get_cwidth

from supersheet.app import SuperSheet
from supersheet.clipboard import CellBlock, SheetClipboard
from supersheet.columns import fitted_columns
from supersheet.formulas import CellError, cell_name, parse_address, reference_spans, shifted_formula
from supersheet.grid import GUTTER, Grid
from supersheet.sheet import Cell, CellProperties, ColumnProperties, Sheet, load_sheet
from supersuite.launcher import APPS
from superwrite.objects import DocumentObject, EmbeddedImage, import_image, object_cells


class SheetTests(unittest.TestCase):
    def test_formula_reference_spans_respect_the_formula_lexer(self):
        draft = "= SUM($A2 : C$5, $D:F, 7:$9)+1e2+$B$4+IW1+#REF!"
        self.assertEqual([(draft[start:end], bounds) for start, end, bounds in reference_spans(draft)], [
            ("$A2 : C$5", (1, 0, 4, 2)), ("$D:F", (0, 3, 9999, 5)),
            ("7:$9", (6, 0, 8, 255)), ("$B$4", (3, 1, 3, 1)),
        ])
        self.assertEqual(list(reference_spans("SUM(A2)")), [])
        self.assertEqual(list(reference_spans("=SUM(A2:#REF!)")), [])

    def test_desktop_clipboard_tracks_latest_range_and_external_replacement(self):
        clipboard = SheetClipboard(system=True)
        block = CellBlock(2, 3, {(0, 0): Cell("雪\t1"), (0, 2): Cell('two "quotes"'),
                                 (1, 1): Cell("line\nbreak")})
        expected = '"雪\t1"\t\t"two ""quotes"""\n\t"line\nbreak"\t'
        with patch("supersheet.clipboard.pyperclip.copy") as copy, patch("supersheet.clipboard.pyperclip.paste") as paste:
            clipboard.set_text("previous")
            clipboard.set_data(block)
            copy.assert_called_with(expected.replace("\n", os.linesep))
            paste.return_value = expected.replace("\n", "\r\n")
            self.assertIs(clipboard.get_data(), block)
            paste.return_value = "fresh\ttext"
            self.assertEqual(clipboard.get_data().text, "fresh\ttext")
            self.assertNotIsInstance(clipboard.get_data(), CellBlock)

    def test_unavailable_desktop_cannot_restore_stale_clipboard_after_cut(self):
        clipboard = SheetClipboard(system=True)
        block = CellBlock(10000, 1, {(0, 0): Cell("first"), (9999, 0): Cell("last")})
        with patch("supersheet.clipboard.pyperclip.copy", side_effect=OSError("busy")), \
                patch("supersheet.clipboard.pyperclip.paste", return_value="stale") as paste:
            clipboard.set_data(block)
            self.assertIs(clipboard.get_data(), block)
            self.assertTrue(clipboard.local_only)
            paste.assert_not_called()
        self.assertEqual(block.text, "first" + "\n"*9999 + "last")
        self.assertEqual(len(block.cells), 2)

    def test_column_formats_are_sparse_undoable_and_persisted(self):
        original = CellProperties(number="percent", bold=True, note="Keep this")
        sheet = Sheet({(0, 0): "=3/4"}, properties={(0, 0): original})
        self.assertEqual(json.loads(sheet.native_bytes())["version"], 2)
        props = ColumnProperties(21, "center", "currency")
        sheet.edit_columns({0: props, 255: props}, (0, 0))
        self.assertEqual(sheet.occupied(), {(0, 0)})
        self.assertTrue(sheet.dirty)
        self.assertEqual(sheet.display_properties((0, 0)), CellProperties(number="currency", bold=True, note="Keep this"))
        self.assertEqual(sheet.display_properties((9999, 255)).number, "currency")
        sheet.edit_columns({0: props}, (0, 0))
        self.assertEqual(len(sheet.undo_stack), 1)
        self.assertEqual(sheet.undo(), (0, 0))
        self.assertFalse(sheet.dirty)
        self.assertEqual(sheet.cell((0, 0)).properties, original)
        sheet.redo()
        draft = sheet.with_draft((0, 0), "=1")
        draft.undo()
        self.assertEqual(sheet.column(0), props)
        with tempfile.TemporaryDirectory() as directory:
            path = sheet.save(Path(directory) / "book.ssheet")
            self.assertFalse(sheet.dirty)
            self.assertEqual(json.loads(path.read_bytes())["version"], 4)
            self.assertEqual(load_sheet(path).snapshot(), sheet.snapshot())
            recovery = path.with_name("snapshot.ssheet")
            recovery.write_bytes(sheet.native_bytes("book.ssheet"))
            self.assertEqual(load_sheet(recovery).snapshot(), sheet.snapshot())
            html = sheet.export(path.with_suffix(".html")).read_text(encoding="utf-8")
            self.assertIn('width:21ch', html)
            self.assertIn('text-align:center">$0.75</td>', html)
            self.assertEqual(sheet.export(path.with_suffix(".csv")).read_text().strip(), "0.75")
            sheet.edit_columns({0: ColumnProperties(), 255: ColumnProperties()}, (0, 0))
            sheet.save(path)
            self.assertEqual(load_sheet(path.with_suffix(".ssheet.bak")).columns, {0: props, 255: props})

    def test_invalid_column_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.ssheet"
            for columns in ([], {"IW": {}}, {"A": {}, "a": {}}, {"A1": {}}, {"B": {"width": True}},
                            {"C": {"width": 4}}, {"D": {"width": 121}}, {"E": {"alignment": "invalid"}},
                            {"F": {"number": "bogus"}}):
                path.write_text(json.dumps({"format": "supersheet", "version": 4, "cells": {}, "columns": columns}))
                with self.subTest(columns=columns), self.assertRaises(ValueError):
                    load_sheet(path)

    def test_variable_width_hit_testing_autofit_and_scroll(self):
        sheet = Sheet({(0, 0): "文字", (0, 1): "=1/2", (0, 2): "x"*150},
                      columns={1: ColumnProperties(20, "left", "percent")})
        widths = fitted_columns(sheet, range(4))
        self.assertEqual([p.width for p in widths.values()], [7, 9, 120, 5])
        sheet.edit_columns(widths, (0, 0))
        grid = Grid(lambda: sheet, lambda *_: None, lambda *_: None)
        view = grid.create_content(60, 8)
        line = "".join(fragment[1] for fragment in view.get_line(1))
        self.assertEqual(get_cwidth(line), 60)
        self.assertIn("│ 50.00% │", line)
        self.assertEqual(grid.hit(line.index("5"), 1), ((0, 1), None))
        self.assertEqual(grid.hit(GUTTER+7, 0), ((0, 1), "column"))
        grid.cursor = (0, 2)
        grid.create_content(60, 8)
        self.assertEqual(grid.widths, {2: 60-GUTTER})
        grid.cursor = (9999, 255)
        grid.create_content(60, 8)
        self.assertIn(255, grid.widths)

    def test_formatting_preserves_cached_formulas_until_values_change(self):
        sheet = Sheet({(0, 0): "2", (0, 1): "=A1+3"})
        self.assertEqual(sheet.value((0, 1)), 5)
        sheet.edit_data({(0, 0): Cell("2", CellProperties(bold=True))}, (0, 0))
        self.assertEqual(sheet.cache[(0, 1)], 5)
        sheet.undo()
        self.assertEqual(sheet.cache[(0, 1)], 5)
        sheet.edit((0, 0), "4")
        self.assertEqual(sheet.value((0, 1)), 7)

    def test_formula_calculation_and_recalculation_through_history(self):
        sheet = Sheet({(0, 0): "10", (1, 0): "2.5", (0, 1): "Notes", (0, 2): "=2*(A1+A2)-1",
                       (1, 2): "=sum(A2:B1, +3)", (2, 2): "=AVERAGE(A1:A3)",
                       (3, 2): "=COUNT(A1:B3)", (4, 2): "=MAX(A1:A2)-MIN(A1:A2)"})
        self.assertEqual([sheet.value((row, 2)) for row in range(5)], [24.0, 15.5, 6.25, 2.0, 7.5])
        sheet.edit((0, 0), "20")
        self.assertEqual(sheet.value((0, 2)), 44.0)
        self.assertEqual(sheet.undo(), (0, 0))
        self.assertEqual(sheet.value((0, 2)), 24.0)
        self.assertFalse(sheet.dirty)
        self.assertEqual(sheet.redo(), (0, 0))
        self.assertEqual(sheet.value((0, 2)), 44.0)
        self.assertTrue(sheet.dirty)

    def test_formula_errors_and_literal_values(self):
        sheet = Sheet({(0, 0): "=B1", (0, 1): "=A1+1", (0, 2): "=9/0", (0, 3): "=A10001",
                       (0, 4): "'001", (0, 5): "=AVERAGE(A2)", (0, 6): "=E1+1", (0, 7): "= (2* )",
                       (0, 8): "=1e308*10", (0, 9): "=E1", (0, 10): "=A2"})
        self.assertEqual([sheet.value((0, col)) for col in range(11)],
                         [CellError.CYCLE, CellError.CYCLE, CellError.DIVISION, CellError.REFERENCE,
                          "001", CellError.DIVISION, CellError.TYPE, CellError.SYNTAX,
                          CellError.NUMBER, "001", 0.0])
        sheet.edit((0, 1), "7")
        self.assertEqual(sheet.value((0, 0)), 7.0)

    def test_whole_row_and_column_ranges_use_sheet_limits(self):
        sheet = Sheet({(0, 0): "3", (9999, 1): "4", (0, 255): "5", (9999, 255): "6",
                       (1, 2): "=SUM(b:A,10000:10000)", (4, 3): "=MAX(2:1)", (3, 4): "=SUM(E:E)"})
        self.assertEqual(sheet.value((1, 2)), 17)
        self.assertEqual(sheet.value((4, 3)), 17)
        self.assertEqual(sheet.value((3, 4)), CellError.CYCLE)
        for formula in ("=SUM(A:B2)", "=COUNT(IW:IW)", "=SUM(0:1)", "=SUM(1:10001)"):
            with self.subTest(formula=formula):
                sheet.edit((2, 2), formula)
                self.assertEqual(sheet.value((2, 2)), CellError.REFERENCE)

    def test_formula_fill_translates_relative_and_anchored_references(self):
        formula = "= sum(a1 : B$2,$C3,$D$4, e:$F, 3:$4) + 1e2"
        self.assertEqual(shifted_formula(formula, 1, 2), "= sum(c2 : D$2,$C4,$D$4, g:$F, 4:$4) + 1e2")
        self.assertEqual(shifted_formula("'=A1", 1, 1), "'=A1")
        self.assertEqual(shifted_formula("=SUM(IV9999:IV10000)", 1, 0), "=SUM(IV10000:#REF!)")
        self.assertEqual(shifted_formula("=SUM(A:B)+$A1", -1, -1), "=SUM(#REF!:A)+#REF!")
        sheet = Sheet({(0, 0): "2", (1, 0): "3", (0, 1): "10", (1, 1): "20"})
        sheet.edit((3, 3), "=SUM($A1:A$2,$B:$B,$1:$1)+$B$2+1e1")
        self.assertEqual(sheet.value((3, 3)), 77)
        sheet.edit((3, 3), "=SUM(A1:#REF!)")
        self.assertEqual(sheet.value((3, 3)), CellError.REFERENCE)
        sheet.edit((3, 3), "=2+#REF!")
        self.assertEqual(sheet.value((3, 3)), CellError.REFERENCE)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "filled.ssheet"
            sheet.save(path)
            self.assertEqual(load_sheet(path).raw((3, 3)), "=2+#REF!")

    def test_fill_copies_style_and_blanks_without_touching_source_or_column_settings(self):
        source = Cell("=$A1", CellProperties(bold=True, note="Important"))
        sheet = Sheet({(0, 0): "1", (1, 0): "2", (2, 0): "3", (1, 2): "erase"},
                      columns={1: ColumnProperties(25)})
        sheet.edit_data({(0, 1): source}, (0, 1))
        before = sheet.snapshot()
        sheet.fill((0, 1, 2, 2), (0, 1), vertical=True, source=0)
        self.assertEqual(sheet.cell((0, 1)), source)
        self.assertEqual(sheet.cell((2, 1)), Cell("=$A3", source.properties))
        self.assertEqual(sheet.value((2, 1)), 3)
        self.assertEqual(sheet.raw((1, 2)), "")
        self.assertEqual(sheet.column(1).width, 25)
        self.assertEqual(sheet.undo(), (0, 1))
        self.assertEqual(sheet.snapshot(), before)
        self.assertEqual(sheet.redo(), (0, 1))
        self.assertEqual(sheet.value((1, 1)), 2)

    def test_draft_history_is_independent_of_sheet(self):
        sheet = Sheet({(0, 0): "initial"})
        sheet.edit((0, 0), "committed")
        draft = sheet.with_draft((0, 0), "draft")
        draft.edit((0, 0), "changed draft")
        self.assertEqual(sheet.undo(), (0, 0))
        self.assertEqual(sheet.raw((0, 0)), "initial")
        self.assertEqual(draft.raw((0, 0)), "changed draft")

    def test_native_and_csv_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            csv_path = folder / "incoming.csv"
            csv_path.write_text('Title,Amount\n"Café, studio",10\n"Two\nlines",20\nTotal,=SUM(B2:B3)\n',
                                encoding="utf-8-sig")
            sheet = load_sheet(csv_path)
            self.assertIsNone(sheet.path)
            self.assertEqual(sheet.raw((1, 0)), "Café, studio")
            self.assertEqual(sheet.raw((2, 0)), "Two\nlines")
            self.assertEqual(sheet.value((3, 1)), 30.0)
            path = sheet.save(folder / "sheet.ssheet")
            self.assertEqual(load_sheet(path).cells, sheet.cells)
            sheet.edit((9999, 255), "end")
            sheet.save(path)
            self.assertEqual(load_sheet(path).raw((9999, 255)), "end")
            backup = json.loads(path.with_suffix(".ssheet.bak").read_text(encoding="utf-8"))
            self.assertNotIn("IV10000", backup["cells"])

            for invalid in ({"IW1": "outside"}, {"A1": 42}, {"A1": "first", "a1": "duplicate"}):
                path.write_text(json.dumps({"format": "supersheet", "version": 1, "cells": invalid}),
                                encoding="utf-8")
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    load_sheet(path)

    def test_addresses_and_launcher_entry(self):
        for name in ("A1", "AA120", "IV10000"):
            self.assertEqual(cell_name(parse_address(name.lower())), name)
        self.assertIn(("SuperSheet", "supersheet"), {(app.name, app.module) for app in APPS})

    def test_batch_history_preserves_properties_and_export_uses_values(self):
        sheet = Sheet()
        cell = Cell("=2/4", CellProperties(number="percent", bold=True, note="Notes stay in the original"))
        sheet.edit_data({(0, 0): cell, (0, 1): Cell("'=not a formula"), (1, 0): Cell("<a>")}, (0, 0))
        self.assertEqual(sheet.undo(), (0, 0))
        self.assertEqual(sheet.occupied(), set())
        sheet.redo()
        self.assertEqual(sheet.cell((0, 0)), cell)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            native = sheet.save(folder / "sheet.ssheet")
            self.assertEqual(load_sheet(native).cell((0, 0)), cell)
            sheet.edit((1, 1), "new")
            exported = sheet.export(folder / "sheet.csv")
            with exported.open(encoding="utf-8", newline="") as stream:
                self.assertEqual(list(csv.reader(stream)), [["0.5", "'=not a formula"], ["<a>", "new"]])
            html = sheet.export(folder / "sheet.html").read_text(encoding="utf-8")
            self.assertIn('<td class="bold number">50.00%</td>', html)
            self.assertIn("&lt;a&gt;", html)
            self.assertNotIn(cell.properties.note, html)
            self.assertTrue(sheet.dirty)

    def test_embedded_image_survives_history_native_save_and_grid_view(self):
        address = (1, 0)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "picture.png"
            Image.new("RGB", (24, 12), "red").save(source)
            data, _ = import_image(source)
            picture = EmbeddedImage(data, 'Red "picture"', 8, 3)
            sheet = Sheet({address: "=2+2", (2, 0): "After image"})
            sheet.edit_data({address: Cell("=2+2", image=picture)}, address)
            self.assertEqual(sheet.value(address), 4)
            sheet.undo()
            self.assertFalse(sheet.dirty)
            sheet.redo()
            native = sheet.save(folder / "image.ssheet")
            source.unlink()
            loaded = load_sheet(native)
            self.assertEqual(loaded.cell(address).image, picture)
            self.assertEqual(loaded.with_draft(address, "8").cell(address).image, picture)
            grid = Grid(lambda: loaded, lambda *_: None, lambda *_: None)
            grid.cursor = address
            view = grid.create_content(70, 8)
            expected = object_cells(DocumentObject(kind="image", image=data, width=8, height=3, border="none"))
            self.assertEqual([fragment[1] for fragment in view.get_line(3)[2:10]], [char for char, _ in expected[0]])
            self.assertIn("After image", "".join(fragment[1] for fragment in view.get_line(6)))
            html = loaded.export(folder / "image.html").read_text(encoding="utf-8")
            self.assertIn('aria-label="Red &quot;picture&quot;"', html)
            self.assertIn("color:#ff0000", html)
            exported = loaded.export(folder / "image.csv")
            with exported.open(encoding="utf-8", newline="") as stream:
                self.assertEqual(list(csv.reader(stream)), [[""], ["4.0"], ["After image"]])

    def test_rejects_invalid_embedded_image(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.ssheet"
            path.write_text(json.dumps({"format": "supersheet", "version": 3, "cells": {}, "images": {
                "A1": {"data": "invalid", "alt": "", "width": 8, "height": 3},
            }}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Invalid cell image at 'A1'"):
                load_sheet(path)


class SheetOutput(DummyOutput):
    def get_size(self):
        return Size(rows=28, columns=100)


class SuperSheetTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        pipe = create_pipe_input()
        self.pipe = pipe.__enter__()
        self.addCleanup(pipe.__exit__, None, None, None)
        config = tempfile.TemporaryDirectory()
        self.addCleanup(config.cleanup)
        self.config = Path(config.name)
        self.editor = SuperSheet(config_dir=self.config, input=self.pipe, output=SheetOutput())
        self.task = asyncio.create_task(self.editor.app.run_async())
        self.addAsyncCleanup(self.stop)
        await self.wait_for(lambda: "SuperSheet" in self.rendered_text())

    async def stop(self):
        if not self.task.done():
            self.editor.app.exit()
        await self.task

    async def wait_for(self, check):
        async def poll():
            while not check():
                await asyncio.sleep(.01)
        await asyncio.wait_for(poll(), 5)

    def rendered_text(self):
        screen = self.editor.app.renderer.last_rendered_screen
        if screen is None:
            return ""
        return "\n".join("".join(row[x].char for x in range(100)) for row in screen.data_buffer.values())

    def mouse(self, row: int | None, column: int | None, code: int = 0, *,
              release: bool = False, divider: bool = False):
        screen = self.editor.app.renderer.last_rendered_screen
        assert screen is not None
        grid = self.editor.grid
        area = next(area for window, area in screen.visible_windows_to_write_positions.items()
                    if window.content is grid)
        if column is None:
            x = 2
        else:
            x = GUTTER + sum(width for c, width in grid.widths.items() if c < column)
            x += grid.widths[column]-1 if divider else 2
        y = 0 if row is None else grid.visible_rows.index((row, 0))+1
        self.pipe.send_text(f"\x1b[<{code};{area.xpos+x+1};{area.ypos+y+1}{'m' if release else 'M'}")

    def click(self, row: int | None, column: int | None):
        self.mouse(row, column)
        self.mouse(row, column, release=True)

    async def test_formula_click_inserts_at_caret_without_committing(self):
        self.editor.replace_sheet(Sheet({(0, 0): "=2*3", (0, 1): "4"}))
        self.pipe.send_text("\x1bOQ\x1b[D\x1b[D")
        await self.wait_for(lambda: self.editor.editing and self.editor.field.buffer.cursor_position == 2)
        self.click(0, 1)
        await self.wait_for(lambda: self.editor.field.text == "=2B1*3")
        self.assertEqual(self.editor.field.buffer.cursor_position, 4)
        self.assertEqual(self.editor.grid.cursor, (0, 0))
        self.assertTrue(self.editor.app.layout.has_focus(self.editor.field))
        self.assertEqual(self.editor.sheet.raw((0, 0)), "=2*3")
        self.pipe.send_text("\x01")  # Replace the selected expression, keeping its formula marker.
        await self.wait_for(lambda: self.editor.field.buffer.selection_state is not None)
        self.click(0, 1)
        await self.wait_for(lambda: self.editor.field.text == "=B1")
        self.pipe.send_text("+1\r")
        await self.wait_for(lambda: not self.editor.editing)
        self.assertEqual(self.editor.sheet.value((0, 0)), 5)
        self.assertEqual(len(self.editor.sheet.undo_stack), 1)

    async def test_clicking_formula_bar_reference_reveals_it_without_moving_selection(self):
        self.editor.replace_sheet(Sheet({(0, 0): "=1e2+$M$46"}))
        # The formula bar starts at screen column 17, after the address and fx.
        await self.wait_for(lambda: "=1e2+$M$46" in self.rendered_text())
        self.pipe.send_text("\x1b[<0;23;3M\x1b[<0;23;3m")
        grid = self.editor.grid
        await self.wait_for(lambda: grid.inspections == ((45, 12, 45, 12),))
        self.assertIn(12, grid.widths)
        line = grid.get_line(grid.visible_rows.index((45, 0))+1)
        self.assertTrue(any("class:grid-reference" in fragment[0] for fragment in line))
        self.assertEqual(grid.cursor, (0, 0))
        self.assertFalse(self.editor.editing)
        self.assertFalse(self.editor.sheet.dirty)
        self.pipe.send_text("\x1b")
        await self.wait_for(lambda: not grid.inspections)
        self.assertEqual(grid.visible_rows[0], (0, 0))
        self.assertIn(0, grid.widths)

    async def test_editing_highlights_selected_formula_references_and_clears_on_cancel(self):
        self.editor.replace_sheet(Sheet({(0, 0): "=SUM(B2:C3)+$D$4"}))
        self.pipe.send_text("\x1bOQ\x1b[H" + "\x1b[1;2C"*16)
        grid = self.editor.grid
        await self.wait_for(lambda: grid.inspections == ((1, 1, 2, 2), (3, 3, 3, 3)))
        self.assertEqual(self.editor.field.text, "=SUM(B2:C3)+$D$4")
        self.assertTrue(self.editor.app.layout.has_focus(self.editor.field))
        self.pipe.send_text("\x1b")
        await self.wait_for(lambda: not self.editor.editing and not grid.inspections)
        self.assertTrue(self.editor.app.layout.has_focus(grid))
        self.assertFalse(self.editor.sheet.dirty)

    async def test_recent_submenu_reopens_sheet_and_honors_unsaved_prompt(self):
        config = self.config.resolve()
        path = Sheet({(0, 0): "Recent workbook"}).save(config / "recent.ssheet")
        self.editor.recent_menu.remember(path)
        self.editor.sheet.edit((0, 0), "Unsaved")
        self.pipe.send_text("\x1bf" + "\x1b[B"*3 + "\x1b[C")
        await self.wait_for(lambda: "recent.ssheet" in self.rendered_text())
        self.assertEqual(len(self.editor.menus.selected_menu), 3)
        self.pipe.send_text("\r")
        await self.wait_for(lambda: "Unsaved changes" in self.rendered_text())
        self.pipe.send_text("\x1b")
        await self.wait_for(lambda: not self.editor.busy)
        self.assertEqual(self.editor.sheet.raw((0, 0)), "Unsaved")
        self.assertTrue(self.editor.app.layout.has_focus(self.editor.grid))
        self.pipe.send_text("\x1bf" + "\x1b[B"*3 + "\r\r")
        await self.wait_for(lambda: "Unsaved changes" in self.rendered_text())
        self.pipe.send_text("\x1b[C\r")
        await self.wait_for(lambda: self.editor.sheet.path == path and not self.editor.busy)
        self.assertEqual(self.editor.sheet.raw((0, 0)), "Recent workbook")
        self.assertTrue(self.editor.app.layout.has_focus(self.editor.grid))

    async def test_formula_mouse_drag_and_headers_insert_evaluable_ranges(self):
        self.editor.replace_sheet(Sheet({(1, 1): "2", (2, 2): "3", (9999, 1): "4", (1, 255): "5"}))
        self.pipe.send_text("=SUM(")
        await self.wait_for(lambda: self.editor.field.text == "=SUM(")
        self.mouse(2, 2)
        self.mouse(1, 1, 32)
        await self.wait_for(lambda: "=SUM(B2:C3" in self.rendered_text())
        self.assertEqual(self.editor.field.text, "=SUM(B2:C3")
        self.assertEqual(self.editor.grid.drag_bounds, (1, 1, 2, 2))
        self.assertEqual(self.editor.sheet.raw((0, 0)), "")
        self.mouse(1, 1, release=True)
        await self.wait_for(lambda: self.editor.grid.reference == (1, 1, 2, 2))
        self.assertEqual(self.editor.field.text, "=SUM(B2:C3")
        self.pipe.send_text(",")
        await self.wait_for(lambda: self.editor.field.text.endswith(","))
        self.click(None, 1)
        await self.wait_for(lambda: self.editor.field.text == "=SUM(B2:C3,B:B")
        self.pipe.send_text(",")
        await self.wait_for(lambda: self.editor.field.text.endswith(","))
        self.click(1, None)
        await self.wait_for(lambda: self.editor.field.text == "=SUM(B2:C3,B:B,2:2")
        self.pipe.send_text(")\r")
        await self.wait_for(lambda: not self.editor.editing)
        self.assertEqual(self.editor.sheet.value((0, 0)), 18)
        self.assertIsNone(self.editor.grid.reference)

    async def test_formula_drag_updates_selected_text_and_undoes_as_one_edit(self):
        self.editor.replace_sheet(Sheet({(0, 0): "=SUM(100)+4"}))
        self.pipe.send_text("\x1bOQ" + "\x1b[D"*3 + "\x1b[1;2D"*3)
        buffer = self.editor.field.buffer
        await self.wait_for(lambda: buffer.document.selection_range() == (5, 8))
        self.mouse(1, 1)
        self.mouse(2, 2, 32)
        await self.wait_for(lambda: buffer.text == "=SUM(B2:C3)+4")
        self.mouse(3, 3, 32)
        await self.wait_for(lambda: buffer.text == "=SUM(B2:D4)+4")
        self.assertEqual(buffer.cursor_position, len("=SUM(B2:D4"))
        self.assertTrue(self.editor.app.layout.has_focus(self.editor.field))
        self.mouse(2, 3, release=True)
        await self.wait_for(lambda: self.editor.grid.reference == (1, 1, 2, 3))
        self.assertEqual(buffer.text, "=SUM(B2:D3)+4")
        self.pipe.send_text("\x1f")  # Undo the entire reference insertion.
        await self.wait_for(lambda: buffer.text == "=SUM(100)+4")
        self.assertEqual(self.editor.sheet.raw((0, 0)), "=SUM(100)+4")

    async def test_invalid_formula_drag_release_restores_draft(self):
        self.pipe.send_text("=SUM(100)\x1b[D")
        buffer = self.editor.field.buffer
        await self.wait_for(lambda: buffer.text == "=SUM(100)" and buffer.cursor_position == 8)
        self.mouse(1, 1)
        self.mouse(2, 2, 32)
        await self.wait_for(lambda: buffer.text == "=SUM(100B2:C3)")
        self.mouse(2, None, release=True)
        await self.wait_for(lambda: buffer.text == "=SUM(100)")
        self.assertEqual(buffer.cursor_position, 8)
        self.assertIsNone(self.editor.grid.drag_bounds)
        self.assertIsNone(self.editor.grid.reference)
        self.assertTrue(self.editor.app.layout.has_focus(self.editor.field))

    async def test_grid_drag_header_selection_and_nonformula_click(self):
        self.mouse(2, 2)
        self.mouse(1, 1, release=True)
        await self.wait_for(lambda: self.editor.grid.bounds == (1, 1, 2, 2))
        self.mouse(None, 2)
        self.mouse(None, 1, release=True)
        await self.wait_for(lambda: self.editor.grid.bounds == (0, 1, 9999, 2))
        self.click(1, None)
        await self.wait_for(lambda: self.editor.grid.bounds == (1, 0, 1, 255))
        self.pipe.send_text("Text")
        await self.wait_for(lambda: self.editor.field.text == "Text")
        target = self.editor.grid.cursor
        self.click(2, 2)
        await self.wait_for(lambda: not self.editor.editing and self.editor.grid.cursor == (2, 2))
        self.assertEqual(self.editor.sheet.raw(target), "Text")
        self.pipe.send_text("=SUM(")
        await self.wait_for(lambda: self.editor.field.text == "=SUM(")
        self.mouse(None, 1)
        self.mouse(None, 2, release=True)
        await self.wait_for(lambda: self.editor.field.text == "=SUM(B:C")
        self.pipe.send_text("\x1b")
        await self.wait_for(lambda: not self.editor.editing)
        self.assertIsNone(self.editor.grid.reference)
        self.assertEqual(self.editor.sheet.raw((2, 2)), "")

    async def test_formula_handle_previews_and_fills_down_then_undoes_one_edit(self):
        sheet = Sheet({(0, 0): "2", (1, 0): "3", (2, 0): "4", (0, 1): "=A1*2", (1, 1): "old"},
                      columns={0: ColumnProperties(10), 1: ColumnProperties(23)})
        self.editor.replace_sheet(sheet)
        await self.wait_for(lambda: self.editor.grid.widths.get(1) == 23)
        self.click(0, 1)
        await self.wait_for(lambda: "Drag ■ to fill" in self.rendered_text())
        self.mouse(0, 1, divider=True)
        self.mouse(2, 2, 32)
        await self.wait_for(lambda: "Fill B1:B3" in self.rendered_text())
        self.assertEqual(sheet.raw((1, 1)), "old")
        self.assertFalse(sheet.dirty)
        self.mouse(2, 2, release=True)
        await self.wait_for(lambda: sheet.raw((2, 1)) == "=A3*2")
        self.assertEqual(sheet.raw((1, 1)), "=A2*2")
        self.assertEqual(sheet.value((2, 1)), 8)
        self.assertEqual(self.editor.grid.bounds, (0, 1, 2, 1))
        self.assertTrue(self.editor.app.layout.has_focus(self.editor.grid))
        self.assertEqual(len(sheet.undo_stack), 1)
        self.pipe.send_text("\x1a")
        await self.wait_for(lambda: not sheet.dirty)
        self.assertEqual(sheet.raw((1, 1)), "old")

    async def test_formula_handle_cancel_and_fill_left(self):
        sheet = Sheet({(2, 2): "=C2+$A$1"})
        self.editor.replace_sheet(sheet)
        self.click(2, 2)
        await self.wait_for(lambda: "Drag ■ to fill" in self.rendered_text())
        self.mouse(2, 2, divider=True)
        self.mouse(2, 0, 32)
        await self.wait_for(lambda: "Fill A3:C3" in self.rendered_text())
        self.pipe.send_text("\x1b")
        await self.wait_for(lambda: self.editor.grid.fill_target is None)
        self.mouse(2, 0, release=True)
        await self.wait_for(lambda: self.editor.grid.cursor == (2, 0))
        self.assertFalse(sheet.dirty)
        self.click(2, 2)
        await self.wait_for(lambda: self.editor.grid.cursor == (2, 2))
        self.mouse(2, 2, divider=True)
        self.mouse(2, 0, release=True)
        await self.wait_for(lambda: sheet.raw((2, 0)) == "=A2+$A$1")
        self.assertEqual(sheet.raw((2, 1)), "=B2+$A$1")

    async def test_fill_down_and_right_shortcuts(self):
        sheet = Sheet({(0, 0): "=A$8+1", (0, 1): "=2+$A8"})
        self.editor.replace_sheet(sheet)
        self.pipe.send_text("\x1b[1;2C\x1b[1;2B\x04")
        await self.wait_for(lambda: sheet.raw((1, 1)) == "=2+$A9")
        self.assertEqual(sheet.raw((1, 0)), "=A$8+1")
        self.pipe.send_text("\x1b[1;2C\x12")
        await self.wait_for(lambda: sheet.raw((1, 2)) == "=C$8+1")
        self.assertEqual(sheet.raw((0, 1)), "=B$8+1")
        self.assertEqual(len(sheet.undo_stack), 2)

    async def test_drag_divider_previews_then_commits_once_without_editing_formula(self):
        self.pipe.send_text("=SUM(")
        await self.wait_for(lambda: self.editor.field.text == "=SUM(")
        edge = GUTTER + self.editor.grid.column_width
        self.pipe.send_text(f"\x1b[<0;{edge};4M\x1b[<32;{edge+4};4M")
        await self.wait_for(lambda: self.editor.grid.widths[0] == self.editor.grid.column_width+4)
        self.assertFalse(self.editor.sheet.dirty)
        self.pipe.send_text(f"\x1b[<0;{edge+5};4m")
        await self.wait_for(lambda: self.editor.sheet.column(0).width == self.editor.grid.column_width+5)
        self.assertEqual(self.editor.field.text, "=SUM(")
        self.assertTrue(self.editor.app.layout.has_focus(self.editor.field))
        self.assertEqual(len(self.editor.sheet.undo_stack), 1)

    async def test_format_columns_dialog_validation_apply_and_cancel(self):
        self.mouse(None, 1)
        self.mouse(None, 2, release=True)
        await self.wait_for(lambda: self.editor.grid.axis == "column")
        self.pipe.send_text("\x1b[20~")
        await self.wait_for(lambda: "Format columns  B:C" in self.rendered_text())
        self.pipe.send_text("1\r")
        await self.wait_for(lambda: "Enter 5" in self.rendered_text())
        self.assertFalse(self.editor.sheet.dirty)
        self.pipe.send_text("12\t\x1b[B\x1b[B\t\x1b[B\t\r")
        await self.wait_for(lambda: not self.editor.busy)
        props = ColumnProperties(12, "center", "decimal")
        self.assertEqual(self.editor.sheet.columns, {1: props, 2: props})
        self.assertTrue(self.editor.app.layout.has_focus(self.editor.grid))
        self.pipe.send_text("\x1b[20~")
        await self.wait_for(lambda: self.editor.busy)
        self.pipe.send_text("25\x1b")
        await self.wait_for(lambda: not self.editor.busy)
        self.assertTrue(self.editor.app.layout.has_focus(self.editor.grid))
        self.assertEqual(self.editor.sheet.columns, {1: props, 2: props})
        self.pipe.send_text("\x1a")
        await self.wait_for(lambda: not self.editor.sheet.dirty)

    async def test_auto_sum_and_live_selection_summary(self):
        editor = self.editor
        editor.sheet.edit_cells({(0, 0): "Label", (1, 0): "3", (2, 0): "=A2+2"}, (0, 0))
        editor.select_grid_range((0, 0), (2, 0), None, False)
        self.assertIn("Count 3   Sum 8   Average 4", editor.status())
        editor.sheet.edit((1, 0), "4")
        self.assertIn("Sum 10   Average 5", editor.status())
        editor.select((3, 0))
        editor.auto_sum()
        self.assertEqual(editor.sheet.raw((3, 0)), "=SUM(A2:A3)")
        editor.select_grid_range((1, 0), (2, 0), None, False)
        editor.auto_sum()
        self.assertIn("empty destination", editor.message)
        editor.select((3, 1))
        editor.auto_sum()
        self.assertEqual(editor.sheet.value((3, 1)), 10)
        editor.history(False)
        self.assertEqual(editor.sheet.raw((3, 1)), "")

    async def test_column_dialog_preserves_mixed_settings_when_only_width_changes(self):
        sheet = self.editor.sheet
        sheet.edit_columns({0: ColumnProperties(10, "center"), 1: ColumnProperties(12, "right", "decimal")}, (0, 0))
        override = Cell("0.5", CellProperties(number="percent", note="keep"))
        sheet.edit_data({(1, 1): override}, (0, 0))
        self.editor.select_grid_range((0, 0), (0, 1), None, False)
        self.pipe.send_text("\x1b[20~")
        await self.wait_for(lambda: "Mixed (keep)" in self.rendered_text())
        self.pipe.send_text("17\r")
        await self.wait_for(lambda: not self.editor.busy)
        self.assertEqual(sheet.column(0), ColumnProperties(17, "center"))
        self.assertEqual(sheet.column(1), ColumnProperties(17, "right", "decimal"))
        self.assertEqual(sheet.cell((1, 1)), override)
        self.editor.autofit()
        self.assertEqual(sheet.column(1).width, 9)
        self.assertEqual(sheet.column(1).alignment, "right")

    async def test_keyboard_mouse_and_formula_bar(self):
        self.pipe.send_text("12\t3\t=A1*B1\r")
        await self.wait_for(lambda: "36" in self.rendered_text())
        self.assertEqual(self.editor.grid.cursor, (1, 2))
        # Click the visible formula cell and inspect its source, then cancel a replacement.
        self.pipe.send_text("\x1b[<0;50;5M\x1b[<0;50;5m")
        await self.wait_for(lambda: self.editor.grid.cursor == (0, 2))
        self.pipe.send_text("\x1bOQ\x01=1+1\x1b")
        await self.wait_for(lambda: not self.editor.editing and "=A1*B1" in self.rendered_text())
        self.assertEqual(self.editor.sheet.raw((0, 2)), "=A1*B1")
        self.pipe.send_text("\x1b[3~\x1a")
        await self.wait_for(lambda: "Undid cell edit" in self.rendered_text())
        self.assertEqual(self.editor.sheet.value((0, 2)), 36.0)

    async def test_menu_returns_to_pending_formula_and_runs_insert_command(self):
        self.pipe.send_text("=2+2\x1b[21~")
        await self.wait_for(lambda: "New from template" in self.rendered_text())
        self.assertIn("Ctrl+S ", self.rendered_text())
        self.pipe.send_text("\x1b[C\x1b[C\x1b[C")
        await self.wait_for(lambda: "Image as color ASCII" in self.rendered_text())
        self.pipe.send_text("\x1b")
        await self.wait_for(lambda: self.editor.app.layout.has_focus(self.editor.field))
        self.assertEqual(self.editor.field.text, "=2+2")
        self.assertEqual(self.editor.sheet.raw((0, 0)), "")

        self.pipe.send_text("\x1br\x1b[B\r")
        await self.wait_for(lambda: "Image file path" in self.rendered_text())
        self.pipe.send_text("\x1b[21~\x1b")  # Menu shortcut is inactive while a dialog owns focus.
        await self.wait_for(lambda: not self.editor.busy and self.editor.app.layout.has_focus(self.editor.grid))
        self.assertEqual(self.editor.sheet.value((0, 0)), 4)

    async def test_save_open_and_scroll_to_last_cell(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "book"
            path = target.with_suffix(".ssheet")
            self.pipe.send_text("Summary\x13")
            await self.wait_for(lambda: "Save sheet" in self.rendered_text())
            self.pipe.send_text("\x01" + str(target) + "\r")
            await self.wait_for(lambda: path.exists() and not self.editor.busy)
            self.assertEqual(load_sheet(path).raw((0, 0)), "Summary")
            self.pipe.send_text("\x07")
            await self.wait_for(lambda: "Go to cell" in self.rendered_text())
            self.pipe.send_text("\x01IV10000\r")
            await self.wait_for(lambda: "IV10000" in self.rendered_text() and not self.editor.busy)
            self.pipe.send_text("Reached\r")
            await self.wait_for(lambda: "Reached" in self.rendered_text())
            self.assertEqual(self.editor.grid.cursor, (9999, 255))
            self.assertIsNotNone(self.editor.sheet.cells.get((9999, 255)))
            self.pipe.send_text("\x0f")
            await self.wait_for(lambda: "Open sheet" in self.rendered_text())
            self.pipe.send_text(str(path) + "\r")
            await self.wait_for(lambda: "Unsaved changes" in self.rendered_text())
            self.pipe.send_text("\x1b[C\r")  # Discard.
            await self.wait_for(lambda: "Opened book.ssheet" in self.rendered_text())
            self.assertEqual(self.editor.sheet.cells, {(0, 0): "Summary"})

    async def test_range_clipboard_undo_and_find_next(self):
        self.editor.replace_sheet(Sheet({(0, 0): "Alpha Alpha", (0, 1): "=2*3"}))
        self.pipe.send_text("\x1b[1;2C\x02\x03\x1b[B\x1b[D\x16")  # Select A1:B1, bold, copy, paste to A2.
        await self.wait_for(lambda: self.editor.sheet.raw((1, 1)) == "=2*3")
        self.assertTrue(self.editor.sheet.cell((1, 1)).properties.bold)
        self.assertEqual(self.editor.sheet.value((1, 1)), 6.0)
        self.pipe.send_text("\x1a")
        await self.wait_for(lambda: "Undid cell edit" in self.rendered_text())
        self.assertEqual(self.editor.sheet.raw((1, 0)), "")
        self.assertEqual(self.editor.sheet.raw((1, 1)), "")
        self.pipe.send_text("\x06")
        await self.wait_for(lambda: "Case sensitive" in self.rendered_text())
        self.pipe.send_text("Alpha\r\r\r")
        await self.wait_for(lambda: "A1 at character 1" in self.rendered_text())
        self.pipe.send_text("\x1bOR")
        await self.wait_for(lambda: "A1 at character 7" in self.rendered_text())

    async def test_multi_cell_cut_replaces_both_previous_clipboards(self):
        editor = self.editor
        sheet = Sheet({(0, 0): "old", (1, 0): "Pens", (1, 1): "=2+3", (2, 0): "Paper", (5, 3): "clear"},
                      properties={(1, 1): CellProperties(bold=True, note="keep")})
        editor.replace_sheet(sheet)
        before = sheet.snapshot()
        self.pipe.send_text("\x03\x1bOQ\x01\x03\x1b")  # Copy A1, then copy its text in the formula bar.
        await self.wait_for(lambda: not editor.editing and editor.app.clipboard.get_data().text == "old")
        self.mouse(1, 0)
        self.mouse(2, 1, release=True)
        await self.wait_for(lambda: editor.grid.bounds == (1, 0, 2, 1))
        self.pipe.send_text("\x18")
        await self.wait_for(lambda: "Cut A2:B3" in self.rendered_text())
        self.assertEqual(sheet.occupied(), {(0, 0), (5, 3)})
        text = "Pens\t=2+3\nPaper\t"
        self.assertEqual(editor.app.clipboard.get_data().text, text)
        self.click(4, 2)
        self.pipe.send_text("\x16")
        await self.wait_for(lambda: sheet.raw((4, 2)) == "Pens")
        self.assertEqual(sheet.cell((4, 3)), Cell("=2+3", CellProperties(bold=True, note="keep")))
        self.assertEqual(sheet.raw((5, 2)), "Paper")
        self.assertEqual(sheet.cell((5, 3)), Cell())
        self.pipe.send_text("\x1a\x1a")
        await self.wait_for(lambda: sheet.snapshot() == before)
        self.pipe.send_text("\x1bOQ\x01\x16")
        await self.wait_for(lambda: editor.field.text == text)

    async def test_terminal_echo_of_cut_preserves_rich_single_column_and_external_paste(self):
        editor = self.editor
        styled = Cell("one", CellProperties(italic=True, note="metadata"))
        editor.sheet.edit_data({(0, 0): styled, (1, 0): Cell("two")}, (0, 0))
        editor.select((1, 0), extend=True)
        editor.copy(cut=True)
        editor.select((0, 2))
        self.pipe.send_text("\x1b[200~one\r\ntwo\x1b[201~")
        await self.wait_for(lambda: editor.sheet.raw((1, 2)) == "two")
        self.assertEqual(editor.sheet.cell((0, 2)), styled)
        self.assertFalse(editor.editing)
        self.pipe.send_text("\x1b[200~fresh\tdata\r\n3\t4\x1b[201~")
        await self.wait_for(lambda: editor.sheet.raw((1, 3)) == "4")
        self.assertEqual(editor.sheet.cell((0, 2)), Cell("fresh"))

    async def test_recovered_sheet_stays_unsaved_and_preserves_original(self):
        original = self.config / "original.ssheet"
        source = Sheet({(0, 0): "Saved"})
        source.save(original)
        self.editor.replace_sheet(source)
        source.edit((0, 0), "Recovered")
        self.editor.autosave_once()
        snapshot = self.editor.recovery.path(self.editor.tabs[0].recovery)
        self.editor.replace_sheet(Sheet())  # Simulate restarting after an interrupted session.
        self.editor.start(self.editor.recover)
        await self.wait_for(lambda: "original.ssheet" in self.rendered_text())
        self.pipe.send_text("\r")
        await self.wait_for(lambda: self.editor.sheet.raw((0, 0)) == "Recovered")
        self.assertTrue(self.editor.sheet.dirty)
        self.assertIsNone(self.editor.sheet.path)
        self.assertEqual(load_sheet(original).raw((0, 0)), "Saved")
        recovered = self.config / "restored.ssheet"
        self.pipe.send_text("\x13")
        await self.wait_for(lambda: "Save sheet" in self.rendered_text())
        self.pipe.send_text("\x01" + str(recovered) + "\r")
        await self.wait_for(lambda: recovered.exists() and not self.editor.busy)
        self.assertFalse(snapshot.exists())

    async def test_open_path_completion_and_atomic_replace_all(self):
        path = self.config / "quarter.ssheet"
        canonical = Sheet({(0, 0): "Sample", (1, 0): "Second sample"}).save(path)
        self.pipe.send_text("\x0f")
        await self.wait_for(lambda: "Open sheet" in self.rendered_text())
        self.pipe.send_text(str(path)[:-5] + "\t")
        await self.wait_for(lambda: self.editor.app.current_buffer.text == str(path))
        self.pipe.send_text("\r")
        await self.wait_for(lambda: self.editor.sheet.path == canonical)
        self.pipe.send_text("\x1b[19~")  # F8
        await self.wait_for(lambda: "Replace with" in self.rendered_text())
        self.pipe.send_text("sample\rFinal\r\r\t\x1b[C\r")
        await self.wait_for(lambda: "Replaced 2 occurrences in 2 cells" in self.rendered_text())
        self.assertEqual(self.editor.sheet.raw((1, 0)), "Second Final")
        self.pipe.send_text("\x1a")
        await self.wait_for(lambda: not self.editor.sheet.dirty)
