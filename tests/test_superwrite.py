import asyncio
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock
from weakref import ref

from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.data_structures import Size
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.layout.processors import TransformationInput
from prompt_toolkit.layout.screen import Transparent

from superwrite.app import SuperWrite, WordWrapProcessor
from superwrite.formats import export_document, load_document, save_document, to_html, to_markdown, to_rtf
from superwrite.model import Page, Paragraph, RichDocument, TextStyle
from superwrite.objects import DocumentObject


class DocumentTests(unittest.TestCase):
    def test_edit_split_join_and_undo_restore_rich_state(self):
        doc = RichDocument("One\nTwo")
        doc.format_text(0, 3, bold=True)
        doc.format_paragraph(4, 7, kind="heading1")
        before = doc.state()
        doc.replace(2, 5, "x\ny\nz")
        self.assertEqual(len(doc.styles), len(doc.text))
        self.assertEqual(len(doc.paragraphs), doc.text.count("\n") + 1)
        self.assertTrue(doc.undo())
        self.assertEqual(doc.state(), before)
        self.assertTrue(doc.redo())
        self.assertEqual(doc.text, "Onx\ny\nzwo")

    def test_search_whole_word_literal_case_and_wrap(self):
        doc = RichDocument("cat scatter CAT a.b")
        self.assertEqual(doc.find("cat", 3, whole=True), (12, 15))
        self.assertEqual(doc.find("cat", len(doc.text), case=True, whole=True), (0, 3))
        self.assertEqual(doc.find("a.b"), (16, 19))
        self.assertIsNone(doc.find("a?b"))

    def test_search_wraps_over_caret_without_inventing_a_word_boundary(self):
        self.assertEqual(RichDocument("alpha").find("alpha", start=2), (0, 5))
        self.assertIsNone(RichDocument("alphabet").find("alpha", start=5, whole=True))

    def test_whole_word_search_and_replace_accept_punctuation(self):
        doc = RichDocument("Use C++ or XC++ here.")
        self.assertEqual(doc.find("C++", whole=True), (4, 7))
        self.assertEqual(doc.replace_all("C++", "Rust", whole=True), 1)
        self.assertEqual(doc.text, "Use Rust or XC++ here.")

    def test_replace_all_is_one_undo_and_preserves_styles(self):
        doc = RichDocument("red blue red")
        doc.format_text(9, 12, italic=True)
        before = doc.state()
        self.assertEqual(doc.replace_all("red", "green"), 2)
        self.assertEqual(doc.text, "green blue green")
        self.assertTrue(doc.styles[-1].italic)
        doc.undo()
        self.assertEqual(doc.state(), before)

    def test_bookmarks_track_edits_and_undo(self):
        doc = RichDocument("abcdef")
        doc.bookmarks = {"first": 1, "middle": 3, "last": 6}
        doc.replace(2, 5, "z")
        self.assertEqual(doc.bookmarks, {"first": 1, "middle": 2, "last": 4})
        doc.undo()
        self.assertEqual(doc.bookmarks["middle"], 3)

    def test_pagination_headers_notes_hard_breaks_and_alignment(self):
        doc = RichDocument("Centered\nFirst\fSecond")
        doc.page = Page(40, 20, 4, 4, 2, 2, "Header {page}/{pages}", "Footer {page}")
        doc.paragraphs[0] = Paragraph(align="center")
        doc.notes = ["A note"]
        pages, rows = doc.paginate()
        self.assertEqual(len(pages), 2)
        self.assertIn("Header 1/2", pages[0])
        self.assertIn("Footer 2", pages[1])
        self.assertIn("[1] A note", pages[1])
        self.assertEqual(len(rows), 2)
        self.assertTrue(pages[0].splitlines()[3].startswith(" " * 16))
        self.assertTrue(all(len(p.split("\n")) == 20 for p in pages))

    def test_page_validation(self):
        for page in (Page(left=-1), Page(width=29), Page(left=39, right=39), Page(top=29, bottom=29)):
            with self.assertRaises(ValueError):
                page.validate()

    def test_merge_retains_rich_styles_and_does_not_touch_template(self):
        doc = RichDocument("Hello {{name}}\n{{city}}")
        doc.format_text(6, 14, bold=True)
        before = doc.state()
        results = doc.merge([{"name": "Zoë", "city": "Paris"}, {"name": "Lee", "city": "Tokyo"}])
        self.assertEqual(results[0].text, "Hello Zoë\nParis")
        self.assertTrue(results[0].styles[6].bold)
        self.assertTrue(results[0].dirty)
        self.assertEqual(doc.state(), before)
        with self.assertRaises(ValueError):
            doc.merge([{"name": "Ada"}])

    def test_native_validation_rejects_bad_ranges_and_paragraphs(self):
        data = RichDocument("abc").to_dict()
        data["runs"][0]["end"] = 90
        with self.assertRaises(ValueError):
            RichDocument.from_dict(data)
        data = RichDocument("abc").to_dict()
        data["paragraphs"][0]["align"] = "sideways"
        with self.assertRaises(ValueError):
            RichDocument.from_dict(data)


class FormatTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def rich(self):
        doc = RichDocument("Résumé 😀\nHello <world> & friends\nName\tAmount\nTea\t12.50")
        doc.format_text(0, 8, bold=True, italic=True, underline=True, size=18)
        doc.paragraphs[0] = Paragraph(kind="heading1", align="center")
        doc.paragraphs[2:] = [Paragraph(kind="table"), Paragraph(kind="table")]
        doc.title, doc.author = "Test & title", "Zoë"
        return doc

    def test_native_complete_round_trip_backup_and_dirty_state(self):
        doc = self.rich()
        doc.notes, doc.comments, doc.bookmarks = ["Note"], ["Comment"], {"start": 0}
        path = self.root / "sample.twp"
        save_document(doc, path)
        self.assertFalse(doc.dirty)
        self.assertEqual(load_document(path).state(), doc.state())
        original = path.read_bytes()
        doc.replace(len(doc.text), len(doc.text), "!")
        save_document(doc, path)
        backup = Path(str(path)+".bak")
        self.assertEqual(backup.read_bytes(), original)
        restored = load_document(backup)
        self.assertTrue(restored.dirty)
        self.assertEqual(restored.text, self.rich().text)
        self.assertEqual(load_document(path).text, doc.text)

    def test_export_formats_have_readable_unicode_and_tables(self):
        doc = self.rich()
        html = to_html(doc)
        self.assertIn("&lt;world&gt; &amp; friends", html)
        self.assertIn("<table>", html)
        self.assertIn("<strong>", html)
        self.assertIn("# ", to_markdown(doc))
        rtf = to_rtf(doc)
        self.assertTrue(rtf.startswith(r"{\rtf1"))
        self.assertIn(r"\u-10179?\u-8704?", rtf)
        for ext in (".txt", ".md", ".html", ".rtf", ".prn", ".docx"):
            path = export_document(doc, self.root / ("sample" + ext))
            self.assertGreater(path.stat().st_size, 20)
        self.assertTrue(doc.dirty)  # Exporting is not a native save.

    def test_docx_round_trip_text_styles_paragraphs_and_table(self):
        doc = self.rich()
        path = export_document(doc, self.root / "sample.docx")
        other = load_document(path)
        self.assertEqual(other.text, doc.text)
        self.assertTrue(other.styles[0].bold)
        self.assertTrue(other.styles[0].italic)
        self.assertEqual(other.styles[0].size, 18)
        self.assertEqual(other.paragraphs[0].kind, "heading1")
        self.assertEqual(other.paragraphs[-1].kind, "table")
        self.assertEqual(other.title, doc.title)

    def test_plain_text_bom_newlines_and_unsupported_legacy_format(self):
        path = self.root / "plain.txt"
        path.write_bytes(b"\xef\xbb\xbfFirst\r\nSecond\rThird")
        self.assertEqual(load_document(path).text, "First\nSecond\nThird")
        with self.assertRaisesRegex(ValueError, "Legacy"):
            load_document(self.root / "legacy.wpd")

    def test_export_failure_does_not_modify_existing_document(self):
        path = self.root / "existing.twp"
        path.write_text("original", encoding="utf-8")
        with self.assertRaises(ValueError):
            export_document(self.rich(), path)
        self.assertEqual(path.read_text(encoding="utf-8"), "original")

    def test_page_break_and_dynamic_page_numbers_export_to_docx_rtf(self):
        from zipfile import ZipFile
        doc = RichDocument("First\fSecond")
        doc.page = replace(doc.page, header="Page {page} of {pages}", footer="{page}/{pages}")
        path = export_document(doc, self.root / "pages.docx")
        with ZipFile(path) as archive:
            self.assertIn('w:type="page"', archive.read("word/document.xml").decode())
            header = archive.read("word/header1.xml").decode()
            self.assertIn("NUMPAGES", header)
            self.assertIn('w:instr="PAGE"', header)
        rtf = to_rtf(doc)
        self.assertIn(r"\page ", rtf)
        self.assertIn("NUMPAGES", rtf)
        self.assertNotIn(r"\{page\}", rtf)
        self.assertEqual(load_document(path).text, doc.text)

    def test_docx_soft_returns_keep_native_document_invariants(self):
        from docx import Document
        source = Document()
        paragraph = source.add_paragraph()
        paragraph.add_run("First\nSecond").bold = True
        source.add_paragraph("Third")
        path = self.root / "soft-returns.docx"
        source.save(str(path))
        result = load_document(path)
        self.assertEqual(result.text, "First\nSecond\nThird")
        self.assertEqual(len(result.paragraphs), 3)
        self.assertEqual(len(result.styles), len(result.text))
        self.assertTrue(result.styles[result.text.index("Second")].bold)
        save_document(result, self.root / "soft-returns.twp")
        self.assertEqual(load_document(self.root / "soft-returns.twp").state(), result.state())

    def test_docx_missing_page_settings_use_defaults_and_keep_explicit_values(self):
        from docx import Document
        from docx.shared import Inches

        dimensions = {
            "page_width": ("width", 9, 90), "page_height": ("height", 11, 66),
            "left_margin": ("left", 1, 10), "right_margin": ("right", 1, 10),
            "top_margin": ("top", .5, 3), "bottom_margin": ("bottom", .5, 3),
        }
        for omitted in [tuple(dimensions)] + [(name,) for name in dimensions]:
            with self.subTest(omitted=omitted):
                source = Document()
                source.add_paragraph("Page settings may be omitted in DOCX.")
                section = source.sections[0]
                expected = Page(header="Keep header", footer="Keep footer")
                section.header.paragraphs[0].text = expected.header
                section.footer.paragraphs[0].text = expected.footer
                for name, (field, inches, units) in dimensions.items():
                    setattr(section, name, None if name in omitted else Inches(inches))
                    if name not in omitted:
                        expected = replace(expected, **{field: units})
                path = self.root / "missing-page-settings.docx"
                source.save(str(path))
                result = load_document(path)
                self.assertEqual(result.page, expected)
                self.assertEqual(result.text, "Page settings may be omitted in DOCX.")


class ApplicationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pipe_context = create_pipe_input()
        self.pipe = self.pipe_context.__enter__()
        self.editor = SuperWrite(config_dir=self.tmp.name, input=self.pipe, output=DummyOutput())

    async def asyncTearDown(self):
        self.pipe_context.__exit__(None, None, None)
        self.tmp.cleanup()

    async def test_recent_document_opens_and_reuses_the_existing_tab(self):
        editor = self.editor
        path = Path(self.tmp.name).resolve() / "notes.txt"
        path.write_text("Saved notes", encoding="utf-8")
        await editor.open(path)
        self.assertEqual(editor.recent_menu.recent.paths, [path])
        editor.insert("new ")
        editor.switch(0)
        await editor.open(path)
        self.assertEqual(len(editor.documents), 2)
        self.assertEqual(editor.doc.text, "new Saved notes")

    async def test_resize_with_dialog_restores_background_to_every_edge(self):
        class ResizableOutput(DummyOutput):
            size = Size(rows=35, columns=100)

            def get_size(self):
                return self.size

        output = ResizableOutput()
        app = SuperWrite(config_dir=self.tmp.name, input=self.pipe, output=output)
        theme = app.theme()
        app.insert("The document survives resizing and popup dismissal.")
        cursor = app.editor.buffer.cursor_position
        task = asyncio.create_task(app.app.run_async())

        async def wait_for_render(predicate):
            async def wait():
                while not predicate():
                    await asyncio.sleep(.01)
            await asyncio.wait_for(wait(), 3)

        def painted_screen():
            screen = app.app.renderer.last_rendered_screen
            assert screen is not None
            for y in range(output.size.rows):
                for x in range(output.size.columns):
                    cell = screen.data_buffer[y][x]
                    self.assertNotEqual(cell.style.strip(), Transparent)
                    self.assertTrue(theme.get_attrs_for_style_str(cell.style).bgcolor,
                                    f"Unpainted background at {x}, {y}")

        try:
            await wait_for_render(lambda: app.app.renderer.last_rendered_screen is not None)
            self.pipe.send_text("\x1bOP")  # F1 guide
            await wait_for_render(lambda: app.dialog_depth == 1)
            for columns, rows in ((62, 20), (35, 12), (100, 35)):
                output.size = Size(rows=rows, columns=columns)
                app.app._on_resize()
                painted_screen()
            self.pipe.send_text("\x1b")
            await wait_for_render(lambda: app.dialog_depth == 0)
            app.app._on_resize()
            painted_screen()
            self.assertEqual(app.editor.buffer.cursor_position, cursor)
            self.assertEqual(app.doc.text, "The document survives resizing and popup dismissal.")
            self.assertTrue(app.app.layout.has_focus(app.editor))
        finally:
            app.app.exit()
            await task

    async def test_popup_dismissal_restores_painted_workspace(self):
        app = self.editor
        app.insert("Keep this document and its cursor.")
        task = asyncio.create_task(app.app.run_async())

        async def wait_for_render(predicate):
            async def wait():
                while not predicate():
                    await asyncio.sleep(.01)
            await asyncio.wait_for(wait(), 3)

        def screen_cells():
            screen = app.app.renderer.last_rendered_screen
            assert screen is not None
            size = app.app.output.get_size()
            return tuple((screen.data_buffer[y][x].char, screen.data_buffer[y][x].style)
                         for y in range(size.rows) for x in range(size.columns))

        try:
            await wait_for_render(lambda: app.app.renderer.last_rendered_screen is not None)
            baseline = screen_cells()
            # Unpainted cells retain the terminal's old color until a popup
            # covers them, then change color when that popup is removed.
            self.assertTrue(all(style.strip() != Transparent for _, style in baseline))
            cursor = app.editor.buffer.cursor_position
            for dismiss in ("\x1b", "\t\r", "mouse"):
                with self.subTest(dismiss=dismiss):
                    self.pipe.send_text("\x1bOP")  # F1 guide
                    await wait_for_render(lambda: app.dialog_depth == 1 and screen_cells() != baseline)
                    if dismiss == "mouse":
                        screen = app.app.renderer.last_rendered_screen
                        assert screen is not None
                        for y in range(app.app.output.get_size().rows):
                            line = "".join(screen.data_buffer[y][x].char
                                           for x in range(app.app.output.get_size().columns))
                            x = line.find("Close")
                            if x >= 0:
                                # SGR mouse press/release on the actual rendered button.
                                self.pipe.send_text(f"\x1b[<0;{x+1};{y+1}M\x1b[<0;{x+1};{y+1}m")
                                break
                        else:
                            self.fail("Guide Close button was not rendered")
                    else:
                        self.pipe.send_text(dismiss)
                    await wait_for_render(lambda: app.dialog_depth == 0 and screen_cells() == baseline)
                    self.assertTrue(app.app.layout.has_focus(app.editor))
                    self.assertEqual(app.editor.buffer.cursor_position, cursor)
                    self.assertEqual(app.doc.text, "Keep this document and its cursor.")
            self.pipe.send_text("\x1bf")  # File menu
            await wait_for_render(lambda: app.app.layout.has_focus(app.menus.window) and screen_cells() != baseline)
            self.pipe.send_text("\x1b")
            await wait_for_render(lambda: app.app.layout.has_focus(app.editor) and screen_cells() == baseline)
            self.pipe.send_text(" Editing works.")
            await wait_for_render(lambda: app.doc.text.endswith(" Editing works."))
        finally:
            app.app.exit()
            await task

    async def test_keyboard_editing_selection_styles_undo_tab_and_italic(self):
        task = asyncio.create_task(self.editor.app.run_async())
        try:
            await asyncio.sleep(.08)
            self.pipe.send_text("Hello")
            await asyncio.sleep(.08)
            self.pipe.send_text("\x01\x02")  # select all, bold
            await asyncio.sleep(.08)
            self.assertTrue(all(s.bold for s in self.editor.doc.styles))
            self.pipe.send_text("\x1b[C\tWorld")  # right, tab, type
            await asyncio.sleep(.08)
            self.assertEqual(self.editor.doc.text, "Hello\tWorld")
            self.pipe.send_text("\x1bi!")  # Alt+I, then text
            await asyncio.sleep(.15)
            self.assertTrue(self.editor.doc.styles[-1].italic)
            self.pipe.send_text("\x1b[19~")  # F8 replace dialog
            await asyncio.sleep(.1)
            self.assertEqual(self.editor.dialog_depth, 1)
            cancel = self.editor.dialog_cancel
            self.assertIsNotNone(cancel)
            assert cancel is not None
            cancel()
            await asyncio.sleep(.05)
        finally:
            self.editor.app.exit()
            await task

    async def test_keyboard_edits_repeated_characters_at_the_caret(self):
        app = self.editor
        app.insert("aaa")
        app.doc.format_text(0, 1, bold=True)
        app.doc.format_text(1, 2, italic=True)
        app.doc.bookmarks["middle"] = 1
        app.sync(2)
        task = asyncio.create_task(app.app.run_async())
        try:
            await asyncio.sleep(.08)
            self.pipe.send_text("\x7f")  # Remove the middle character.
            await asyncio.sleep(.08)
            self.assertEqual(app.doc.text, "aa")
            self.assertEqual([(s.bold, s.italic) for s in app.doc.styles], [(True, False), (False, False)])
            self.pipe.send_text("\x1b[200~a\x1b[201~")  # Bracketed terminal paste at the caret.
            await asyncio.sleep(.08)
            self.assertEqual(app.doc.text, "aaa")
            self.assertEqual(app.doc.bookmarks["middle"], 2)
            self.assertEqual([style.bold for style in app.doc.styles], [True, True, False])
            self.pipe.send_text("\x1a")
            await asyncio.sleep(.08)
            self.assertEqual(app.doc.text, "aa")
            self.assertFalse(app.editor.buffer._undo_stack)
        finally:
            app.app.exit()
            await task

    async def test_closing_object_document_releases_rendered_layout(self):
        app = self.editor
        app.show_object(DocumentObject(text="Callout"))
        content = app.canvas.create_content(64, 24)
        layout_ref = ref(app.canvas.document_layout())
        app.doc.mark_saved()
        self.assertTrue(await app.close())
        self.assertIsNone(app.selected_object)
        self.assertIsNone(layout_ref())
        self.assertTrue(content.get_line(0))  # Cached content tolerates a released layout.

    async def test_identical_tab_text_has_independent_styles_and_releases_closed_document(self):
        app = self.editor
        app.insert("Identical")
        app.doc.mark_saved()
        closed = ref(app.doc)
        old_content = app.editor.create_content(64, 24)
        self.assertNotIn("bold", old_content.get_line(0)[0][0])

        other = RichDocument("Identical")
        other.format_text(0, len(other.text), bold=True)
        app.documents.append(other)
        app.switch(1)
        self.assertIn("bold", app.editor.create_content(64, 24).get_line(0)[0][0])
        app.switch(0)

        app.true_render()
        viewport = app.raster.viewport
        cached_frame = viewport.create_content(64, 24)
        viewport.zoom(1)
        viewport.create_content(64, 24)
        assert app.raster_pages is not None
        pages = ref(app.raster_pages)
        self.assertTrue(await app.close())
        self.assertIsNone(closed())
        self.assertIsNone(pages())
        self.assertEqual(cached_frame.get_line(0), [])

    async def test_rich_clipboard_typeover_and_undo(self):
        app = self.editor
        app.insert("Alpha")
        app.select_all()
        app.toggle_style("bold")
        app.copy()
        app.editor.buffer.exit_selection()
        app.editor.buffer.cursor_position = len(app.doc.text)
        app.paste()
        self.assertEqual(app.doc.text, "AlphaAlpha")
        self.assertTrue(app.doc.styles[-1].bold)
        app.undo()
        self.assertEqual(app.doc.text, "Alpha")
        app.editor.buffer.cursor_position = 0
        app.toggle_overwrite()
        app.insert("Z", overwrite=app.overwrite)
        self.assertEqual(app.doc.text, "Zlpha")

    async def test_autosave_and_recovery_leave_original_untouched(self):
        app = self.editor
        path = Path(self.tmp.name) / "original.twp"
        app.insert("Original")
        save_document(app.doc, path)
        app.insert(" changed")
        app.autosave_once()
        recovery = app.recovery_path(app.doc)
        self.assertEqual(load_document(recovery).text, "Original changed")
        self.assertEqual(load_document(path).text, "Original")
        app.choose = AsyncMock(return_value=str(recovery))
        await app.recover()
        self.assertIsNone(app.doc.path)
        self.assertTrue(app.doc.dirty)
        app.form = AsyncMock(return_value=("Discard", []))
        await app.close()
        self.assertFalse(recovery.exists())
        self.assertEqual(load_document(path).text, "Original")

    async def test_recovery_is_per_session_and_undo_clears_only_own_snapshot(self):
        app = self.editor
        path = save_document(app.doc, Path(self.tmp.name) / "shared.twp")
        other = SuperWrite([load_document(path)], config_dir=self.tmp.name, input=self.pipe, output=DummyOutput())
        app.insert("First")
        other.insert("Second")
        app.autosave_once()
        other.autosave_once()
        first = app.recovery_path(app.doc)
        second = other.recovery_path(other.doc)
        self.assertNotEqual(first, second)
        self.assertEqual(load_document(first).text, "First")
        app.undo()
        app.autosave_once()
        self.assertFalse(first.exists())
        self.assertEqual(load_document(second).text, "Second")

    async def test_recovery_cleanup_cannot_delete_a_saved_document(self):
        app = self.editor
        app.insert("Keep this")
        app.autosave_once()
        snapshot = app.recovery_path(app.doc)
        app.form = AsyncMock(side_effect=[("OK", [str(snapshot)]), ("Replace", [])])
        self.assertTrue(await app.save())
        self.assertNotEqual(app.recovery_path(app.doc), snapshot)
        app.autosave_once()
        await app.close()
        self.assertEqual(load_document(snapshot).text, "Keep this")

    async def test_table_math_and_sort_preserve_formats(self):
        app = self.editor
        app.insert_table([["Item", "Price"], ["Tea", "1.25"], ["Cake", "2.75"]])
        app.form = AsyncMock(return_value=("OK", ["2"]))
        await app.table_total()
        self.assertIn("Total\t4.00", app.doc.text)
        app.undo()
        self.assertNotIn("Total", app.doc.text)
        app.doc.format_text(0, 4, bold=True)
        app.doc.bookmarks["heading"] = 2
        app.doc.add_object(DocumentObject(anchor=3))
        app.choose = AsyncMock(return_value=False)
        await app.sort()
        self.assertTrue(app.doc.text.startswith("Cake"))
        start = app.doc.text.index("Item")
        self.assertTrue(app.doc.styles[start].bold)
        self.assertEqual(app.doc.bookmarks["heading"], start+2)
        self.assertEqual(app.doc.objects[0].anchor, start+3)

    async def test_macro_playback_is_atomic_and_invalid_macro_rolls_back(self):
        app = self.editor
        app.macros = {"signature": [["edit", 0, 0, "Regards", {}], ["paragraph", {"align": "right"}]]}
        app.choose = AsyncMock(return_value="signature")
        await app.play_macro()
        self.assertEqual(app.doc.text, "Regards")
        self.assertEqual(app.doc.paragraphs[0].align, "right")
        app.undo()
        self.assertEqual(app.doc.text, "")
        app.macros["signature"].append(["invalid"])
        before = app.doc.state()
        with self.assertRaises(ValueError):
            await app.play_macro()
        self.assertEqual(app.doc.state(), before)

    async def test_cancelled_quit_preserves_all_documents(self):
        app = self.editor
        app.insert("First unsaved")
        app.new()
        app.insert("Second unsaved")
        app.form = AsyncMock(side_effect=[("Discard", []), None])
        await app.quit()
        self.assertEqual(len(app.documents), 2)
        self.assertEqual(app.documents[0].text, "First unsaved")

    async def test_csv_validation(self):
        path = Path(self.tmp.name) / "merge.csv"
        path.write_text("name,city\nAda,London\nZoë,Paris\n", encoding="utf-8")
        headers, records = self.editor.csv_records(path)
        self.assertEqual(headers, ["name", "city"])
        self.assertEqual(records[1]["name"], "Zoë")
        path.write_text("name,city\nAda\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.editor.csv_records(path)

    async def test_word_wrap_preserves_text_and_cursor_mapping(self):
        app = self.editor
        text = "one two three four"
        app.insert(text)
        ti = TransformationInput(app.editor, app.editor.buffer.document, 0, lambda i: i,
                                 [("", text)], 10, 10)
        result = WordWrapProcessor(app).apply_transformation(transformation_input=ti)
        display = "".join(fragment[1] for fragment in result.fragments)
        self.assertEqual(display[:10], "one two   ")
        self.assertEqual(display[10:], "three four")
        for index in range(len(text)+1):
            self.assertEqual(result.display_to_source(result.source_to_display(index)), index)
        self.assertEqual(app.doc.text, text)

    async def test_spaces_before_letter_advance_caret_across_soft_wraps(self):
        app = self.editor
        width = len(app.ruler())
        task = asyncio.create_task(app.app.run_async())

        async def wait_for_render(text, cursor, previous=None):
            async def wait():
                while True:
                    screen = app.app.renderer.last_rendered_screen
                    if (screen is not None and screen is not previous and app.doc.text == text
                            and app.editor.buffer.cursor_position == cursor):
                        return screen
                    await asyncio.sleep(.01)
            return await asyncio.wait_for(wait(), 3)

        try:
            screen = await wait_for_render("", 0)
            self.pipe.send_text("Z\x1b[D")  # Type a letter and move left.
            screen = await wait_for_render("Z", 0, screen)
            origin = screen.get_cursor_position(app.editor_window)
            previous_count = 0
            for count in (width - 1, width, width + 1, 2 * width, 2 * width + 1):
                self.pipe.send_text(" " * (count - previous_count))
                screen = await wait_for_render(" " * count + "Z", count, screen)
                previous_count = count
                with self.subTest(count=count):
                    caret = screen.get_cursor_position(app.editor_window)
                    self.assertEqual((caret.y - origin.y, caret.x - origin.x), divmod(count, width))
                    self.assertEqual(screen.data_buffer[caret.y][caret.x].char, "Z")
        finally:
            app.app.exit()
            await task

    async def test_recorded_macro_replays_cursor_moves_and_selected_formatting(self):
        app = self.editor
        app.recording = "test"
        app.insert("Hello")
        app.editor.buffer.cursor_position = 0
        app.insert("A ")
        app.select_all()
        app.toggle_style("italic")
        expected = app.doc.state()
        app.macros["test"] = list(app.recorded)
        app.recording = None
        app.new()
        app.choose = AsyncMock(return_value="test")
        await app.play_macro()
        self.assertEqual(app.doc.state(), expected)
        app.undo()
        self.assertEqual(app.doc.text, "")

    async def test_dialog_select_all_replaces_existing_field(self):
        task = asyncio.create_task(self.editor.app.run_async())
        try:
            await asyncio.sleep(.05)
            form = asyncio.create_task(self.editor.form("Input", [("Name", "old value")]))
            await asyncio.sleep(.05)
            self.pipe.send_text("\x01new value\r")
            result = await asyncio.wait_for(form, 2)
            self.assertEqual(result, ("OK", ["new value"]))
        finally:
            self.editor.app.exit()
            await task


if __name__ == "__main__":
    unittest.main()
