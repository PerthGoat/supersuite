import gc
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from weakref import ref

from prompt_toolkit.data_structures import Size
from prompt_toolkit.layout import Float, FloatContainer, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.output import ColorDepth, DummyOutput

from suite_files import RecentFiles
from terminal_ui import RecentMenu, SuiteLayout, create_terminal_output, refresh_terminal_background


class TerminalOutputTests(unittest.TestCase):
    def test_recent_files_persist_order_and_limit_and_ignore_bad_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory)
            recent = RecentFiles(config)
            recent.path.write_text(json.dumps(["relative.twp", None, "\0", 1]), encoding="utf-8")
            self.assertEqual(RecentFiles(config).paths, [])
            paths = [config / f"file{i}.twp" for i in range(10)]
            recent.remember(paths)
            self.assertEqual(RecentFiles(config).paths, paths[:1:-1])
            recent.remember([paths[5]])
            self.assertEqual(RecentFiles(config).paths, [paths[5], *[p for p in paths[:1:-1] if p != paths[5]]])
            recent.path.write_text("{invalid", encoding="utf-8")
            self.assertEqual(RecentFiles(config).paths, [])

    def test_recent_menu_disambiguates_matching_names(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory)
            paths = [config / folder / "notes.txt" for folder in ("spring", "fall")]
            opened = []
            menu = RecentMenu(config, opened.append)
            self.assertTrue(menu.children[0].disabled)
            menu.remember(*paths)
            self.assertNotEqual(menu.children[0].text, menu.children[1].text)
            for item in menu.children:
                assert item.handler is not None
                item.handler()
            self.assertEqual(opened, paths[::-1])

    def test_focus_history_releases_dismissed_dialog_windows(self):
        editor = Window(FormattedTextControl("Editor", focusable=True))
        popup = Window(FormattedTextControl("Dialog", focusable=True))
        root = FloatContainer(editor, [Float(popup)])
        layout = SuiteLayout(root, focused_element=editor)
        for _ in range(50):
            layout.focus(popup)
            layout.focus(editor)
        layout.update_parents_relations()
        self.assertEqual(layout._stack, [popup, editor])

        removed = ref(popup)
        root.floats.clear()
        del popup
        layout.update_parents_relations()
        self.assertEqual(layout._stack, [editor])
        gc.collect()
        self.assertIsNone(removed())
        self.assertIs(layout.current_window, editor)

    def test_other_outputs_are_preserved(self):
        output = DummyOutput()
        with patch("terminal_ui.create_output", return_value=output):
            self.assertIs(create_terminal_output(), output)

    def test_non_console_rendering_does_not_request_a_native_repaint(self):
        refresh_terminal_background(Mock(output=DummyOutput()))

    def test_ansi_windows_output_paints_the_entire_viewport(self):
        if sys.platform != "win32":
            self.skipTest("Windows console backend")
        from prompt_toolkit.output.windows10 import Windows10_Output

        console = Mock(stdout=io.StringIO())
        with patch("prompt_toolkit.output.windows10.Win32Output", return_value=console):
            # Retain the backend's color choice, including NO_COLOR mode.
            for depth in (None, ColorDepth.MONOCHROME, ColorDepth.DEPTH_4_BIT):
                original = Windows10_Output(console.stdout, default_color_depth=depth)
                with patch("terminal_ui.create_output", return_value=original):
                    output = create_terminal_output()
                self.assertEqual(output.get_default_color_depth(),
                                 original.get_default_color_depth())
                for left, top, columns, rows in ((0, 0, 100, 40), (0, 0, 62, 20),
                                                  (5, 12, 80, 25), (0, 0, 1, 1)):
                    with self.subTest(depth=depth, size=(columns, rows), origin=(left, top)):
                        console.get_win32_screen_buffer_info.return_value = SimpleNamespace(
                            srWindow=SimpleNamespace(Left=left, Top=top,
                                                     Right=left + columns - 1,
                                                     Bottom=top + rows - 1))
                        self.assertEqual(output.get_size(), Size(rows=rows, columns=columns))

    def test_legacy_windows_output_keeps_its_wrap_protection(self):
        if sys.platform != "win32":
            self.skipTest("Windows console backend")
        from prompt_toolkit.output.win32 import Win32Output

        output = object.__new__(Win32Output)
        with patch("terminal_ui.create_output", return_value=output):
            self.assertIs(create_terminal_output(), output)

    def test_render_requests_native_repaint_for_windows_backends(self):
        if sys.platform != "win32":
            self.skipTest("Windows console backend")
        from prompt_toolkit.output.win32 import Win32Output
        from prompt_toolkit.output.windows10 import Windows10_Output

        console = object.__new__(Win32Output)
        ansi = object.__new__(Windows10_Output)
        ansi.win32_output = console
        with patch("ctypes.windll.kernel32.GetConsoleWindow", return_value=123), \
                patch.object(Win32Output, "win32_refresh_window") as repaint:
            for output in (console, ansi):
                refresh_terminal_background(Mock(output=output))
            self.assertEqual(repaint.call_count, 2)
            # A detached console must not invalidate the whole desktop (HWND 0).
            with patch("ctypes.windll.kernel32.GetConsoleWindow", return_value=0):
                refresh_terminal_background(Mock(output=console))
            self.assertEqual(repaint.call_count, 2)
