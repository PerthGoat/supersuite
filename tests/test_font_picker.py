import asyncio
import tempfile
import unittest
from unittest.mock import patch

from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from superwrite.app import SuperWrite
from superwrite.font_picker import FontPicker
from superwrite.model import RichDocument
from superwrite.system_fonts import ordered_families


class Output(DummyOutput):
    def get_size(self):
        return Size(rows=30, columns=100)


class FontPickerTests(unittest.IsolatedAsyncioTestCase):
    def test_system_family_names_are_sorted_and_deduplicated(self):
        families = ordered_families(["Courier New", " Arial ", "@Arial", "arial", "", "Yu Gothic", "bad\nname"])
        self.assertEqual(families, ("Arial", "Courier New", "Yu Gothic"))

    async def test_click_to_choose_family_and_edit_size(self):
        families = ("Courier New",) + tuple(f"Installed Family {index:02}" for index in range(20))
        doc = RichDocument("Selected text")
        doc.format_text(0, len(doc.text), font="Document Serif")
        doc.mark_saved()
        with tempfile.TemporaryDirectory() as directory, create_pipe_input() as pipe, \
                patch("superwrite.app.system_font_families", return_value=families):
            editor = SuperWrite([doc], config_dir=directory, input=pipe, output=Output())
            app = editor.app
            task = asyncio.create_task(app.run_async())

            def screen_lines():
                screen = app.renderer.last_rendered_screen
                return {y: "".join(row[x].char for x in range(100))
                        for y, row in screen.data_buffer.items()} if screen else {}

            def position(label):
                return next(((line.index(label)+1, y+1) for y, line in screen_lines().items()
                             if label in line), None)

            def click_at(x, y):
                pipe.send_text(f"\x1b[<0;{x};{y}M\x1b[<0;{x};{y}m")

            def click(label):
                point = position(label)
                assert point is not None, label
                click_at(*point)

            def scrollbar():
                screen = app.renderer.last_rendered_screen
                assert screen is not None
                bounds = next(bounds for window, bounds in screen.visible_windows_to_write_positions.items()
                              if isinstance(window.content, FontPicker))
                x = bounds.xpos+bounds.width-1
                y = bounds.ypos+1
                return x+1, y+1, "".join(screen.data_buffer[row][x].char for row in range(y, y+bounds.height-1))

            async def wait(check):
                async def poll():
                    while not check():
                        await asyncio.sleep(.01)
                try:
                    await asyncio.wait_for(poll(), 5)
                except TimeoutError:
                    self.fail("\n".join(screen_lines().values()))

            async def font_dialog():
                click("Format")
                await wait(lambda: position("Font…"))
                click("Font…")
                await wait(lambda: position("Size (6–72 pt)"))

            try:
                await wait(lambda: position("Format"))
                pipe.send_text("\x01")
                await wait(lambda: editor.range() == (0, len(doc.text)))
                await font_dialog()
                click("Family")
                await wait(lambda: position("Document Serif (document font)"))
                x, y, track = scrollbar()
                self.assertEqual(track, "██││││││")
                click_at(x, y+len(track)-1)
                await wait(lambda: position("Installed Family 13"))
                x, y, track = scrollbar()
                thumb_y = y+track.index("█")
                pipe.send_text(f"\x1b[<0;{x};{thumb_y}M\x1b[<32;{x};{y+len(track)-1}M"
                               f"\x1b[<0;{x};{y+len(track)-1}m")
                await wait(lambda: position("Installed Family 19"))
                self.assertTrue(scrollbar()[2].endswith("██"))
                self.assertFalse(doc.dirty)
                # Closing the list with Escape keeps the dialog and document unchanged.
                pipe.send_text("\x1b")
                await wait(lambda: not position("Installed Family 19"))
                self.assertEqual(editor.dialog_depth, 1)
                self.assertFalse(doc.dirty)

                click("Family")
                await wait(lambda: position("Installed Family 05"))
                x, y = position("Installed Family 05") or (0, 0)
                pipe.send_text(f"\x1b[<65;{x};{y}M"*3)
                await wait(lambda: position("Installed Family 13"))
                click("Installed Family 13")
                await wait(lambda: not position("Installed Family 12"))
                self.assertFalse(doc.dirty)

                x, y = position("Size (6–72 pt)") or (0, 0)
                pipe.send_text(f"\x1b[<0;{x+1};{y+1}M\x1b[<0;{x+1};{y+1}m\x01120")
                await wait(lambda: position("120"))
                click(" OK ")
                await wait(lambda: position("Enter a whole number from 6 to 72."))
                self.assertFalse(doc.dirty)

                pipe.send_text("\x0136")
                await wait(lambda: app.current_buffer.text == "36")
                click(" OK ")
                await wait(lambda: editor.dialog_depth == 0)
                self.assertEqual({(s.font, s.size) for s in doc.styles}, {("Installed Family 13", 36)})
                self.assertTrue(app.layout.has_focus(editor.editor))
                self.assertEqual(editor.range(), (0, len(doc.text)))

                await font_dialog()
                pipe.send_text("\r\x1b[H\r\t\x016")
                await wait(lambda: position("Size (6–72 pt)") and app.current_buffer.text == "6")
                click("Cancel")
                await wait(lambda: editor.dialog_depth == 0)
                self.assertEqual({(s.font, s.size) for s in doc.styles}, {("Installed Family 13", 36)})
            finally:
                app.exit()
                await task
