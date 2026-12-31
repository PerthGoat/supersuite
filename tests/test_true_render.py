import asyncio
import re
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import cast
from unittest.mock import Mock
from weakref import ref

from PIL import Image
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.layout import Window
from prompt_toolkit.output import DummyOutput

from supersheet.app import SuperSheet
from supersheet.raster_preview import COL, GUTTER, ROW, sheet_scene
from supersheet.sheet import ColumnProperties, Sheet
from superslide.app import SuperSlide
from superslide.deck import demo_deck
from superslide.raster_preview import wrap
from superwrite.app import SuperWrite
from superwrite.model import Page, RichDocument
from superwrite.objects import DocumentObject, RASTER_COLUMNS
from superwrite.raster_preview import CELL, LINE, DocumentPages
from superwrite.system_fonts import system_font_face
from true_render import RGB, Raster, Scene, Viewport, blocks, font, open_view


class RasterTests(unittest.TestCase):
    def test_sheet_column_widths_move_preview_focus_and_click_boundaries(self):
        sheet = Sheet({(0, 0): "20"}, columns={0: ColumnProperties(32, "right", "currency")})
        picked = []
        scene = sheet_scene(sheet, (0, 1), picked.append)
        self.assertEqual(scene.width, GUTTER+5*COL)
        self.assertEqual(scene.focus, (GUTTER+2.5*COL, ROW*1.5))
        assert scene.select
        scene.select(GUTTER+2*COL-1, ROW+1)
        scene.select(GUTTER+2*COL, ROW+1)
        self.assertEqual(picked, [(0, 0), (0, 1)])

    def test_sheet_raster_highlights_only_the_selected_cells(self):
        scene = sheet_scene(Sheet(), (2, 2), lambda _: None, (1, 1, 2, 2))
        image = Image.new("RGB", (int(scene.width), int(scene.height)), scene.paper)
        scene.paint(Raster(image, 1, 0, 0))

        def center(row: int, column: int):
            return image.getpixel((GUTTER+column*COL+COL//2, (row+1)*ROW+ROW//2))

        self.assertEqual(center(1, 1), (215, 239, 231))
        self.assertEqual(center(2, 2), (185, 230, 218))
        self.assertEqual(center(3, 1), (243, 247, 245))
        self.assertEqual(center(1, 3), (243, 247, 245))
        self.assertEqual(image.getpixel((GUTTER+2*COL, 2*ROW+2)), (168, 194, 191))

    def test_closing_a_preview_releases_its_snapshot_even_if_bindings_are_cached(self):
        app = Mock()
        floats = []
        snapshot = Sheet()
        retained = ref(snapshot)
        open_view(app, floats, lambda _, sheet=snapshot: sheet_scene(sheet, (0, 0), None),
                  "Sheet", count=2)
        del snapshot
        assert retained() is not None
        container = floats[0].content
        keys = container.get_key_bindings()
        assert keys is not None
        window = container.get_children()[1]
        assert isinstance(window, Window) and isinstance(window.content, Viewport)
        window.content.create_content(60, 20)
        keys.get_bindings_for_keys(("escape",))[0].handler(Mock())
        self.assertFalse(floats)
        self.assertFalse(window.content.rows)
        self.assertIsNone(retained())

    def test_upper_and_lower_pixels_use_foreground_and_background(self):
        self.assertEqual(blocks([(255, 0, 0), (4, 4, 4)], [(0, 0, 255), (4, 4, 4)]),
                         [("bg:#0000ff #ff0000", "▀"), ("bg:#040404", " ")])

    def test_zoom_resamples_original_picture_and_fit_is_reversible(self):
        image = Image.new("RGB", (100, 100), "white")
        image.putpixel((50, 50), (255, 0, 0))

        def paint(canvas: Raster):
            canvas.picture((0, 0, 100, 100), image)

        viewer = Viewport(Scene(100, 100, paint, "#fff"))
        viewer.create_content(12, 6)
        fit_rows = viewer.rows
        viewer.zoom(9)
        viewer.create_content(12, 6)
        def strongest_red(rows):
            return min(int(channel, 16) for channel in re.findall(r"#ff([0-9a-f]{2})\1", repr(rows)))

        self.assertGreater(strongest_red(fit_rows), 225)
        self.assertLess(strongest_red(viewer.rows), 64)
        self.assertEqual(len(viewer.rows), 6)
        viewer.pan(1000, -1000)
        viewer.create_content(12, 6)
        self.assertLess(viewer.center[0], 100)
        self.assertGreater(viewer.center[1], 0)
        viewer.fit()
        viewer.create_content(12, 6)
        self.assertEqual(viewer.rows, fit_rows)

    def test_document_pages_include_hard_page_break_and_notes(self):
        doc = RichDocument("Start\fNext")
        doc.notes = ["Endnote"]
        pages = DocumentPages(doc)
        self.assertEqual(pages.count, 2)
        self.assertEqual(pages.notes[-1], "[1] Endnote")

    def test_font_sizes_change_pixels_advances_and_hit_testing(self):
        doc = RichDocument("MM\nMM\nNext")
        doc.format_text(0, 2, size=12, color="#ff0000")
        doc.format_text(3, 5, size=48, color="#0000ff")
        pages = DocumentPages(doc)
        hit = []
        scene = pages.scene(0, len(doc.text), None, lambda position, item: hit.append((position, item)))
        image = Image.new("RGB", (int(scene.width), int(scene.height)), scene.paper)
        scene.paint(Raster(image, 1, 0, 0))
        pixels = image.load()
        assert pixels is not None

        def ink_height(channel):
            rows = {y for y in range(image.height) for x in range(image.width)
                    if (pixel := cast(RGB, pixels[x, y]))[channel] > 200 and pixel[1] < 180}
            return max(rows)-min(rows)+1

        self.assertGreater(ink_height(2), 3*ink_height(0))
        self.assertEqual(pages.layout.cursor_positions[1], (0, 12))
        self.assertEqual(pages.layout.cursor_positions[4], (1, 48))
        self.assertEqual(pages.layout.cursor_positions[6], (5, 0))
        assert scene.select is not None
        scene.select((doc.page.left+5)*CELL, (doc.page.top+3)*LINE)
        self.assertEqual(hit, [(4, None)])

    def test_font_family_changes_glyphs_and_advances_at_the_same_point_size(self):
        pairs = (("Arial", "Courier New"), ("DejaVu Sans", "DejaVu Sans Mono"),
                 ("Liberation Sans", "Liberation Mono"), ("Helvetica", "Menlo"))
        families = next((pair for pair in pairs if all(system_font_face(name, False, False) for name in pair)), None)
        if families is None:
            self.skipTest("No test pair of installed font families")
        doc = RichDocument("Wi\nWi")
        doc.format_text(0, 2, font=families[0], size=36)
        doc.format_text(3, 5, font=families[1], size=36)
        pages = DocumentPages(doc)
        positions = pages.layout.cursor_positions
        self.assertGreater(positions[1][1], positions[4][1])
        scene = pages.scene(0, len(doc.text), None, lambda *_: None)
        image = Image.new("RGB", (round(scene.width*2), round(scene.height*2)), scene.paper)
        scene.paint(Raster(image, 2, 0, 0))

        def first_glyph(row):
            x = round(doc.page.left*CELL*2)
            y = (doc.page.top+row)*LINE*2
            return image.crop((x, y, x+round(positions[4][1]*CELL/RASTER_COLUMNS*2), y+3*LINE*2)).tobytes()

        self.assertNotEqual(first_glyph(positions[0][0]), first_glyph(positions[3][0]))

    def test_large_text_flows_around_objects_and_across_pages(self):
        doc = RichDocument("\n"*9 + "ABCDEFGHIJK\nAfter")
        doc.page = Page(width=30, height=15, top=2, bottom=2, left=5, right=5, numbers=False)
        doc.format_text(9, 20, size=48)
        pages = DocumentPages(doc)
        self.assertEqual(pages.count, 3)
        for start, row in ((9, 11), (14, 15), (19, 22)):
            self.assertEqual(pages.layout.cursor_positions[start], (row, 0))

        doc = RichDocument("Large")
        doc.format_text(0, 5, size=48)
        doc.add_object(DocumentObject(text="Box", y=2, height=3, flow="top-bottom"))
        pages = DocumentPages(doc)
        self.assertEqual(pages.layout.cursor_positions[0], (5, 0))
        self.assertEqual(pages.layout.row_heights[5], 4)

    def test_table_columns_use_styled_widths(self):
        doc = RichDocument("A\tFirst\nAA\tSecond")
        doc.paragraphs = [replace(para, kind="table") for para in doc.paragraphs]
        doc.format_text(0, 1, size=36)
        layout = DocumentPages(doc).layout
        first = layout.cursor_positions[doc.text.index("First")]
        second = layout.cursor_positions[doc.text.index("Second")]
        self.assertEqual(first[1], second[1])
        self.assertEqual(first[1], 36+3*RASTER_COLUMNS)

    def test_foreground_object_receives_click_over_behind_object(self):
        doc = RichDocument("Body")
        doc.add_object(DocumentObject(text="Front", flow="in-front"))
        doc.add_object(DocumentObject(text="Behind", flow="behind"))
        hit = []
        scene = DocumentPages(doc).scene(0, 0, None, lambda position, item: hit.append(item))
        assert scene.select is not None
        scene.select((doc.page.left+10)*CELL, (doc.page.top+2)*LINE)
        self.assertEqual(hit, [0])

    def test_slide_wrap_measures_wide_glyphs_and_keeps_whitespace(self):
        text = "W"*35 + "  More text  "
        lines = wrap(text, 566, 32, 12)
        self.assertGreater(len(lines), 1)
        self.assertEqual("".join(line for line, _ in lines), text)
        self.assertEqual([start for _, start in lines],
                         [12+sum(len(line) for line, _ in lines[:i]) for i in range(len(lines))])
        self.assertTrue(all(font(32, True, False, False).getlength(line) <= 566 for line, _ in lines))


class Output(DummyOutput):
    def get_size(self):
        return Size(rows=30, columns=100)


class TrueRenderInteractionTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_editing_zoom_and_hit_testing_in_all_three_apps(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ("SuperWrite", "SuperSlide", "SuperSheet"):
                with self.subTest(app=name), create_pipe_input() as pipe:
                    doc = RichDocument("Start\nSecond line")
                    doc.add_object(DocumentObject(text="Callout", x=24, y=8, width=14, height=4))
                    if name == "SuperWrite":
                        editor = SuperWrite([doc], config_dir=Path(directory), input=pipe, output=Output())
                    elif name == "SuperSlide":
                        editor = SuperSlide(demo_deck(), input=pipe, output=Output())
                    else:
                        editor = SuperSheet(Sheet({(0, 0): "2", (0, 1): "=A1*100"}), input=pipe, output=Output())
                    app = editor.app
                    task = asyncio.create_task(app.run_async())

                    def rendered():
                        screen = app.renderer.last_rendered_screen
                        if screen is None:
                            return ""
                        return "\n".join("".join(row[x].char for x in range(100))
                                         for row in screen.data_buffer.values())

                    async def wait(check):
                        async def poll():
                            while not check():
                                await asyncio.sleep(.01)
                        await asyncio.wait_for(poll(), 5)

                    def click_scene(x, y):
                        screen = app.renderer.last_rendered_screen
                        assert screen is not None
                        viewport = editor.raster.viewport
                        window = next(w for w in screen.visible_windows_to_write_positions if w.content is viewport)
                        bounds = screen.visible_windows_to_write_positions[window]
                        column = round((x-viewport.center[0])*viewport.scale + viewport.width/2-.5)
                        row = round(((y-viewport.center[1])*viewport.scale + viewport.height/2-1)/2)
                        x, y = bounds.xpos+column+1, bounds.ypos+row+1
                        pipe.send_text(f"\x1b[<0;{x};{y}M\x1b[<0;{x};{y}m")

                    def click_label(label):
                        screen = app.renderer.last_rendered_screen
                        assert screen is not None
                        for row, data in screen.data_buffer.items():
                            text = "".join(data[x].char for x in range(100))
                            if label in text:
                                x, y = text.index(label)+2, row+1
                                pipe.send_text(f"\x1b[<0;{x};{y}M\x1b[<0;{x};{y}m")
                                return
                        self.fail(f"Button {label!r} was not rendered")

                    try:
                        await wait(lambda: app.renderer.last_rendered_screen is not None)
                        focused = app.layout.current_control
                        if name == "SuperSlide":
                            click_label("View")
                            await wait(lambda: "Toggle trueRender" in rendered())
                            click_label("Toggle trueRender")
                        else:
                            pipe.send_text("\x1bp")
                        await wait(lambda: "trueRender Fit" in rendered() and bool(editor.raster.viewport.rows))
                        self.assertIs(app.layout.current_control, focused)
                        if isinstance(editor, SuperWrite):
                            writer = editor
                            click_scene(8*7 + 30*7, 4*13 + 9*13)
                            await wait(lambda: writer.selected_object == 0)
                            pipe.send_text("\x1b[C")
                            await wait(lambda: doc.objects[0].x == 25)
                            pipe.send_text("\x1b")
                            await wait(lambda: writer.selected_object is None)
                        if isinstance(editor, SuperSlide):
                            body = editor.body
                            click_scene(90, 105)
                            await wait(lambda: app.layout.has_focus(body))
                        pipe.send_text("\x1b=\x1b=")
                        await wait(lambda: "trueRender 200%" in rendered())
                        if isinstance(editor, SuperWrite):
                            writer = editor
                            pipe.send_text("\x1b=")
                            await wait(lambda: "trueRender 300%" in rendered())
                            click_scene(8*7 + 2.5*7, 5*13+6.5)
                            await wait(lambda: 7 <= writer.doc.cursor <= 9)
                        before = editor.raster.viewport.rows
                        pipe.send_text("5")
                        await wait(lambda: editor.raster.viewport.rows != before)
                        if isinstance(editor, SuperSheet):
                            spreadsheet = editor
                            self.assertTrue(editor.editing)
                            self.assertEqual(editor.sheet.raw((0, 0)), "2")
                            self.assertEqual(editor.sheet.with_draft((0, 0), editor.field.text).value((0, 1)), 500.0)
                            pipe.send_text("\x1b")
                            await wait(lambda: not spreadsheet.editing)
                            self.assertFalse(editor.sheet.dirty)
                        elif isinstance(editor, SuperSlide):
                            self.assertIn("5", editor.slides[0].body)
                            self.assertTrue(app.layout.has_focus(editor.body))
                        else:
                            self.assertIn("5", doc.text)
                        pipe.send_text("\x1b0")
                        await wait(lambda: "trueRender Fit" in rendered())
                        viewport = editor.raster.viewport
                        split_area = viewport.width*viewport.height
                        focused = app.layout.current_control
                        pipe.send_text("\x1bm")
                        await wait(lambda: "[Split]" in rendered())
                        self.assertGreater(viewport.width*viewport.height, split_area)
                        self.assertIs(app.layout.current_control, focused)
                        before = viewport.rows
                        pipe.send_text("9")
                        await wait(lambda: viewport.rows != before)
                        if isinstance(editor, SuperWrite):
                            self.assertIn("9", doc.text)
                        elif isinstance(editor, SuperSlide):
                            self.assertIn("9", editor.slides[0].body)
                        else:
                            self.assertEqual(editor.field.text, "9")
                            self.assertEqual(editor.sheet.raw((0, 0)), "2")
                        focused = app.layout.current_control
                        click_label("[Split]")
                        await wait(lambda: "[Full]" in rendered())
                        self.assertEqual(viewport.width*viewport.height, split_area)
                        self.assertIs(app.layout.current_control, focused)
                        pipe.send_text("\x1bp")
                        await wait(lambda: not editor.raster.enabled)
                    finally:
                        app.exit()
                        await task
