import asyncio
import gc
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch
from weakref import ref

from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import DummyInput, create_pipe_input
from prompt_toolkit.output import DummyOutput

from suite_files import atomic_write
from supersheet.__main__ import main as sheet_main
from supersheet.app import SuperSheet
from supersheet.sheet import Sheet
from superslide.__main__ import main as slide_main
from superslide.app import SuperSlide
from superslide.deck import Slide, save_deck
from supersuite.launcher import SuiteApp, create_menu, run_launcher
from superwrite import default_config_dir
from superwrite.formats import load_document, save_document


ENTRIES = (
    SuiteApp("First App", "First description", "first_app"),
    SuiteApp("Second App", "Second description", "second_app"),
)
ROOT = Path(__file__).resolve().parents[1]


class MenuOutput(DummyOutput):
    def get_size(self):
        return Size(rows=24, columns=90)


class LauncherTests(unittest.IsolatedAsyncioTestCase):
    async def test_keyboard_selects_second_registered_app(self):
        with create_pipe_input() as pipe:
            app = create_menu(ENTRIES, input=pipe, output=MenuOutput())
            pipe.send_text("\x1b[B\r")
            self.assertEqual(await asyncio.wait_for(app.run_async(), 4), 1)

    async def test_click_opens_nonselected_app(self):
        with create_pipe_input() as pipe:
            app = create_menu(ENTRIES, input=pipe, output=MenuOutput())

            async def click_second_app():
                while app.renderer.last_rendered_screen is None:
                    await asyncio.sleep(.01)
                screen = app.renderer.last_rendered_screen
                for y, row in screen.data_buffer.items():
                    line = "".join(row[x].char for x in range(90))
                    if "Second App" in line:
                        x = line.index("Second App")+1
                        pipe.send_text(f"\x1b[<0;{x};{y+1}M\x1b[<0;{x};{y+1}m")
                        return
                self.fail("The second launcher entry did not render")

            result, _ = await asyncio.wait_for(asyncio.gather(app.run_async(), click_second_app()), 4)
            self.assertEqual(result, 1)

    async def test_escape_exits_launcher(self):
        with create_pipe_input() as pipe:
            app = create_menu(ENTRIES, input=pipe, output=MenuOutput())
            pipe.send_text("\x1b")
            self.assertIsNone(await asyncio.wait_for(app.run_async(), 4))

    def test_dispatch_returns_to_picker_and_reports_start_failures(self):
        menu = Mock()
        menu.run.side_effect = [1, 0, None]
        with (patch("supersuite.launcher.APPS", ENTRIES),
              patch("supersuite.launcher.create_menu", return_value=menu) as picker,
              patch("supersuite.launcher.subprocess.run",
                    side_effect=[subprocess.CompletedProcess([], 0), OSError("startup failed")]) as run):
            run_launcher()
        self.assertEqual(run.call_args_list, [
            call([sys.executable, "-m", "second_app"], check=False),
            call([sys.executable, "-m", "first_app"], check=False),
        ])
        self.assertEqual(picker.call_args_list, [
            call(ENTRIES, 0, ""), call(ENTRIES, 1, ""),
            call(ENTRIES, 0, "Could not start First App: startup failed"),
        ])


class PersistenceTests(unittest.TestCase):
    def test_command_line_releases_closed_startup_files_while_editor_runs(self):
        def close_sheet(editor: SuperSheet):
            original = ref(editor.sheet)
            asyncio.run(editor.close_sheet())
            gc.collect()
            self.assertIsNone(original())

        def close_deck(editor: SuperSlide, present: bool):
            original = ref(editor.slides[0])
            asyncio.run(editor.close_deck())
            gc.collect()
            self.assertIsNone(original())

        with tempfile.TemporaryDirectory() as directory, patch.object(sys.stdin, "isatty", return_value=True), \
                patch.object(sys.stdout, "isatty", return_value=True):
            folder = Path(directory)
            sheet = Sheet().save(folder / "startup.ssheet")
            deck = save_deck(folder / "startup.sslide", [Slide("First")])
            with patch.object(sys, "argv", ["supersheet", str(sheet)]), patch.object(SuperSheet, "run", close_sheet), \
                    patch("supersheet.app.SuperSheet", new=lambda *args, **kwargs: SuperSheet(
                        *args, **kwargs, input=DummyInput(), output=DummyOutput())):
                self.assertEqual(sheet_main(), 0)
            with patch.object(sys, "argv", ["superslide", str(deck)]), patch.object(SuperSlide, "run", close_deck), \
                    patch("superslide.app.SuperSlide", new=lambda *args, **kwargs: SuperSlide(
                        *args, **kwargs, input=DummyInput(), output=DummyOutput())):
                self.assertEqual(slide_main(), 0)

    def test_interrupted_backup_preserves_both_files_and_cleans_up(self):
        def fail_copy(source, destination):
            Path(destination).write_bytes(b"partial")
            raise OSError("disk full")

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            path = folder / "sample.twp"
            backup = folder / "sample.twp.bak"
            path.write_bytes(b"current")
            backup.write_bytes(b"previous")
            with patch("suite_files.shutil.copy2", side_effect=fail_copy), self.assertRaises(OSError):
                atomic_write(path, b"next", backup=True)
            self.assertEqual(path.read_bytes(), b"current")
            self.assertEqual(backup.read_bytes(), b"previous")
            self.assertEqual(set(folder.iterdir()), {path, backup})


class SuperWriteEntryPointTests(unittest.TestCase):
    def test_export_refuses_to_overwrite_any_input(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "first.txt"
            second = Path(directory) / "second.txt"
            first.write_text("First", encoding="utf-8")
            second.write_text("Second", encoding="utf-8")
            result = subprocess.run([sys.executable, "-m", "superwrite", str(first), str(second), "--export", str(second)],
                                    cwd=ROOT, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("different path", result.stderr)
            self.assertEqual(second.read_text(encoding="utf-8"), "Second")

    def test_standalone_export_and_legacy_launcher(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "welcome.html"
            result = subprocess.run([sys.executable, "-m", "superwrite", "--demo", "--export", str(output)],
                                    cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("SuperWrite", output.read_text(encoding="utf-8"))
            result = subprocess.run([sys.executable, str(ROOT / "texteditor_cmdline.py"), "--help"],
                                    cwd=directory, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("SuperWrite", result.stdout)

    def test_legacy_document_format_and_settings_remain_compatible(self):
        document = load_document(ROOT / "examples" / "welcome.twp")
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            path = save_document(document, home / "welcome.twp")
            self.assertEqual(load_document(path).state(), document.state())
            self.assertEqual(document.to_dict()["format"], "termword")
            with patch("superwrite.Path.home", return_value=home):
                current = home / ".superwrite"
                legacy = home / ".termword"
                self.assertEqual(default_config_dir(), current)
                legacy.mkdir()
                self.assertEqual(default_config_dir(), legacy)
                current.mkdir()
                self.assertEqual(default_config_dir(), current)
