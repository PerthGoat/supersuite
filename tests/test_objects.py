import asyncio
import re
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from PIL import Image
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from superwrite.app import SuperWrite
from superwrite.formats import export_document, load_document, save_document, to_html
from superwrite.model import RichDocument
from superwrite.objects import DocumentObject, FLOWS, PALETTE, compose, import_image, moved_position, object_cells


class ObjectTests(unittest.TestCase):
    def test_objects_follow_edits_and_undo_redo_and_native_round_trip(self):
        doc = RichDocument("First\nSecond")
        index = doc.add_object(DocumentObject(anchor=6, text="A box"))
        doc.mark_saved()
        before = doc.state()
        doc.replace(0, 0, "New\n")
        self.assertEqual(doc.objects[index].anchor, 10)
        doc.undo()
        self.assertEqual(doc.state(), before)
        self.assertFalse(doc.dirty)
        doc.update_object(index, width=30, x=4, flow="right", border="double")
        doc.undo()
        self.assertEqual(doc.state(), before)
        doc.redo()
        self.assertEqual(doc.objects[index].width, 30)
        self.assertEqual(RichDocument.from_dict(doc.to_dict()).state(), doc.state())
        doc.delete_object(index)
        doc.undo()
        self.assertEqual(len(doc.objects), 1)
        old = RichDocument("Old format").to_dict()
        old["version"] = 1
        del old["objects"]
        for run in old["runs"]:
            del run["style"]["color"]
        self.assertEqual(RichDocument.from_dict(old).objects, [])

    def test_invalid_objects_do_not_change_document_or_history(self):
        doc = RichDocument("Text")
        for changes in (dict(width=3), dict(height=101), dict(anchor=5), dict(x=-1),
                        dict(width=True), dict(flow="unknown"), dict(text="\x1b[31m"),
                        dict(kind="image", image="not base64")):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                doc.add_object(replace(DocumentObject(), **changes))
            self.assertEqual(doc.objects, [])
            self.assertFalse(doc._undo)

    def test_flow_sides_gaps_borders_and_all_body_words_survive(self):
        doc = RichDocument(" ".join(f"w{i:02}" for i in range(90)))
        for flow in FLOWS:
            doc.objects = [DocumentObject(text="BOX", x=20, width=20, height=5, flow=flow)]
            layout = compose(doc)
            lines = layout.plain_lines()
            with self.subTest(flow=flow):
                if flow != "behind":
                    self.assertIn("BOX", "\n".join(lines))
                if flow not in ("behind", "in-front"):
                    words = re.findall(r"w\d\d", " ".join(lines))
                    self.assertEqual(words, [f"w{i:02}" for i in range(90)])
                if flow == "left":
                    self.assertTrue(all(not line[41:].strip() for line in lines[:5]))
                if flow == "right":
                    self.assertTrue(all(not line[:19].strip() for line in lines[:5]))
                if flow == "top-bottom":
                    self.assertNotIn("w00", "\n".join(lines[:5]))
                self.assertTrue(all(len(row) == 64 for row in layout.lines))
        doc.objects = [DocumentObject(text="BOX", border="double")]
        self.assertTrue(compose(doc).plain_lines()[0].startswith("╔═"))

    def test_image_is_embedded_dithered_in_color_and_resized_from_original(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = Image.new("RGB", (100, 60))
            source.putdata([(x*255//99, y*255//59, 150) for y in range(60) for x in range(100)])
            path = root / "gradient.png"
            source.save(path)
            encoded, size = import_image(path)
            self.assertEqual(size, (100, 60))
            item = DocumentObject(kind="image", image=encoded, width=30, height=9, border="none")
            doc = RichDocument("Text next to an image.")
            doc.add_object(item)
            save_document(doc, root / "image.twp")
            path.unlink()
            other = load_document(root / "image.twp")
            self.assertEqual(other.objects, doc.objects)
            cells = object_cells(other.objects[0])
            self.assertEqual((len(cells[0]), len(cells)), (30, 9))
            colors = {color for row in cells for _, color in row}
            self.assertGreater(len(colors), 30)
            palette = {"#%02x%02x%02x" % c for c in PALETTE}
            self.assertTrue(colors <= palette)
            small = object_cells(replace(item, width=12, height=4))
            self.assertEqual((len(small[0]), len(small)), (12, 4))
            self.assertEqual(object_cells(item), cells)
            self.assertIn('style="color:#', to_html(doc))
            exported = export_document(doc, root / "image.docx")
            self.assertTrue(any(s.color for s in load_document(exported).styles))
            self.assertIn("\\colortbl", export_document(doc, root / "image.rtf").read_text())

    def test_uniform_color_diffuses_error_instead_of_flat_quantization(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "flat.png"
            Image.new("RGB", (32, 12), (101, 143, 181)).save(path)
            encoded, _ = import_image(path)
            cells = object_cells(DocumentObject(kind="image", image=encoded, width=32, height=12, border="none"))
            self.assertGreater(len({token for row in cells for _, token in row}), 1)

    def test_moving_across_paragraphs_reanchors_and_keeps_visual_destination(self):
        doc = RichDocument("A paragraph of words. "*16 + "\nSecond paragraph here.\nThird paragraph here.")
        doc.add_object(DocumentObject(anchor=doc.text.index("Second"), x=30, width=20, height=5))
        item = doc.objects[0]
        layout = compose(doc)
        changes = moved_position(doc, 0, item, 10, 1, layout.row_lines)
        doc.update_object(0, **changes)
        self.assertEqual(doc.objects[0].anchor, 0)
        self.assertEqual(compose(doc).bounds[0][2], 1)
        layout = compose(doc)
        destination = layout.row_lines[2]+2
        changes = moved_position(doc, 0, doc.objects[0], 5, destination, layout.row_lines)
        doc.update_object(0, **changes)
        self.assertEqual(doc.row_at(doc.objects[0].anchor), 2)
        self.assertEqual(compose(doc).bounds[0][2], destination)

    def test_body_attributes_and_colors_survive_object_layout_and_export(self):
        doc = RichDocument("BOLD body\nOther paragraph")
        doc.format_text(0, 4, bold=True, italic=True, color="#cd1234")
        doc.add_object(DocumentObject(x=40, width=20, height=5, text="Callout"))
        self.assertIn("bold", compose(doc).lines[0][0][1])
        self.assertIn("#cd1234", compose(doc).lines[0][0][1])
        self.assertIn("font-weight:bold", to_html(doc))
        with tempfile.TemporaryDirectory() as directory:
            docx = load_document(export_document(doc, Path(directory)/"styled.docx"))
            self.assertTrue(docx.styles[0].bold)
            self.assertTrue(docx.styles[0].italic)
            self.assertEqual(docx.styles[0].color.lower(), "#cd1234")
        data = doc.to_dict()
        data["runs"][0]["style"]["color"] = "red;bad"
        with self.assertRaises(ValueError):
            RichDocument.from_dict(data)

    def test_flowed_caret_and_hit_testing_keep_source_offsets(self):
        text = ("Alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike\n"
                "Column\tValue\nBefore\fAfter\n")
        doc = RichDocument(text)
        doc.format_paragraph(0, text.index("\n"), align="justify")
        doc.format_paragraph(text.index("Column"), text.index("Before")-1, kind="table")
        doc.add_object(DocumentObject(x=20, width=20, height=4))
        layout = compose(doc, track_text=True)
        for word in re.finditer(r"\w+", text):
            for index in range(word.start(), word.end()):
                with self.subTest(index=index):
                    y, x = layout.cursor_positions[index]
                    self.assertEqual(layout.lines[y][x][0], text[index])
                    self.assertEqual(layout.source_at(x, y), index)
        y, x = layout.cursor_positions[-1]
        self.assertEqual(layout.source_at(x, y), len(text))

    def test_page_break_at_last_line_and_overlapping_object_order(self):
        doc = RichDocument("a"*64*51 + "\fNext")
        doc.add_object(DocumentObject(y=55, flow="behind"))
        layout = compose(doc, track_text=True)
        self.assertEqual(layout.cursor_positions[doc.text.index("Next")][0], 51)

        doc = RichDocument("First\nSecond")
        doc.add_object(DocumentObject(anchor=6, text="Covered", flow="in-front"))
        doc.add_object(DocumentObject(y=1, text="On top", flow="in-front"))
        layout = compose(doc)
        self.assertIn("On top", layout.plain_lines()[2])
        self.assertEqual([bound[0] for bound in layout.bounds], [0, 1])

    def test_behind_objects_share_paint_and_hit_order_with_foreground_objects(self):
        doc = RichDocument("A")
        doc.add_object(DocumentObject(x=2, width=4, flow="in-front", border="none"))
        doc.add_object(DocumentObject(width=10, text="BBCCDDEE", flow="behind", border="none"))
        doc.add_object(DocumentObject(width=10, text="XXYYZZVV", flow="behind", border="none"))
        layout = compose(doc, track_text=True)
        self.assertEqual(layout.plain_lines()[0], "AX    VV")
        self.assertEqual([bound[0] for bound in layout.bounds], [1, 2, 0])
        self.assertEqual(layout.source_cell(0, 0), 0)

    def test_flowed_spaces_before_letter_occupy_wrapped_cells(self):
        width = 20
        for align in ("left", "justify"):
            for count in (width - 1, width, width + 1, 2 * width, 2 * width + 1):
                with self.subTest(align=align, count=count):
                    doc = RichDocument(" " * count + "Z")
                    doc.format_paragraph(0, len(doc.text), align=align)
                    doc.add_object(DocumentObject(x=width + 1, height=3, flow="left"))
                    layout = compose(doc, track_text=True)
                    y, x = divmod(count, width)
                    self.assertEqual(layout.cursor_positions[count], (y, x))
                    self.assertEqual(layout.lines[y][x][0], "Z")
                    self.assertEqual(layout.source_at(x, y), count)
                    previous_y, previous_x = divmod(count - 1, width)
                    self.assertEqual(layout.source_at(previous_x, previous_y), count - 1)

    def test_preview_and_exports_include_objects_and_body(self):
        doc = RichDocument("Body survives around the object. " * 30)
        doc.add_object(DocumentObject(text="Exported box", flow="top-bottom", border="double"))
        pages, rows = doc.paginate()
        self.assertIn("Exported box", "\n".join(pages))
        self.assertEqual(len(rows), 1)
        self.assertTrue(all(len(page.split("\n")) == doc.page.height for page in pages))
        with tempfile.TemporaryDirectory() as directory:
            for ext in ("txt", "md", "html", "rtf", "docx", "prn"):
                path = export_document(doc, Path(directory) / f"objects.{ext}")
                if ext == "docx":
                    self.assertIn("Exported box", load_document(path).text)
                else:
                    self.assertIn("Exported box", path.read_text(encoding="utf-8"))


class ObjectInteractionTests(unittest.IsolatedAsyncioTestCase):
    async def test_scroll_and_tab_navigation_reach_objects_below_viewport(self):
        class Output(DummyOutput):
            def get_size(self):
                return Size(rows=40, columns=110)

        with tempfile.TemporaryDirectory() as directory, create_pipe_input() as pipe:
            doc = RichDocument("\n".join(f"Paragraph {i}" for i in range(120)))
            doc.add_object(DocumentObject(text="First", x=20))
            doc.add_object(DocumentObject(text="Far down", anchor=doc.text.index("Paragraph 80"), x=20))
            app = SuperWrite([doc], config_dir=directory, input=pipe, output=Output())
            task = asyncio.create_task(app.app.run_async())

            async def wait(predicate):
                async def poll():
                    while not predicate():
                        await asyncio.sleep(.01)
                await asyncio.wait_for(poll(), 4)

            try:
                await wait(lambda: app.app.renderer.last_rendered_screen is not None)
                self.assertIsNone(app.selected_object)
                pipe.send_text("\x1b[24~")  # F12 selects the first object for Tab navigation
                await wait(lambda: app.selected_object == 0)
                pipe.send_text("\x1b[<65;35;20M")
                await wait(lambda: app.canvas_window.vertical_scroll > 0)
                pipe.send_text("\t")
                await wait(lambda: app.selected_object == 1 and app.canvas_window.vertical_scroll > 40)
                screen = app.app.renderer.last_rendered_screen
                assert screen is not None
                self.assertTrue(any("Far down" in "".join(row[x].char for x in sorted(row)) for row in screen.data_buffer.values()))
                pipe.send_text("\x1b[Z")
                await wait(lambda: app.selected_object == 0 and app.canvas_window.vertical_scroll < 10)
            finally:
                app.app.exit()
                await task

    async def test_live_mouse_move_resize_flow_and_undo(self):
        class Output(DummyOutput):
            def get_size(self):
                return Size(rows=40, columns=110)

        with tempfile.TemporaryDirectory() as directory, create_pipe_input() as pipe:
            doc = RichDocument("Text that wraps around this object. " * 20)
            app = SuperWrite([doc], config_dir=directory, input=pipe, output=Output())
            app.show_object(DocumentObject(text="Drag me", width=20, height=5, x=5))
            task = asyncio.create_task(app.app.run_async())

            async def wait(predicate):
                async def poll():
                    while not predicate():
                        await asyncio.sleep(.01)
                await asyncio.wait_for(poll(), 4)

            def mouse(x, y, code, release=False):
                pipe.send_text(f"\x1b[<{code};{x+1};{y+1}{'m' if release else 'M'}")

            try:
                await wait(lambda: app.app.renderer.last_rendered_screen is not None)
                screen = app.app.renderer.last_rendered_screen
                assert screen is not None
                positions = [(x, y) for y, row in screen.data_buffer.items() for x, cell in row.items() if cell.char == "┌"]
                self.assertEqual(len(positions), 1)
                x, y = positions[0]
                mouse(x+2, y+1, 0)
                mouse(x+6, y+3, 32)
                mouse(x+6, y+3, 0, True)
                await wait(lambda: doc.objects[0].x == 9 and doc.objects[0].y == 2)
                self.assertEqual(len(doc._undo), 2)  # insertion and one complete drag
                pipe.send_text("\x1a")
                await wait(lambda: doc.objects[0].x == 5)
                # Use the real rendered resize handle after undo.
                await asyncio.sleep(.08)
                screen = app.app.renderer.last_rendered_screen
                assert screen is not None
                handles = [(x, y) for y, row in screen.data_buffer.items() for x, cell in row.items() if cell.char == "◆"]
                x, y = handles[0]
                mouse(x, y, 0)
                mouse(x+3, y+2, 32)
                mouse(x+3, y+2, 0, True)
                await wait(lambda: doc.objects[0].width == 23 and doc.objects[0].height == 7)
                pipe.send_text("w")
                await wait(lambda: app.dialog_depth == 1)
                def choose_position():
                    screen = app.app.renderer.last_rendered_screen
                    assert screen is not None
                    for y, row in screen.data_buffer.items():
                        line = "".join(row[x].char for x in sorted(row))
                        if "Choose" in line:
                            return line.index("Choose"), y
                    return None
                try:
                    await wait(lambda: choose_position() is not None)
                except TimeoutError:
                    screen = app.app.renderer.last_rendered_screen
                    assert screen is not None
                    self.fail("\n".join("".join(row[x].char for x in sorted(row)) for _, row in sorted(screen.data_buffer.items())))
                pipe.send_text("\x1b[B\x1b[B")  # right-only flow
                await asyncio.sleep(.1)
                position = choose_position()
                assert position is not None
                x, y = position
                mouse(x, y, 0)
                mouse(x, y, 0, True)
                await wait(lambda: app.dialog_depth == 0)
                self.assertEqual(doc.objects[0].flow, "right")
                self.assertTrue(app.app.layout.has_focus(app.canvas))
                await asyncio.sleep(.08)
                screen = app.app.renderer.last_rendered_screen
                assert screen is not None
                body = [(x, y) for y, row in screen.data_buffer.items()
                        for x, cell in row.items()
                        if cell.char == "T" and "".join(row[x+i].char for i in range(9)) == "Text that"]
                self.assertTrue(body)
                x, y = min(body, key=lambda position: (position[1], position[0]))
                mouse(x+2, y, 0)
                mouse(x+2, y, 0, True)
                await wait(lambda: app.selected_object is None)
                self.assertEqual(doc.cursor, 2)
                self.assertTrue(app.app.layout.has_focus(app.canvas))
                # The former F11 shortcut leaves body editing active on the same surface.
                text = doc.text
                pipe.send_text("\x1b[23~!")  # F11, then ordinary typing
                await wait(lambda: doc.text != text)
                self.assertEqual(doc.text, text[:2] + "!" + text[2:])
                await asyncio.sleep(.08)
                screen = app.app.renderer.last_rendered_screen
                assert screen is not None
                rendered = ["".join(row[x].char for x in sorted(row)) for row in screen.data_buffer.values()]
                self.assertTrue(any("Te!xt" in line for line in rendered))
                self.assertTrue(any("Drag me" in line for line in rendered))
                self.assertIsNone(app.selected_object)
                pipe.send_text("\x1b[B")  # Down follows the visual line within the same paragraph
                await wait(lambda: doc.cursor > 3)
                self.assertEqual(doc.row_at(doc.cursor), 0)
                pipe.send_text("\x1b[24~")  # F12 selects the object without changing surfaces
                await wait(lambda: app.selected_object == 0)
                self.assertTrue(app.app.layout.has_focus(app.canvas))
                # F11 also leaves object controls active while selected.
                original_x = doc.objects[0].x
                pipe.send_text("\x1b[23~\x1b[C")  # F11, then Right
                await wait(lambda: doc.objects[0].x == original_x + 1)
                self.assertEqual(app.selected_object, 0)
                self.assertTrue(app.app.layout.has_focus(app.canvas))
                pipe.send_text("\x1b[3~")  # Delete the last object, then continue editing body text
                await wait(lambda: not doc.objects)
                self.assertTrue(app.app.layout.has_focus(app.editor))
                pipe.send_text("\x1a")  # Restore the object with the caret still active
                await wait(lambda: bool(doc.objects))
                self.assertIsNone(app.selected_object)
                self.assertTrue(app.app.layout.has_focus(app.canvas))
            finally:
                app.app.exit()
                await task
