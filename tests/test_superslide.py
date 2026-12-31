import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from PIL import Image

from superslide.app import SuperSlide
from superslide.deck import Slide, export_deck, load_deck, save_deck
from superslide.presentation import Presentation
from supersuite.launcher import APPS
from superwrite.model import TextStyle
from superwrite.objects import import_image


class DeckTests(unittest.TestCase):
    def test_utf8_round_trip_and_backup(self):
        slides = [Slide("Résumé", "港\n- First point"), Slide("Finale", "")]
        with tempfile.TemporaryDirectory() as directory:
            path = save_deck(Path(directory) / "sample.sslide", slides)
            self.assertEqual(load_deck(path), slides)
            save_deck(path, [Slide()])
            self.assertEqual(load_deck(path), [Slide()])
            self.assertEqual(load_deck(path.with_suffix(".sslide.bak")), slides)

    def test_invalid_deck_data(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "broken.sslide"
            for data in (
                [],
                {"format": "superslide", "version": True, "slides": [{"title": "", "body": ""}]},
                {"format": "superslide", "version": 1, "slides": []},
                {"format": "superslide", "version": 1, "slides": [{"title": "Line\nBreak", "body": ""}]},
                {"format": "superslide", "version": 1, "slides": [{"title": "", "body": 2}]},
            ):
                with self.subTest(data=data):
                    path.write_text(json.dumps(data), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_deck(path)

    def test_suite_registers_superslide(self):
        self.assertIn(("SuperSlide", "superslide"), {(entry.name, entry.module) for entry in APPS})

    def test_markdown_outline_import_and_plain_text_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "outline.md"
            path.write_text("# Overview\n\n- Café\n\n---\n\n# Questions\n", encoding="utf-8-sig")
            slides = [Slide("Overview", "- Café"), Slide("Questions")]
            self.assertEqual(load_deck(path), slides)
            self.assertEqual(load_deck(export_deck(path.with_suffix(".txt"), slides)), slides)

    def test_slide_styles_notes_and_image_round_trip_and_export(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            bitmap = folder / "sample.png"
            Image.new("RGB", (30, 20), "red").save(bitmap)
            image, _ = import_image(bitmap)
            slides = [Slide("A < B", "- Café", title_style=TextStyle(italic=True, size=36),
                            notes="Private notes", image=image, image_alt='A "red" mockup')]
            path = save_deck(folder / "styled.sslide", slides)
            self.assertEqual(load_deck(path), slides)
            html = export_deck(folder / "styled.html", slides).read_text(encoding="utf-8")
            for text in ("A &lt; B", "font-size:36px", "font-style:italic", "<li>Café</li>",
                         "data:image/png;base64,", "A &quot;red&quot; mockup"):
                self.assertIn(text, html)
            self.assertNotIn("Private notes", html)
            self.assertIn('<pre role="img"', html)
            self.assertIn("color:#ff0000", html)
            stage = Presentation()
            stage.show(load_deck(path)[0])  # An earlier .sslide with an image and no explicit size.
            view = stage.create_content(22, 6)
            self.assertGreater(view.line_count, 6)
            self.assertIn("#ff0000", view.get_line(5)[0][0])

    def test_explicit_ascii_image_size_round_trips_and_exports_to_text(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            bitmap = folder / "sample.png"
            Image.new("RGB", (12, 12), "white").save(bitmap)
            image, _ = import_image(bitmap)
            slide = Slide("Title", "Body", image=image, image_size=(8, 3))
            path = save_deck(folder / "sized.sslide", [slide])
            bitmap.unlink()
            self.assertEqual(load_deck(path), [slide])
            text = export_deck(folder / "sized.txt", [slide]).read_text(encoding="utf-8")
            self.assertEqual(text, "Title\n\nBody\n\n" + "@@@@@@@@\n"*3)


class SlideOutput(DummyOutput):
    def get_size(self):
        return Size(rows=32, columns=100)


class SuperSlideTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        pipe = create_pipe_input()
        self.pipe = pipe.__enter__()
        self.addCleanup(pipe.__exit__, None, None, None)
        config = tempfile.TemporaryDirectory()
        self.addCleanup(config.cleanup)
        self.config = Path(config.name)
        self.editor = SuperSlide(config_dir=self.config, input=self.pipe, output=SlideOutput())
        self.task = asyncio.create_task(self.editor.app.run_async())
        await self.wait_for(lambda: self.editor.app.renderer.last_rendered_screen is not None)

    async def asyncTearDown(self):
        if not self.task.done() and self.editor.app.is_running:
            self.editor.app.exit()
        await self.task

    async def wait_for(self, condition):
        async def poll():
            while not condition():
                await asyncio.sleep(.01)
        await asyncio.wait_for(poll(), 4)

    def rendered_text(self):
        screen = self.editor.app.renderer.last_rendered_screen
        if screen is None:
            return ""
        return "\n".join("".join(row[x].char for x in range(100)) for row in screen.data_buffer.values())

    async def test_create_present_and_return_to_selected_slide(self):
        self.pipe.send_text("Agenda\r- Review progress\r- Decide next steps\x1bnClosing\tQuestions?")
        await self.wait_for(lambda: "Questions?" in self.rendered_text())
        self.assertEqual(self.editor.slides, [
            Slide("Agenda", "- Review progress\n- Decide next steps"),
            Slide("Closing", "Questions?"),
        ])
        self.pipe.send_text("\x1bv\r")  # View > Present.
        await self.wait_for(lambda: "Slide 2 / 2" in self.rendered_text())
        self.pipe.send_text("\x1b[D")
        await self.wait_for(lambda: "• Review progress" in self.rendered_text())
        self.assertIn("Slide 1 / 2", self.rendered_text())
        self.assertNotIn("New deck", self.rendered_text())
        self.pipe.send_text("\x1b")
        await self.wait_for(lambda: "Slide 1 of 2" in self.rendered_text())
        self.assertEqual(self.editor.title.text, "Agenda")

    async def test_save_open_and_cancel_discard_prompt(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "notes"
            path = target.with_suffix(".sslide")
            self.pipe.send_text("Agenda\rBring notes.\x13")
            await self.wait_for(lambda: "Save deck" in self.rendered_text())
            self.pipe.send_text("\x01" + str(target) + "\r")
            await self.wait_for(lambda: path.exists() and not self.editor.busy)
            self.assertEqual(load_deck(path), [Slide("Agenda", "Bring notes.")])
            self.assertFalse(self.editor.dirty)

            self.pipe.send_text(" Also bring a timer.\x0e")  # Ctrl+N asks about the unsaved edit.
            await self.wait_for(lambda: "Unsaved changes" in self.rendered_text())
            self.pipe.send_text("\x1b")
            await self.wait_for(lambda: not self.editor.busy)
            self.assertTrue(self.editor.dirty)
            self.assertIn("timer", self.editor.body.text)

            self.pipe.send_text("\x0f")
            await self.wait_for(lambda: "Open deck" in self.rendered_text())
            self.pipe.send_text(str(path) + "\r")
            await self.wait_for(lambda: "Unsaved changes" in self.rendered_text())
            self.pipe.send_text("\x1b[C\r")  # Choose Discard.
            await self.wait_for(lambda: not self.editor.busy)
            self.assertEqual(self.editor.slides, [Slide("Agenda", "Bring notes.")])
            self.assertFalse(self.editor.dirty)

    async def test_duplicate_reorder_and_remove(self):
        self.pipe.send_text("First\x1bnSecond\x1b[17~")
        await self.wait_for(lambda: "Slide 3 of 3" in self.rendered_text())
        self.assertEqual(self.editor.slides[1:], [Slide("Second"), Slide("Second")])
        self.pipe.send_text("\x01Third\x1b\x1b[A")
        await self.wait_for(lambda: "Moved to slide 2" in self.rendered_text())
        self.assertEqual([slide.title for slide in self.editor.slides], ["First", "Third", "Second"])
        self.pipe.send_text("\x1bd")
        await self.wait_for(lambda: "Delete slide" in self.rendered_text())
        self.pipe.send_text("\r")
        await self.wait_for(lambda: "Slide deleted" in self.rendered_text())
        self.assertEqual([slide.title for slide in self.editor.slides], ["First", "Second"])

    async def test_save_before_reopening_current_file_keeps_latest_content(self):
        with tempfile.TemporaryDirectory() as directory:
            path = save_deck(Path(directory) / "current.sslide", [Slide("Original")])
            self.editor.set_deck(load_deck(path), path)
            self.pipe.send_text("\x01Updated\x0f")
            await self.wait_for(lambda: "Open deck" in self.rendered_text())
            self.pipe.send_text(str(path) + "\r")
            await self.wait_for(lambda: "Unsaved changes" in self.rendered_text())
            self.pipe.send_text("\r")  # Save and reopen.
            await self.wait_for(lambda: not self.editor.busy)
            self.assertEqual(load_deck(path), [Slide("Updated")])
            self.assertEqual(self.editor.slides, [Slide("Updated")])
            self.assertIn("Updated", self.rendered_text())
            self.assertEqual(self.editor.recent_menu.recent.paths, [path])

    async def test_recent_deck_opens_from_menu_with_editor_focus(self):
        path = save_deck(self.config / "agenda.sslide", [Slide("Upcoming agenda", "Review progress")])
        self.editor.recent_menu.remember(path)
        self.pipe.send_text("\x1bf" + "\x1b[B"*3 + "\r\r")
        await self.wait_for(lambda: "Opened agenda.sslide" in self.rendered_text())
        self.assertEqual(self.editor.path, path)
        self.assertTrue(self.editor.app.layout.has_focus(self.editor.title))

    async def test_presentation_scrolls_a_long_wrapped_line(self):
        self.editor.set_deck([Slide("Long slide", "Detail " * 400 + "End of slide")], None)
        self.pipe.send_text("\x1b[15~")
        await self.wait_for(lambda: "Slide 1 / 1" in self.rendered_text())
        self.assertNotIn("End of slide", self.rendered_text())
        self.pipe.send_text("\x1b[B" * 40)
        await self.wait_for(lambda: "End of slide" in self.rendered_text())

    async def test_presentation_reaches_past_ten_thousand_rows(self):
        self.editor.set_deck([Slide("Long deck", "Detail\n" * 10_010 + "End of slide")], None)
        self.pipe.send_text("\x1b[15~")
        await self.wait_for(lambda: "Slide 1 / 1" in self.rendered_text())
        self.editor.presentation.top = 20_000
        self.editor.app.invalidate()
        await self.wait_for(lambda: "End of slide" in self.rendered_text())

    async def test_search_selection_clipboard_and_deck_history(self):
        self.editor.set_deck([Slide("One", "Alpha"), Slide("Two", "Beta Alpha")], None)
        self.pipe.send_text("\x06")  # Ctrl+F
        await self.wait_for(lambda: "Case sensitive" in self.rendered_text())
        self.pipe.send_text("Alpha\r\r\r")
        await self.wait_for(lambda: "Found on slide 1" in self.rendered_text())
        self.pipe.send_text("\x03\x1bOR")  # Copy, then F3.
        await self.wait_for(lambda: "Found on slide 2" in self.rendered_text())
        self.pipe.send_text("\t\x01\x16")  # Paste over slide 2's title.
        await self.wait_for(lambda: self.editor.slides[1].title == "Alpha")
        self.pipe.send_text("\x1bn\x1b[200~Third\x1b[201~\x1a\x1a")  # Undo the pasted title and the new slide.
        await self.wait_for(lambda: len(self.editor.slides) == 2)
        self.assertEqual(self.editor.slides[1], Slide("Alpha", "Beta Alpha"))
        self.pipe.send_text("\x19")
        await self.wait_for(lambda: len(self.editor.slides) == 3)

    async def test_replace_all_in_deck_is_one_undo_step(self):
        slides = [Slide("Alpha", "Alpha and alphabet"), Slide("Second", "ALPHA")]
        self.editor.set_deck(slides.copy(), None)
        self.pipe.send_text("\x1b[19~")  # F8
        await self.wait_for(lambda: "Replace with" in self.rendered_text())
        self.pipe.send_text("alpha\rBeta\r\r\x01yes\t\x1b[C\r")
        await self.wait_for(lambda: "Replaced 3 occurrences" in self.rendered_text())
        self.assertEqual(self.editor.slides, [Slide("Beta", "Beta and alphabet"), Slide("Second", "Beta")])
        self.pipe.send_text("\x1a")
        await self.wait_for(lambda: self.editor.slides == slides)

    async def test_undo_restores_pre_edit_caret_and_bounds_field_history(self):
        self.editor.set_deck([Slide("abcdef")], None)
        buffer = self.editor.title.buffer
        buffer.cursor_position = 2
        self.pipe.send_text("\x1b[200~XYZ\x1b[201~")
        await self.wait_for(lambda: self.editor.title.text == "abXYZcdef")
        self.pipe.send_text("\x1a")
        await self.wait_for(lambda: self.editor.title.text == "abcdef")
        self.assertEqual(buffer.cursor_position, 2)
        self.pipe.send_text("\x19")
        await self.wait_for(lambda: self.editor.title.text == "abXYZcdef")
        self.assertEqual(buffer.cursor_position, 5)
        for _ in range(350):
            buffer.save_to_undo_stack()
            self.editor.insert_text("a")
        self.assertEqual(len(self.editor.deck.undo), 300)
        self.assertFalse(buffer._undo_stack)

    async def test_file_menu_template_recovery_and_save_cleanup(self):
        self.pipe.send_text("\x1b[21~")  # F10
        await self.wait_for(lambda: "New from template" in self.rendered_text())
        self.pipe.send_text("\x1b[B\r")
        await self.wait_for(lambda: "Meeting agenda" in self.rendered_text())
        self.pipe.send_text("\x1b[B\r")
        await self.wait_for(lambda: len(self.editor.decks) == 2 and not self.editor.busy)
        self.assertEqual(self.editor.slides[0].title, "Meeting agenda")
        self.editor.autosave_once()
        snapshot = self.editor.recovery.path(self.editor.deck.recovery)
        self.assertTrue(snapshot.exists())
        # A different session can read the recovery file while the original deck is unsaved.
        self.assertEqual(load_deck(snapshot), self.editor.slides)
        target = self.config / "agenda.sslide"
        self.pipe.send_text("\x13")
        await self.wait_for(lambda: "Save deck" in self.rendered_text())
        self.pipe.send_text("\x01" + str(target) + "\r")
        await self.wait_for(lambda: target.exists() and not self.editor.busy)
        self.assertFalse(snapshot.exists())

    async def test_format_menu_applies_to_previously_focused_body(self):
        self.pipe.send_text("Title\tBody\x1bo\x1b[B\r")
        await self.wait_for(lambda: self.editor.slides[0].body_style.italic)
        self.assertFalse(self.editor.slides[0].title_style.italic)
        self.assertTrue(self.editor.app.layout.has_focus(self.editor.body))
