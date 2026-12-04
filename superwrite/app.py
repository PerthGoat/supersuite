"""Keyboard and mouse driven terminal application built with prompt_toolkit."""
from __future__ import annotations

import asyncio
import bisect
import csv
import hashlib
import inspect
import json
import re
from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path

from prompt_toolkit import Application
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.clipboard import ClipboardData, InMemoryClipboard
from prompt_toolkit.completion import PathCompleter
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import ConditionalContainer, Dimension, Float, HSplit, VSplit, Window
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.margins import NumberedMargin, ScrollbarMargin
from prompt_toolkit.layout.processors import Processor, TabsProcessor, Transformation, TransformationInput
from prompt_toolkit.lexers import Lexer
from prompt_toolkit.selection import SelectionState
from prompt_toolkit.styles import Style
from prompt_toolkit.utils import get_cwidth
from prompt_toolkit.widgets import Button, Dialog, Label, MenuContainer, MenuItem, RadioList, TextArea

from terminal_ui import SuiteLayout, action_text, create_terminal_output, refresh_terminal_background
from true_render import InlineRender, Scene

from . import default_config_dir
from .font_picker import FontPicker
from .formats import atomic_write, export_document, load_document, save_document
from .model import Page, Paragraph, RichDocument, TextStyle
from .canvas import ObjectCanvas
from .objects import BORDERS, FLOWS, DocumentObject, compose, import_image, moved_position
from .raster_preview import DocumentPages
from .system_fonts import system_font_families


HELP = """SuperWrite • A word processor for your terminal

Start typing. Text wraps to the page's text width. Enter starts a paragraph.
Use arrows, Home/End, Ctrl+Home/End and Page Up/Down to move.
Hold Shift while moving to select, or Ctrl+A to select all.
Ctrl+Space starts/stops a selection. Click to position the cursor.

F10 / Alt+F,E,S,O,V,T,W,H     Open menus; arrows and Enter choose
Esc                         Cancel a dialog, menu, search or selection
F1                          This guide
Ctrl+N / Ctrl+O              New / open (Tab completes file paths)
Ctrl+S / F4                  Save as rich .twp / save as
Ctrl+Q / F7                  Exit / close document (prompts for changes)
F6 / Shift+F6                Next / previous document
Ctrl+Z / Ctrl+Y              Undo / redo, including formatting
Ctrl+C / Ctrl+X / Ctrl+V     Copy / cut / paste
Ctrl+B / Alt+I / Ctrl+U      Bold / italic / underline
Ctrl+L / Ctrl+E / Ctrl+R     Align paragraph left / center / right
Ctrl+F / F3 / F8             Find / next occurrence / replace
Ctrl+G                      Go to a paragraph
F2 / Alt+F3                 Reveal codes / paragraph and style inspector
F5                          Check spelling (offline English dictionary)
Ctrl+P                      Paginated fixed-pitch print preview
Alt+P                       Toggle live trueRender
Alt+M                       Switch trueRender between split and full pane
F9                          Insert a hard page break
Insert                      Toggle typeover

Format works on the selection, or on future typing when nothing is selected.
Paragraph options apply to all selected paragraphs. Heading styles generate
a table of contents. Bullets and numbering are paragraph styles.
Format > Font lets you choose an installed family and edit the point size.
Click the family field to browse, or use Enter and the arrow keys.
trueRender uses the installed family and point size. Both are saved and exported.

Tables are tab-separated editable rows. Insert > Table asks for rows/columns.
Edit cells with arrows and tabs; each Enter starts a row. Tools can import
CSV, sort selected paragraphs, or total a numeric table column.
Mail merge substitutes {{column}} fields from a UTF-8 CSV header row into
separate rich documents. Review and save each result in the Window menu.
Macros record text edits and formatting, and replay relative to the cursor.
Macro files are JSON data, never executable Python or shell commands.

Native .twp saves preserve text attributes, paragraphs, page layout, notes,
comments, bookmarks and metadata. Saving an existing file makes a .bak.
Every 30 seconds, changed documents receive a separate recovery snapshot.
Use File > Recover autosave after an interruption. Clean closing removes it.

Open: .twp, .docx, UTF-8 .txt/.md (Markdown opens as literal text).
Export: .txt, .md, .html, .rtf, .docx, .prn (paginated UTF-8 print file).
Export HTML for browser printing/PDF, or DOCX/RTF for a desktop processor.
DOCX import covers text, runs, basic paragraphs and tabular content.
Insert > Bordered textbox / Image as color ASCII embeds movable objects.
Objects stay visible while you edit body text. Click an object to select it,
or use F12 and then Tab to select with the keyboard. Click text or press Esc
to return to typing. Drag to move an object; drag its bottom-right ◆ to resize.
Double-click an object or press Enter when selected to edit it.
Arrows move; Shift+arrows resize. W chooses text flow; B chooses borders.
Delete removes the selected object. Ctrl+Z / Ctrl+Y undo / redo each change.
Text flow: square, left, right, top/bottom, behind or in front.
Images use Lanczos resizing and Floyd–Steinberg color dithering. Native
saves embed the original; HTML, DOCX and RTF keep colored ASCII layouts.
Plain text / Markdown / print layout keep the ASCII shapes without color.

Legacy .wpd, equations, printer drivers, and Corel macro languages
are outside this implementation. Tables have no merged cells or formulas.
Notes export as endnotes. Comments are document-level. Thesaurus is a small
offline shortlist. Preview uses fixed-pitch character/line units; exported
DOCX/HTML/RTF pagination depends on fonts and the receiving application.
"""


SYNONYMS = {
    "good": ["fine", "excellent", "sound", "useful"],
    "bad": ["poor", "harmful", "weak", "unfavorable"],
    "important": ["significant", "essential", "major", "crucial"],
    "write": ["compose", "draft", "record", "author"],
    "change": ["revise", "adjust", "alter", "modify"],
    "clear": ["plain", "distinct", "obvious", "lucid"],
    "help": ["assist", "support", "aid"], "fast": ["quick", "rapid", "swift"],
    "small": ["little", "compact", "brief"], "large": ["big", "extensive", "substantial"],
    "begin": ["start", "open", "commence"], "end": ["finish", "close", "conclude"],
    "show": ["display", "present", "demonstrate"], "use": ["apply", "employ", "utilize"],
    "idea": ["thought", "concept", "notion"], "new": ["fresh", "recent", "novel"],
}


def demo_document():
    doc = RichDocument("A little room to write.\n"
                       "SuperWrite /  TERMINAL EDITION\n\n"
                       "Your words, with room to grow.\n"
                       "A keyboard-first workspace inspired by WordPerfect for Unix. "
                       "Draft a letter, shape a report, or finish the chapter you started.\n\n"
                       "Make it yours\n"
                       "Select a phrase, then press Ctrl+B, Alt+I or Ctrl+U.\n"
                       "Open the Format menu for headings, lists and paragraph alignment.\n"
                       "Press F2 to inspect the formatting behind your words.\n\n"
                       "From first draft to final copy\n"
                       "Save rich documents with Ctrl+S. Export DOCX, HTML, RTF or Markdown.\n"
                       "Check spelling with F5; review the printed page with Ctrl+P.\n"
                       "Work with tables, CSV mail merge, bookmarks and recorded macros.\n\n"
                       "Press F1 for the guide, or Ctrl+N for a fresh page.")
    doc.paragraphs[0] = Paragraph(kind="heading1")
    doc.paragraphs[1] = Paragraph()
    doc.paragraphs[3] = Paragraph(kind="heading2")
    doc.paragraphs[6] = Paragraph(kind="heading2")
    doc.paragraphs[11] = Paragraph(kind="heading2")
    for row in (7, 8, 9, 12, 13, 14):
        doc.paragraphs[row] = Paragraph(kind="bullet")
    start = doc.text.index("Your words")
    doc.format_text(start, start + len("Your words"), italic=True)
    doc.title, doc.author = "A little room to write", ""
    doc.page = replace(doc.page, header="SuperWrite • A little room to write", footer="{page} / {pages}")
    doc._undo.clear()
    doc.mark_saved()
    return doc


class RichLexer(Lexer):
    def __init__(self, owner: SuperWrite):
        self.owner = owner

    def lex_document(self, document: Document) -> Callable[[int], StyleAndTextTuples]:
        lines = document.lines

        def get_line(row: int) -> StyleAndTextTuples:
            # BufferControl caches this function by text, which can match across tabs.
            doc = self.owner.doc
            if row >= len(doc.paragraphs) or row >= len(lines):
                return [("", "")]
            fragments: StyleAndTextTuples = []
            para = doc.paragraphs[row]
            start = document.translate_row_col_to_index(row, 0)
            for col, char in enumerate(lines[row]):
                index = start + col
                style = doc.styles[index] if index < len(doc.styles) else TextStyle()
                token = "class:editor"
                if style.color:
                    token += " " + style.color
                if para.kind.startswith("heading"):
                    token += " class:heading"
                for key, name in (("bold", "bold"), ("italic", "italic"), ("underline", "underline"), ("strike", "strike")):
                    if getattr(style, key):
                        token += " " + name
                if char == "\f":
                    char, token = "↡", "class:pagebreak"
                fragments.append((token, char))
            return fragments
        return get_line


class WordWrapProcessor(Processor):
    """Pad soft line endings so the terminal wraps at word boundaries.

    Display-only padding keeps logical text, selections, and saved files intact.
    prompt_toolkit composes these mappings with tab expansion and selections.
    """
    def __init__(self, owner):
        self.owner = owner

    def apply_transformation(self, transformation_input: TransformationInput) -> Transformation:
        ti = transformation_input
        chars = [(item[0], char, *item[2:]) for item in ti.fragments for char in item[1]]
        prefix = self.owner.doc.prefix(ti.lineno) if ti.lineno < len(self.owner.doc.paragraphs) else ""
        width = max(1, ti.width - get_cwidth(prefix))
        text = "".join(item[1] for item in chars)
        output, positions, col, display = [], [], 0, 0
        words = {m.start(): get_cwidth(m.group()) for m in re.finditer(r"\S+", text)}
        for index, item in enumerate(chars):
            length = words.get(index, 0)
            if length <= width and col and col + length > width:
                pad = width - col
                output.append(("", " " * pad))
                display += pad
                col = 0
            positions.append(display)
            output.append(item)
            display += len(item[1])
            col = (col + get_cwidth(item[1])) % width
        positions.append(display)
        return Transformation(output,
                              source_to_display=lambda i: positions[min(max(i, 0), len(positions)-1)],
                              display_to_source=lambda i: min(len(chars), max(0, bisect.bisect_right(positions, i)-1)))


class TableTabsProcessor(Processor):
    """Align cells across adjoining table rows without modifying their text."""
    def __init__(self, owner):
        self.owner = owner
        self.plain_tabs = TabsProcessor(tabstop=4, char1=" ", char2=" ")

    def apply_transformation(self, transformation_input: TransformationInput) -> Transformation:
        ti = transformation_input
        doc = self.owner.doc
        if ti.lineno >= len(doc.paragraphs) or doc.paragraphs[ti.lineno].kind != "table":
            return self.plain_tabs.apply_transformation(ti)
        widths = doc.table_widths(ti.lineno)
        chars = [(item[0], char, *item[2:]) for item in ti.fragments for char in item[1]]
        output, positions, column, cell_width, display = [], [], 0, 0, 0
        for item in chars:
            positions.append(display)
            if item[1] == "\t":
                count = max(1, widths[min(column, len(widths)-1)] - cell_width + 3)
                output.append((item[0], " " * count))
                display += count
                column, cell_width = column+1, 0
            else:
                output.append(item)
                display += 1
                cell_width += get_cwidth(item[1])
        positions.append(display)
        return Transformation(output, source_to_display=lambda i: positions[min(max(i, 0), len(positions)-1)],
                              display_to_source=lambda i: min(len(chars), max(0, bisect.bisect_right(positions, i)-1)))


class EditorBuffer(Buffer):
    def save_to_undo_stack(self, clear_redo_stack: bool = True) -> None:
        # RichDocument owns undo and redo for both editing surfaces.
        pass


class SuperWrite:
    def __init__(self, documents=None, config_dir=None, input=None, output=None):
        self.documents = documents or [RichDocument()]
        self.active = 0
        self.typing = TextStyle()
        self.syncing = False
        self.reveal = False
        self.overwrite = False
        self.dialog_depth = 0
        self.selected_object: int | None = None
        self.dialog_cancel: Callable[[], None] | None = None
        self.search = ("", False, False)
        self.message = "Ready  •  F1 guide   F10 menus   Ctrl+S save"
        self.recording = None
        self.recorded = []
        self.replaying = False
        self.config_dir = Path(config_dir) if config_dir is not None else default_config_dir()
        self.recovery_dir = self.config_dir / "recovery"
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.recovery_dir.mkdir(exist_ok=True)
        self.macros = {}
        try:
            self.macros = json.loads((self.config_dir / "macros.json").read_text(encoding="utf-8"))
            if not isinstance(self.macros, dict):
                self.macros = {}
        except (OSError, ValueError):
            pass
        buffer = EditorBuffer(read_only=Condition(lambda: self.selected_object is not None))
        self.editor = BufferControl(buffer=buffer, lexer=RichLexer(self), focus_on_click=True,
                                    input_processors=[TableTabsProcessor(self), WordWrapProcessor(self)])
        self.editor_window = Window(self.editor, height=Dimension(min=1), style="class:editor",
                                    wrap_lines=True, get_line_prefix=self.line_prefix,
                                    right_margins=[ScrollbarMargin(display_arrows=True)])
        self.canvas = ObjectCanvas(self, buffer)
        self.canvas_window = Window(self.canvas, style="class:editor", wrap_lines=False)
        self.raster = InlineRender(self.raster_scene, navigate=self.raster_turn)
        self.raster_pages: DocumentPages | None = None
        self.raster_layout_key = None
        self.raster_scene_key = None
        self.raster_frame: Scene | None = None
        self.raster_override: tuple[RichDocument, int, int | None, int] | None = None
        self.raster_index = 0
        self.editor.buffer.on_text_changed += self.text_changed
        self.editor.buffer.on_cursor_position_changed += self.cursor_changed
        self.bindings = self.make_bindings()
        self.menus = MenuContainer(body=self.body(), menu_items=self.menu_items())
        # Paint empty margins and padding too, so dismissing a float restores
        # the same background that was drawn before it opened.
        self.root = HSplit([Window(FormattedTextControl(self.titlebar), height=1, style="class:title"), self.menus],
                           style="class:workspace")
        self.app = Application(layout=SuiteLayout(self.root, focused_element=self.editor),
                               key_bindings=self.bindings, full_screen=True, mouse_support=True,
                               clipboard=InMemoryClipboard(), style=self.theme(),
                               min_redraw_interval=0.025, input=input,
                               output=output if output is not None else create_terminal_output(),
                               after_render=refresh_terminal_background)
        self.sync()

    @property
    def doc(self):
        return self.documents[self.active]

    @staticmethod
    def theme():
        return Style.from_dict({
            "": "bg:#102236 #dce5ec", "workspace": "bg:#102236 #dce5ec",
            "title": "bg:#071521 #f2bc70 bold",
            "menu-bar": "bg:#253e53 #d8e4ec", "menu-bar.selected-item": "bg:#f2bc70 #102236 bold",
            "menu": "bg:#253e53 #e4edf3", "menu.border": "#7894a7",
            "menu.selected-item": "bg:#f2bc70 #102236", "tabs": "bg:#172e42 #89a6bc",
            "tab-active": "bg:#345267 #ffffff bold", "toolbar": "bg:#172e42 #b6c9d8",
            "ruler": "#89a6bc", "editor": "bg:#203b50 #e4edf3", "heading": "#f2bc70 bold",
            "pagebreak": "#f2bc70", "prefix": "#62c8c0", "code": "bg:#172e42 #7ed1c7",
            "status": "bg:#253e53 #d7e5ee", "message": "bg:#071521 #f2bc70", "hint": "bg:#071521 #9bb4c7",
            "scrollbar.background": "bg:#172e42", "scrollbar.button": "bg:#527187",
            "selected-text": "bg:#46758d #ffffff", "dialog": "bg:#253e53 #edf3f7",
            "dialog frame.label": "bg:#253e53 #f2bc70 bold", "dialog.body": "bg:#253e53 #edf3f7",
            "dialog text-area": "bg:#102236 #ffffff", "button": "bg:#3c5b71 #ffffff",
            "dialog font-picker": "bg:#102236 #ffffff", "dialog font-picker.focused": "bg:#325369 #ffffff",
            "dialog font-picker.active": "bg:#46758d #ffffff bold", "dialog font-error": "#ffb395",
            "dialog font-picker.track": "bg:#102236 #597884", "dialog font-picker.thumb": "bg:#102236 #bce0ec",
            "button.focused": "bg:#f2bc70 #102236 bold", "radio.selected": "#f2bc70",
            "line-number": "#58748c", "line-number.current": "#f2bc70",
            "object-selected": "bg:#365b6d #ffcc77 bold",
        })

    def titlebar(self) -> StyleAndTextTuples:
        return [("", "  SuperWrite   /   " + (self.doc.title or "A room to write") + "   ·   1.0")]

    def body(self):
        paper = HSplit([
            Window(FormattedTextControl(self.ruler), height=1, style="class:ruler"),
            ConditionalContainer(self.editor_window, filter=Condition(lambda: not self.doc.objects)),
            ConditionalContainer(self.canvas_window, filter=Condition(lambda: bool(self.doc.objects))),
        ], style="class:editor")
        sized_page = HSplit([paper], width=lambda: self.doc.page.width-self.doc.page.left-self.doc.page.right+1)
        centered = VSplit([Window(width=Dimension(weight=1)), sized_page, Window(width=Dimension(weight=1))],
                          padding=2)
        return HSplit([
            Window(FormattedTextControl(self.tabs), height=1, style="class:tabs"),
            Window(FormattedTextControl(self.toolbar), height=1, style="class:toolbar"),
            self.raster.attach(paper, lambda: self.app.output.get_size().columns, normal=centered),
            ConditionalContainer(Window(FormattedTextControl(self.codes), height=3, style="class:code"),
                                 filter=Condition(lambda: self.reveal)),
            Window(FormattedTextControl(self.status), height=1, style="class:status"),
            Window(FormattedTextControl(lambda: "  " + self.message), height=1, style="class:message"),
            Window(FormattedTextControl(lambda: "  Tab Next object   Enter Edit   W Flow   B Border   Esc Deselect   ^Z Undo" if self.selected_object is not None else
                                        "  F1 Guide   F2 Codes   F5 Spelling   F6 Switch   F10 Menus   ^S Save"
                                        + ("   F12 Select object" if self.doc.objects else "")),
                   height=1, style="class:hint"),
        ])

    def tabs(self) -> StyleAndTextTuples:
        result: StyleAndTextTuples = []
        for index, doc in enumerate(self.documents):
            name = doc.path.name if doc.path else f"Untitled {index+1}"
            def select(event, i=index):
                if event.event_type.value == "MOUSE_UP":
                    self.switch(i)
            result.append(("class:tab-active" if index == self.active else "class:tabs",
                           f"  {index+1} {name}{' •' if doc.dirty else ''}  ", select))
        return result

    def toolbar(self):
        if item := self.current_object():
            return f"  {item.name} selected  │  {item.width}×{item.height} · {item.flow}  │  Drag to move · Drag corner to resize"
        para = self.doc.paragraphs[self.doc.row_at(self.editor.buffer.cursor_position)]
        s = self.typing
        flags = "  ".join(key.upper() for key in ("bold", "italic", "underline", "strike") if getattr(s, key)) or "Regular"
        return f"  {s.font} {s.size}pt   │   {flags}   │   {para.kind.title()} · {para.align.title()}   │   {'REC '+self.recording if self.recording else 'EDIT'}"

    def ruler(self):
        width = self.doc.page.width - self.doc.page.left - self.doc.page.right
        return "".join(str(i // 10 % 10) if i % 10 == 0 else "·" if i % 5 == 0 else "─" for i in range(1, width + 1))

    def line_prefix(self, row: int, wrap: int) -> StyleAndTextTuples:
        if row >= len(self.doc.paragraphs):
            return []
        prefix = self.doc.prefix(row)
        para = self.doc.paragraphs[row]
        if not wrap:
            line = self.editor.buffer.document.lines[row].expandtabs(4)
            width = self.doc.page.width - self.doc.page.left - self.doc.page.right
            gap = max(0, width - len(prefix) - len(line))
            if para.align == "center":
                prefix = " " * (gap // 2) + prefix
            elif para.align == "right":
                prefix = " " * gap + prefix
        else:
            prefix = " " * len(prefix)
        return [("class:prefix", prefix)]

    def codes(self):
        pos = self.editor.buffer.cursor_position
        para = self.doc.paragraphs[self.doc.row_at(pos)]
        around = self.doc.text[max(0, pos-35):pos] + "│" + self.doc.text[pos:pos+35]
        around = around.replace("\n", "[HRt]").replace("\t", "[Tab]").replace("\f", "[HPg]")
        return f"  REVEAL CODES  {around}\n  Paragraph: {para.kind}  Align: {para.align}  Indent: {para.indent}  Spacing: {para.spacing}\n  Attributes: {self.typing}"

    def status(self):
        document = self.editor.buffer.document
        words = self.doc.word_count()
        selection = self.range()
        return (f"  {'MODIFIED' if self.doc.dirty else 'SAVED'}   │   Ln {document.cursor_position_row+1}"
                f"  Col {document.cursor_position_col+1}   │   {words} words   │   "
                f"{selection[1]-selection[0]} selected   │   {'OVR' if self.overwrite else 'INS'}   │   UTF-8")

    def sync(self, cursor=None):
        if self.selected_object is not None and self.selected_object >= len(self.doc.objects):
            self.selected_object = None
        self.canvas.clear_pointer()
        self.canvas.scroll_y = None
        if not self.doc.objects:
            self.canvas.release_layout()
        self.syncing = True
        try:
            self.editor.buffer.selection_state = None
            self.editor.buffer.set_document(Document(self.doc.text, min(self.doc.cursor if cursor is None else cursor, len(self.doc.text))),
                                            bypass_readonly=True)
            if self.doc.styles:
                self.typing = self.doc.styles[max(0, self.editor.buffer.cursor_position-1)]
        finally:
            self.syncing = False
        if self.app.layout.has_focus(self.editor.buffer):
            self.focus_document()
        self.app.invalidate()

    def cursor_changed(self, buffer):
        if not self.syncing:
            self.canvas.scroll_y = None
            delta = buffer.cursor_position - self.doc.cursor
            if delta:
                self.record("move", delta)
            self.doc.cursor = buffer.cursor_position
            if self.doc.styles:
                self.typing = self.doc.styles[max(0, buffer.cursor_position-1)]

    def text_changed(self, buffer):
        if self.syncing:
            return
        old, new = self.doc.text, buffer.text
        start = 0
        while start < min(len(old), len(new)) and old[start] == new[start]:
            start += 1
        end_old, end_new = len(old), len(new)
        while end_old > start and end_new > start and old[end_old-1] == new[end_new-1]:
            end_old -= 1
            end_new -= 1
        value = new[start:end_new]
        self.record_edit(start, end_old, value)
        self.doc.replace(start, end_old, value, self.typing)
        self.doc.cursor = buffer.cursor_position

    def range(self):
        buffer = self.editor.buffer
        if buffer.selection_state:
            return buffer.document.selection_range()
        return buffer.cursor_position, buffer.cursor_position

    def notify(self, text):
        self.message = text
        self.app.invalidate()

    def start(self, function, *args):
        async def run():
            try:
                result = function(*args)
                if hasattr(result, "__await__"):
                    await result
            except Exception as exc:
                await self.info("Could not complete action", f"{type(exc).__name__}: {exc}")
        self.app.create_background_task(run())

    async def show(self, dialog, future, cancel=None, focus=None):
        self.canvas.clear_pointer()
        floating = Float(content=dialog)
        previous = self.dialog_cancel
        self.dialog_cancel = cancel or (lambda: future.set_result(None) if not future.done() else None)
        self.dialog_depth += 1
        self.menus.container.floats.append(floating)
        self.app.layout.focus(focus or dialog)
        self.app.invalidate()
        try:
            return await future
        finally:
            self.dialog_depth -= 1
            self.dialog_cancel = previous
            self.menus.container.floats.remove(floating)
            self.focus_document()
            self.app.invalidate()

    async def form(self, title, fields, description="", buttons=("OK", "Cancel")):
        future = asyncio.get_running_loop().create_future()
        controls = []
        body: list[Label | TextArea] = [Label(description)] if description else []
        for name, value in fields:
            field = TextArea(text=str(value), multiline=False, focus_on_click=True,
                             completer=PathCompleter(expanduser=True) if "path" in name.lower() or "file" in name.lower() else None)
            controls.append(field)
            body.extend([Label(name), field])
        def finish(label):
            if not future.done():
                future.set_result(None if label == "Cancel" else (label, [c.text for c in controls]))
        for index, control in enumerate(controls):
            def accept(buffer, i=index):
                if i+1 < len(controls):
                    self.app.layout.focus(controls[i+1])
                else:
                    finish(buttons[0])
                return True
            control.buffer.accept_handler = accept
        dialog = Dialog(title=title, body=HSplit(body, padding=1),
                        buttons=[Button(text=b, handler=lambda label=b: finish(label)) for b in buttons],
                        width=Dimension(preferred=78))
        return await self.show(dialog, future, focus=controls[0] if controls else None)

    async def info(self, title, text, wrap=True, width=72):
        future = asyncio.get_running_loop().create_future()
        area = TextArea(text=text, read_only=True, scrollbar=True, wrap_lines=wrap, height=Dimension(preferred=20), width=width)
        dialog = Dialog(title=title, body=area, buttons=[Button(text="Close", handler=lambda: future.set_result(None) if not future.done() else None)],
                        width=Dimension(preferred=width+8))
        await self.show(dialog, future, focus=area)

    async def choose(self, title, choices, description="", default=None):
        if not choices:
            await self.info(title, description or "No entries are available.")
            return None
        future = asyncio.get_running_loop().create_future()
        radio = RadioList(choices, default=default)
        if default is not None:
            radio._selected_index = next((i for i, (key, _) in enumerate(choices) if key == default), 0)
        body = HSplit(([Label(description)] if description else []) + [radio], padding=1)
        def select():
            if not future.done():
                # Arrow navigation alone should select the highlighted row.
                future.set_result(radio.values[radio._selected_index][0])
        dialog = Dialog(title=title, body=body, buttons=[Button("Choose", handler=select),
                        Button("Cancel", handler=lambda: future.set_result(None) if not future.done() else None)],
                        width=Dimension(preferred=76))
        return await self.show(dialog, future, focus=radio)

    def menu_items(self):
        def item(label, fn, *args):
            return MenuItem(label, handler=lambda: self.start(fn, *args))
        return [
            MenuItem("File", children=[item("New                    Ctrl+N", self.new), item("New from template…", self.template),
                item("Open…                  Ctrl+O", self.open), item("Insert file…", self.insert_file),
                item("Save                   Ctrl+S", self.save), item("Save as…                   F4", self.save, True),
                item("Export…", self.export), item("Print preview          Ctrl+P", self.preview),
                item("Recover autosave…", self.recover), item("Close                      F7", self.close), item("Exit                   Ctrl+Q", self.quit)]),
            MenuItem("Edit", children=[item("Undo                   Ctrl+Z", self.undo), item("Redo                   Ctrl+Y", self.redo),
                item("Cut                    Ctrl+X", self.cut), item("Copy                   Ctrl+C", self.copy),
                item("Paste                  Ctrl+V", self.paste), item("Select all             Ctrl+A", self.select_all),
                item("Change case…", self.change_case), item("Sort paragraphs…", self.sort), item("Typeover                  Ins", self.toggle_overwrite)]),
            MenuItem("Search", children=[item("Find…                  Ctrl+F", self.find), item("Find next                  F3", self.find_next),
                item("Replace…                   F8", self.replace_dialog), item("Go to paragraph…       Ctrl+G", self.goto),
                item("Set bookmark…", self.bookmark), item("Go to bookmark…", self.goto_bookmark)]),
            MenuItem("Insert", children=[item("Date and time", self.insert_date),
                item("Bordered textbox…", self.insert_textbox), item("Image as color ASCII…", self.insert_image),
                item("Select or deselect object  F12", self.toggle_object_selection),
                item("Edit selected object…", self.edit_object), item("Object text flow…", self.object_flow),
                item("Object border…", self.object_border),
                item("Page break                 F9", self.insert, "\f"), item("Special character…", self.symbol),
                item("Table…", self.table), item("Endnote…", self.note), item("Document comment…", self.comment),
                item("Table of contents", self.contents), item("Merge field…", self.merge_field)]),
            MenuItem("Format", children=[item("Bold                   Ctrl+B", self.toggle_style, "bold"),
                item("Italic                  Alt+I", self.toggle_style, "italic"), item("Underline              Ctrl+U", self.toggle_style, "underline"),
                item("Strikeout", self.toggle_style, "strike"), item("Font…", self.font), item("Paragraph…", self.paragraph),
                item("Style…", self.paragraph_style), item("Page setup…", self.page_setup), item("Document properties…", self.properties)]),
            MenuItem("View", children=[item("Reveal codes               F2", self.toggle_codes), item("Line numbers", self.toggle_lines),
                item("Print preview          Ctrl+P", self.preview), item("Toggle trueRender       Alt+P", self.true_render),
                item("Switch trueRender pane  Alt+M", self.switch_raster_pane),
                item("Word count", self.word_count), item("Notes and comments", self.show_notes)]),
            MenuItem("Tools", children=[item("Check spelling             F5", self.spelling), item("Thesaurus shortlist…", self.thesaurus),
                item("Import CSV table…", self.import_csv), item("Total table column…", self.table_total), item("Mail merge from CSV…", self.mail_merge),
                item("Record / stop macro…", self.record_macro), item("Play macro…", self.play_macro)]),
            MenuItem("Window", children=[item("Next document              F6", self.next_document, 1),
                item("Previous document    Shift+F6", self.next_document, -1), item("Switch document…", self.pick_document)]),
            MenuItem("Help", children=[item("Guide                      F1", self.info, "SuperWrite guide", HELP),
                item("About", self.info, "About SuperWrite", "SuperWrite 1.0\nAn independent Python terminal word processor.\nInspired by the WordPerfect 8 for Unix CD and user guide.\nNo Corel binaries or resources are required or incorporated.\n\nSee README.md for the feature map and limitations.")]),
        ]

    def make_bindings(self):
        kb = KeyBindings()
        available = Condition(lambda: not self.dialog_depth
                              and (self.app.layout.has_focus(self.editor.buffer)
                                   or self.app.layout.has_focus(self.menus.window)))
        document = available & Condition(lambda: self.app.layout.has_focus(self.editor.buffer))
        kb.add("escape", "p", filter=document)(lambda event: self.true_render())
        self.raster.add_bindings(kb, document)
        selected = Condition(lambda: self.selected_object is not None)
        editing = document & ~selected
        objects = document & selected
        flowed = editing & Condition(lambda: self.app.layout.has_focus(self.canvas))
        @kb.add("f12", filter=available)
        def select_object(event):
            self.toggle_object_selection()
        for key, function, args in [
            ("enter", self.edit_object, ()), ("w", self.object_flow, ()),
            ("b", self.object_border, ()), ("delete", self.remove_object, ()),
        ]:
            def object_action(event, fn=function, values=args):
                self.start(fn, *values)
            kb.add(key, filter=objects)(object_action)
        for key, delta in (("left", (-1, 0)), ("right", (1, 0)), ("up", (0, -1)), ("down", (0, 1))):
            def move_object(event, d=delta):
                self.adjust_object(*d)
            def resize_object(event, d=delta):
                self.adjust_object(*d, resize=True)
            kb.add(key, filter=objects)(move_object)
            kb.add("s-"+key, filter=objects)(resize_object)
        @kb.add("tab", filter=objects)
        def next_object(event):
            self.cycle_object(1)
        @kb.add("s-tab", filter=objects)
        def previous_object(event):
            self.cycle_object(-1)
        @kb.add("c-a", filter=Condition(lambda: bool(self.dialog_depth)))
        def select_field(event):
            buffer = event.app.current_buffer
            buffer.cursor_position = len(buffer.text)
            buffer.selection_state = SelectionState(original_cursor_position=0)
            buffer.selection_state.enter_shift_mode()
        common_actions = [
            ("c-n", self.new, ()), ("c-o", self.open, ()), ("c-s", self.save, ()), ("f4", self.save, (True,)),
            ("c-q", self.quit, ()), ("f7", self.close, ()), ("f1", self.info, ("SuperWrite guide", HELP)),
            ("f2", self.toggle_codes, ()), ("c-p", self.preview, ()),
            ("f6", self.next_document, (1,)), ("f18", self.next_document, (-1,)),
            ("c-z", self.undo, ()), ("c-_", self.undo, ()), ("c-y", self.redo, ()),
        ]
        text_actions = [
            ("f5", self.spelling, ()), ("c-a", self.select_all, ()),
            ("c-c", self.copy, ()), ("c-x", self.cut, ()), ("c-v", self.paste, ()),
            ("c-b", self.toggle_style, ("bold",)),
            ("c-u", self.toggle_style, ("underline",)), ("c-l", self.align, ("left",)),
            ("c-e", self.align, ("center",)), ("c-r", self.align, ("right",)),
            ("c-f", self.find, ()), ("f3", self.find_next, ()), ("f8", self.replace_dialog, ()),
            ("f9", self.insert, ("\f",)), ("enter", self.insert, ("\n",)),
            ("c-g", self.goto, ()), ("insert", self.toggle_overwrite, ()),
        ]
        for condition, actions in ((document, common_actions), (editing, text_actions)):
            for key, function, args in actions:
                def bind(event, fn=function, values=args):
                    if inspect.iscoroutinefunction(fn):
                        self.start(fn, *values)
                    else:
                        fn(*values)
                kb.add(key, filter=condition)(bind)
        @kb.add("c-x", "c-u", filter=document)
        def emacs_undo(event):
            self.undo()
        @kb.add("escape", "i", filter=editing)
        def italic(event):
            self.toggle_style("italic")
        @kb.add("escape", "f3", filter=editing)
        def codes(event):
            self.toggle_codes()
        @kb.add("c-space", filter=editing)
        def select(event):
            if self.editor.buffer.selection_state:
                self.editor.buffer.exit_selection()
            else:
                self.editor.buffer.start_selection()
        for key in ("left", "right", "up", "down", "home", "end", "c-home", "c-end"):
            def move(event, direction=key):
                buffer = self.editor.buffer
                start, end = self.range()
                selected = buffer.selection_state is not None
                buffer.exit_selection()
                if selected and direction in ("left", "right"):
                    buffer.cursor_position = start if direction == "left" else end
                elif direction == "left":
                    buffer.cursor_left()
                elif direction == "right":
                    buffer.cursor_right()
                elif direction == "up":
                    buffer.cursor_up()
                elif direction == "down":
                    buffer.cursor_down()
                elif direction == "home":
                    buffer.cursor_position += buffer.document.get_start_of_line_position()
                elif direction == "end":
                    buffer.cursor_position += buffer.document.get_end_of_line_position()
                elif direction == "c-home":
                    buffer.cursor_position = 0
                else:
                    buffer.cursor_position = len(buffer.text)
            kb.add(key, filter=editing)(move)
        for key, step in (("up", -1), ("down", 1), ("pageup", -1), ("pagedown", 1),
                          ("s-up", -1), ("s-down", 1)):
            def move_flowed(event, rows=step, page=key.startswith("page"), extend=key.startswith("s-")):
                buffer = self.editor.buffer
                if extend:
                    if buffer.selection_state is None:
                        buffer.start_selection()
                    if buffer.selection_state is not None:
                        buffer.selection_state.enter_shift_mode()
                else:
                    buffer.exit_selection()
                info = self.canvas_window.render_info
                self.canvas.move_visual(rows * (max(1, info.window_height-1) if page and info else 1))
            kb.add(key, filter=flowed)(move_flowed)
        @kb.add("f10", filter=available)
        def menu(event):
            if self.app.layout.has_focus(self.menus.window):
                self.focus_document()
            else:
                self.menus.selected_menu = [0]
                self.app.layout.focus(self.menus.window)
        for letter, index in (("f", 0), ("e", 1), ("s", 2), ("i", 3), ("o", 4), ("v", 5), ("t", 6), ("w", 7), ("h", 8)):
            # Alt+I opens Insert; Escape,I is used for italic only while editing.
            if letter == "i":
                continue
            def open_menu(event, i=index):
                self.menus.selected_menu = [i, 0]
                self.app.layout.focus(self.menus.window)
            kb.add("escape", letter, filter=available)(open_menu)
        @kb.add("escape", filter=available | Condition(lambda: self.dialog_cancel is not None))
        def escape(event):
            if self.dialog_cancel:
                self.dialog_cancel()
            elif self.app.layout.has_focus(self.menus.window):
                self.focus_document()
            elif self.selected_object is not None:
                self.toggle_object_selection()
            else:
                self.editor.buffer.exit_selection()
                self.notify("Selection cleared")
        @kb.add("tab", filter=editing)
        def tab(event):
            self.insert("\t")
        for key, backward in (("backspace", True), ("delete", False)):
            def delete_text(event, before=backward):
                start, end = self.range()
                if start == end:
                    if before:
                        start = max(0, start-1)
                    else:
                        end = min(len(self.doc.text), end+1)
                if start != end:
                    self.replace_text(start, end, "")
            kb.add(key, filter=editing)(delete_text)
        @kb.add(Keys.BracketedPaste, filter=editing)
        def paste_text(event):
            self.insert(event.data)
        @kb.add("<any>", filter=editing)
        def text(event):
            if event.data and all(ord(c) >= 32 or c in "\r\n" for c in event.data):
                value = event.data.replace("\r", "\n")
                self.insert(value, overwrite=self.overwrite)
        return kb

    def insert(self, value, overwrite=False):
        start, end = self.range()
        if start == end and overwrite and value and "\n" not in value:
            end = min(len(self.doc.text), start + len(value))
            newline = self.doc.text.find("\n", start, end)
            if newline >= 0:
                end = newline
        self.replace_text(start, end, value)

    def replace_text(self, start: int, end: int, value: str):
        self.record_edit(start, end, value)
        self.doc.replace(start, end, value, self.typing)
        self.sync()

    def record_edit(self, start: int, end: int, value: str):
        if self.recording and not self.replaying:
            cursor = self.doc.cursor
            self.recorded.append(["edit", start-cursor, end-cursor, value, asdict(self.typing)])

    def insert_date(self):
        self.insert(datetime.now().strftime("%B %d, %Y %H:%M"))

    def focus_document(self):
        target = self.canvas if self.doc.objects else self.editor
        if not self.app.layout.has_focus(target):
            self.app.layout.focus(target)

    def current_object(self) -> DocumentObject | None:
        index = self.selected_object
        return self.doc.objects[index] if index is not None and 0 <= index < len(self.doc.objects) else None

    def toggle_object_selection(self):
        self.canvas.clear_pointer()
        self.canvas.scroll_y = None
        if self.selected_object is not None:
            self.selected_object = None
            self.notify("Text editing • click an object to select it")
        elif self.doc.objects:
            self.cycle_object(1)
            self.notify("Tab selects the next object • Enter edits • Esc deselects")
        else:
            self.notify("Insert a textbox or image to select it")
        self.focus_document()

    def cycle_object(self, delta):
        if self.doc.objects:
            self.canvas.clear_pointer()
            self.canvas.scroll_y = None
            self.editor.buffer.exit_selection()
            self.selected_object = ((self.selected_object if self.selected_object is not None else -1)+delta) % len(self.doc.objects)
            self.app.invalidate()

    def show_object(self, item):
        self.selected_object = self.doc.add_object(item)
        self.editor.buffer.exit_selection()
        self.canvas.clear_pointer()
        self.canvas.scroll_y = None
        self.focus_document()
        self.notify("Object inserted • drag to move • Enter edits • click text to resume typing")

    async def insert_textbox(self):
        # Editing remains multiline, so boxes can contain ordinary paragraphs.
        result = await self.textbox_form("Insert bordered textbox", "Your text here", 24, 6, 0, 0)
        if result:
            text, width, height, x, y = result
            self.show_object(DocumentObject(anchor=self.doc.cursor, text=text, width=width, height=height, x=x, y=y))

    async def textbox_form(self, title, text, width, height, x, y):
        future = asyncio.get_running_loop().create_future()
        content = TextArea(text=text, multiline=True, height=5, scrollbar=True)
        size = TextArea(text=f"{width},{height}", multiline=False)
        position = TextArea(text=f"{x},{y}", multiline=False)
        def finish():
            if not future.done():
                future.set_result((content.text, size.text, position.text))
        body = HSplit([Label("Textbox text (Tab moves to size; Enter adds a line)"), content,
                       Label("Width,height in cells (overflow is clipped; enlarge to reveal)"), size,
                       Label("Column,line offset from anchor paragraph"), position], padding=1)
        dialog = Dialog(title=title, body=body, buttons=[Button("OK", handler=finish),
                        Button("Cancel", handler=lambda: future.set_result(None) if not future.done() else None)],
                        width=Dimension(preferred=76))
        result = await self.show(dialog, future, focus=content)
        if result:
            text, dimensions, coordinates = result
            width, height = map(int, dimensions.split(","))
            x, y = map(int, coordinates.split(","))
            self.validate_geometry(width, height, x, y)
            return text, width, height, x, y
        return None

    def validate_geometry(self, width, height, x, y):
        page_width = self.doc.page.width-self.doc.page.left-self.doc.page.right
        DocumentObject(width=width, height=height, x=x, y=y).validate(len(self.doc.text))
        if x+width > page_width:
            raise ValueError(f"Object must fit inside the {page_width}-column text area.")

    async def insert_image(self):
        result = await self.form("Insert image as color ASCII", [("Image file path (PNG, JPEG, GIF, BMP, WebP)", ""),
                                 ("Width in terminal columns (4–200)", "28")],
                                 "Embedded original • Lanczos resize • Floyd–Steinberg color dithering")
        if result:
            path, columns = result[1]
            encoded, (pw, ph) = import_image(path)
            width = int(columns)
            # Most terminal cells are about twice as tall as they are wide.
            height = max(3, min(100, round(width*ph/pw/2)))
            self.validate_geometry(width, height, 0, 0)
            self.show_object(DocumentObject(kind="image", name=Path(path).name, anchor=self.doc.cursor,
                                           width=width, height=height, border="none", image=encoded))

    async def edit_object(self):
        item = self.current_object()
        index = self.selected_object
        if item is None or index is None:
            self.notify("Click an object or press F12 to select it first")
            return
        if item.kind == "textbox":
            result = await self.textbox_form("Edit textbox", item.text, item.width, item.height, item.x, item.y)
            if result:
                text, width, height, x, y = result
                self.doc.update_object(index, text=text, width=width, height=height, x=x, y=y)
        else:
            result = await self.form("Image size and position", [("Width,height in terminal cells", f"{item.width},{item.height}"),
                                     ("Column,line offset from anchor paragraph", f"{item.x},{item.y}"),
                                     ("Keep source aspect ratio (yes/no)", "yes")],
                                     "Resize always renders again from the embedded original; dragging ◆ allows free resizing.")
            if result:
                dimensions, position, aspect = result[1]
                width, height = map(int, dimensions.split(","))
                x, y = map(int, position.split(","))
                if aspect.lower() not in ("yes", "no"):
                    raise ValueError("Keep aspect ratio must be yes or no.")
                if aspect.lower() == "yes":
                    from .objects import decode_image
                    source = decode_image(item.image)
                    inset = int(item.border != "none")*2
                    height = max(3, round((width-inset)*source.height/source.width/2)+inset)
                self.validate_geometry(width, height, x, y)
                self.doc.update_object(index, width=width, height=height, x=x, y=y)
        self.app.invalidate()

    async def object_flow(self):
        index = self.selected_object
        item = self.current_object()
        if item is None or index is None:
            self.notify("Select an object first")
            return
        labels = ("Square — text on both sides", "Left — text only to the left", "Right — text only to the right",
                  "Top and bottom — reserve full lines",
                  "Behind text — text paints over object", "In front of text — object covers text")
        flow = await self.choose("Text flow", list(zip(FLOWS, labels)),
                                 "Applies to images and textboxes. Positions follow the anchor paragraph.", default=item.flow)
        if flow:
            self.doc.update_object(index, flow=flow)
            self.notify("Text flow: " + flow)

    async def object_border(self):
        index = self.selected_object
        item = self.current_object()
        if item is None or index is None:
            return
        border = await self.choose("Object border", list(zip(BORDERS, ("Single line", "Double line", "No border"))), default=item.border)
        if border:
            self.doc.update_object(index, border=border)

    def adjust_object(self, dx, dy, resize=False):
        item = self.current_object()
        index = self.selected_object
        if item is None or index is None:
            return
        self.canvas.clear_pointer()
        self.canvas.scroll_y = None
        width = self.doc.page.width-self.doc.page.left-self.doc.page.right
        if resize:
            changes = dict(width=max(4, min(width-item.x, item.width+dx)), height=max(3, min(100, item.height+dy)))
        else:
            layout = compose(self.doc)
            top = next(b[2] for b in layout.bounds if b[0] == index)
            changes = moved_position(self.doc, index, item,
                                     max(0, min(width-min(item.width, width), item.x+dx)), top+dy, layout.row_lines)
        self.doc.update_object(index, **changes)
        self.app.invalidate()

    def remove_object(self):
        if self.current_object() is not None and self.selected_object is not None:
            self.canvas.clear_pointer()
            self.canvas.scroll_y = None
            self.doc.delete_object(self.selected_object)
            self.selected_object = min(self.selected_object or 0, len(self.doc.objects)-1) if self.doc.objects else None
            if not self.doc.objects:
                self.canvas.release_layout()
            self.focus_document()
            self.app.invalidate()

    def select_all(self):
        self.editor.buffer.cursor_position = len(self.doc.text)
        self.editor.buffer.selection_state = SelectionState(original_cursor_position=0)

    def copy(self):
        start, end = self.range()
        if start == end:
            self.notify("Select text with Shift+arrows or Ctrl+A first")
            return
        value = self.doc.text[start:end]
        self.app.clipboard.set_data(ClipboardData(value))
        self._rich_clipboard = (value, self.doc.styles[start:end])
        self.notify(f"Copied {end-start} characters to the editor clipboard")

    def cut(self):
        start, end = self.range()
        if start != end:
            self.copy()
            self.insert("")

    def paste(self):
        value = self.app.clipboard.get_data().text
        start, _ = self.range()
        self.insert(value)
        rich = getattr(self, "_rich_clipboard", None)
        if rich and rich[0] == value:
            self.doc.styles[start:start+len(value)] = rich[1]
            self.app.invalidate()

    def undo(self):
        if self.doc.undo():
            self.sync()
            self.notify("Undone")

    def redo(self):
        if self.doc.redo():
            self.sync()
            self.notify("Redone")

    def toggle_style(self, attribute):
        start, end = self.range()
        value = not (all(getattr(s, attribute) for s in self.doc.styles[start:end]) if start != end else getattr(self.typing, attribute))
        self.typing = replace(self.typing, **{attribute: value})
        self.doc.format_text(start, end, **{attribute: value})
        self.record("style", attribute, value, start-self.doc.cursor, end-self.doc.cursor)
        self.notify(f"{attribute.title()} {'on' if value else 'off'}")

    def align(self, value):
        start, end = self.range()
        self.doc.format_paragraph(start, end, align=value)
        self.record("paragraph", {"align": value}, start-self.doc.cursor, end-self.doc.cursor)
        self.app.invalidate()

    async def font(self):
        future: asyncio.Future[tuple[str, int] | None] = asyncio.get_running_loop().create_future()
        family = FontPicker(system_font_families(), self.typing.font)
        size = TextArea(text=str(self.typing.size), multiline=False, focus_on_click=True)
        error = ""

        def apply():
            nonlocal error
            try:
                points = int(size.text)
            except ValueError:
                points = 0
            if 6 <= points <= 72:
                if not future.done():
                    future.set_result((family.value, points))
            else:
                error = "Enter a whole number from 6 to 72."
                self.app.layout.focus(size)

        def accept(_buffer):
            apply()
            return True

        def cancel():
            if not future.done():
                future.set_result(None)

        size.buffer.accept_handler = accept
        dialog = Dialog(title="Font", width=Dimension(preferred=64), body=HSplit([
            Label(action_text("Family", family.toggle)), family.window,
            Window(height=1),
            Label(action_text("Size (6–72 pt)", lambda: self.app.layout.focus(size))), size,
            ConditionalContainer(Label(lambda: error, style="class:font-error"), filter=Condition(lambda: bool(error))),
        ]), buttons=[Button("OK", handler=apply), Button("Cancel", handler=cancel)])
        result = await self.show(dialog, future, focus=family)
        if result is not None:
            name, points = result
            self.typing = replace(self.typing, font=name, size=points)
            self.doc.format_text(*self.range(), font=name, size=points)

    async def paragraph(self):
        para = self.doc.paragraphs[self.doc.row_at(self.editor.buffer.cursor_position)]
        result = await self.form("Paragraph", [("Alignment (left, center, right, justify)", para.align),
                                 ("Indent (0–40 columns)", para.indent), ("Line spacing (1 or 2)", para.spacing)])
        if result:
            align, indent, spacing = result[1]
            indent, spacing = int(indent), int(spacing)
            start, end = self.range()
            self.doc.format_paragraph(start, end, align=align, indent=indent, spacing=spacing)
            self.record("paragraph", dict(align=align, indent=indent, spacing=spacing),
                        start-self.doc.cursor, end-self.doc.cursor)

    async def paragraph_style(self):
        value = await self.choose("Paragraph style", [(key, name) for key, name in [
            ("body", "Body"), ("heading1", "Heading 1"), ("heading2", "Heading 2"),
            ("bullet", "Bulleted list"), ("numbered", "Numbered list"), ("table", "Table row (tab-separated cells)")]])
        if value:
            start, end = self.range()
            self.doc.format_paragraph(start, end, kind=value)
            self.record("paragraph", {"kind": value}, start-self.doc.cursor, end-self.doc.cursor)

    async def page_setup(self):
        page = self.doc.page
        fields = [("Width / height (columns,lines)", f"{page.width},{page.height}"),
                  ("Margins (left,right,top,bottom)", f"{page.left},{page.right},{page.top},{page.bottom}"),
                  ("Header ({page} and {pages} supported)", page.header),
                  ("Footer (blank uses page number)", page.footer), ("Page numbers (yes/no)", "yes" if page.numbers else "no")]
        result = await self.form("Page setup", fields, "Print units: 10 columns/inch and 6 lines/inch. Default 8 × 10 inches.")
        if result:
            dimensions, margins, header, footer, numbers = result[1]
            width, height = map(int, dimensions.split(","))
            left, right, top, bottom = map(int, margins.split(","))
            if numbers.lower() not in ("yes", "no"):
                raise ValueError("Page numbers must be yes or no.")
            page = Page(width, height, left, right, top, bottom, header, footer, numbers.lower() == "yes")
            page.validate()
            self.doc.checkpoint()
            self.doc.page = page

    async def properties(self):
        result = await self.form("Document properties", [("Title", self.doc.title), ("Author", self.doc.author)])
        if result:
            self.doc.checkpoint()
            self.doc.title, self.doc.author = result[1]

    def toggle_codes(self):
        self.reveal = not self.reveal
        self.app.invalidate()

    def toggle_lines(self):
        show = not self.editor_window.left_margins
        self.editor_window.left_margins = [NumberedMargin()] if show else []
        self.canvas_window.left_margins = [NumberedMargin()] if show else []
        self.app.invalidate()

    def toggle_overwrite(self):
        self.overwrite = not self.overwrite
        self.app.invalidate()

    def switch(self, index):
        self.doc.cursor = self.editor.buffer.cursor_position
        self.active = index % len(self.documents)
        self.canvas.release_layout()
        self.typing = TextStyle()
        self.selected_object = None
        self.sync()
        self.focus_document()

    def next_document(self, delta):
        self.switch(self.active + delta)

    def new(self):
        self.documents.append(RichDocument())
        self.switch(len(self.documents)-1)
        self.notify("New document")

    async def template(self):
        name = await self.choose("New from template", [(v, v) for v in ("Blank", "Letter", "Report", "Meeting notes", "Welcome")])
        if name is None:
            return
        if name == "Welcome":
            doc = demo_document()
        else:
            values = {"Blank": "", "Letter": f"{datetime.now():%B %d, %Y}\n\nDear {{recipient}},\n\nWrite your letter here.\n\nSincerely,\nYour name",
                      "Report": "Report title\nExecutive summary\nWrite the summary here.\nFindings\nDescribe the findings here.\nRecommendations\nList the next steps here.",
                      "Meeting notes": f"Meeting notes\n{datetime.now():%B %d, %Y}\nAttendees\n\nAgenda\n\nDecisions\n\nAction items\n"}
            doc = RichDocument(values[name])
            if name in ("Report", "Meeting notes"):
                doc.paragraphs[0] = Paragraph(kind="heading1")
                for row in ((1, 3, 5) if name == "Report" else (2, 4, 6, 8)):
                    doc.paragraphs[row] = Paragraph(kind="heading2")
        self.documents.append(doc)
        if name != "Blank":
            doc._saved = None
        self.switch(len(self.documents)-1)

    async def open(self):
        result = await self.form("Open document", [("File path", "")], "Open .twp, .docx or UTF-8 .txt/.md. Tab completes paths.")
        if result:
            path = Path(result[1][0]).expanduser().resolve()
            for index, doc in enumerate(self.documents):
                if doc.path == path:
                    self.switch(index)
                    return
            doc = load_document(path)
            self.documents.append(doc)
            self.switch(len(self.documents)-1)
            self.notify(f"Opened {path.name}")

    async def insert_file(self):
        result = await self.form("Insert file", [("File path", "")])
        if result:
            other = load_document(result[1][0])
            start, _ = self.range()
            self.insert(other.text)
            self.doc.styles[start:start+len(other.text)] = other.styles
            self.notify("Inserted text and character attributes")

    async def confirm_overwrite(self, path):
        if not path.exists():
            return True
        result = await self.form("Replace existing file?", [], f"{path}\nThe current file already exists.", ("Replace", "Cancel"))
        return bool(result)

    async def save(self, save_as=False):
        path = self.doc.path
        if save_as or path is None or path.suffix.lower() != ".twp":
            result = await self.form("Save rich document", [("File path (.twp)", str(path.with_suffix('.twp')) if path else str(Path.cwd() / "Untitled.twp"))],
                                     "Preserves all formatting. Existing versions are kept as .bak.")
            if not result:
                return False
            path = Path(result[1][0]).expanduser().resolve()
            if not path.suffix:
                path = path.with_suffix(".twp")
            if any(d is not self.doc and d.path == path for d in self.documents):
                raise ValueError("That file is open in another document. Switch to it first.")
            if not await self.confirm_overwrite(path):
                return False
        old_recovery = self.recovery_path(self.doc)
        save_document(self.doc, path)
        old_recovery.unlink(missing_ok=True)
        self.clear_recovery(self.doc)
        self.notify(f"Saved {path}")
        return True

    async def export(self):
        base = self.doc.path.with_suffix(".docx") if self.doc.path else Path.cwd() / "Untitled.docx"
        result = await self.form("Export a copy", [("File path", str(base))],
                                 "Choose .txt, .md, .html, .rtf, .docx or .prn. Save .twp to preserve every feature.")
        if result:
            path = Path(result[1][0]).expanduser().resolve()
            if any(d.path == path for d in self.documents):
                raise ValueError("Choose a different path from an open document.")
            if await self.confirm_overwrite(path):
                export_document(self.doc, path)
                self.notify(f"Exported {path.name}; native document still {'needs saving' if self.doc.dirty else 'saved'}")

    async def close(self):
        if self.doc.dirty:
            result = await self.form("Unsaved changes", [], f"Save changes to {self.doc.path or 'Untitled'}?", ("Save", "Discard", "Cancel"))
            if not result or (result[0] == "Save" and not await self.save()):
                return False
        self.clear_recovery(self.doc)
        self.documents.pop(self.active)
        if not self.documents:
            self.documents.append(RichDocument())
        self.active = min(self.active, len(self.documents)-1)
        self.selected_object = None
        self.canvas.release_layout()
        self.release_raster_layout()
        self.raster.viewport.clear()
        self.typing = TextStyle()
        self.sync()
        self.notify("Document closed")
        return True

    async def quit(self):
        # Resolve each dirty document without closing any until all decisions succeed.
        for index in range(len(self.documents)):
            self.switch(index)
            if self.doc.dirty:
                result = await self.form("Unsaved changes", [], f"Save changes to {self.doc.path or f'Untitled {index+1}'}?", ("Save", "Discard", "Cancel"))
                if not result or (result[0] == "Save" and not await self.save()):
                    return
        for doc in self.documents:
            self.clear_recovery(doc)
        self.app.exit()

    async def pick_document(self):
        value = await self.choose("Switch document", [(i, f"{i+1}. {d.path or 'Untitled'}{' • modified' if d.dirty else ''}")
                                                       for i, d in enumerate(self.documents)])
        if value is not None:
            self.switch(value)

    def recovery_path(self, doc):
        if doc._recovery_id is None:
            import uuid
            doc._recovery_id = uuid.uuid4().hex
        key = str(doc.path) if doc.path else doc._recovery_id
        return self.recovery_dir / (hashlib.sha256(key.encode()).hexdigest()[:24] + ".twp")

    def autosave_once(self):
        for doc in self.documents:
            if doc.dirty:
                payload = doc.to_dict()
                payload["recovery_source"] = str(doc.path) if doc.path else "Untitled"
                atomic_write(self.recovery_path(doc), (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))

    def clear_recovery(self, doc):
        self.recovery_path(doc).unlink(missing_ok=True)
        if doc._recovered_from is not None:
            doc._recovered_from.unlink(missing_ok=True)

    async def autosave_loop(self):
        while True:
            await asyncio.sleep(30)
            try:
                self.autosave_once()
            except OSError as exc:
                self.notify(f"Recovery snapshot failed: {exc}")

    async def recover(self):
        entries = []
        for path in self.recovery_dir.glob("*.twp"):
            try:
                modified = path.stat().st_mtime
                data = json.loads(path.read_text(encoding="utf-8"))
                source = data.get("recovery_source", path.name) if isinstance(data, dict) else None
                if isinstance(source, str):
                    entries.append((modified, str(path), f"{source}  {datetime.fromtimestamp(modified):%m/%d %H:%M}"))
                del data
            except (OSError, ValueError, RecursionError):
                continue
        choices = [(path, label) for _, path, label in sorted(entries, reverse=True)]
        value = await self.choose("Recover autosave", choices, "Recovered copies open as unsaved documents. Originals stay on disk.")
        if value:
            doc = load_document(value)
            doc.path, doc._saved = None, None
            doc._recovered_from = Path(value)
            self.documents.append(doc)
            self.switch(len(self.documents)-1)
            self.notify("Recovered copy — save it to keep your changes")

    async def find(self):
        result = await self.form("Find", [("Text", self.search[0]), ("Case sensitive (yes/no)", "yes" if self.search[1] else "no"),
                                 ("Whole word (yes/no)", "yes" if self.search[2] else "no")])
        if result:
            query, case, whole = result[1]
            if case.lower() not in ("yes", "no") or whole.lower() not in ("yes", "no"):
                raise ValueError("Use yes or no for search options.")
            self.search = query, case.lower() == "yes", whole.lower() == "yes"
            self.find_next()

    def select_range(self, start, end):
        self.editor.buffer.cursor_position = end
        self.editor.buffer.selection_state = SelectionState(original_cursor_position=start)
        self.app.invalidate()

    def find_next(self):
        query, case, whole = self.search
        if not query:
            self.start(self.find)
            return
        match = self.doc.find(query, self.editor.buffer.cursor_position, case, whole)
        if match:
            self.select_range(*match)
            self.notify(f"Found “{query}” — F3 for next (wraps at end)")
        else:
            self.notify(f"No matches for “{query}”")

    async def replace_dialog(self):
        result = await self.form("Replace", [("Find", self.search[0]), ("Replace with", ""),
                                 ("Case sensitive (yes/no)", "no"), ("Whole word (yes/no)", "no")],
                                 "Replace next highlights a match for review. Replace all is one undo step.", ("Replace next", "Replace all", "Cancel"))
        if not result:
            return
        query, value, case, whole = result[1]
        if not query:
            raise ValueError("Find text cannot be empty.")
        if case.lower() not in ("yes", "no") or whole.lower() not in ("yes", "no"):
            raise ValueError("Use yes or no for search options.")
        self.search = query, case.lower() == "yes", whole.lower() == "yes"
        if result[0] == "Replace all":
            count = self.doc.replace_all(query, value, *self.search[1:])
            self.sync()
            self.notify(f"Replaced {count} occurrences")
        else:
            match = self.doc.find(query, self.editor.buffer.cursor_position, *self.search[1:])
            if not match:
                self.notify("No matches")
                return
            self.select_range(*match)
            answer = await self.form("Replace this occurrence?", [], f"Replace “{self.doc.text[match[0]:match[1]]}” with “{value}”?", ("Replace", "Cancel"))
            if answer:
                self.doc.replace(match[0], match[1], value)
                self.sync()

    async def goto(self):
        result = await self.form("Go to paragraph", [(f"Paragraph (1–{len(self.doc.paragraphs)})", "1")])
        if result:
            row = int(result[1][0])
            if not 1 <= row <= len(self.doc.paragraphs):
                raise ValueError("Paragraph is outside this document.")
            self.editor.buffer.cursor_position = sum(len(line)+1 for line in self.doc.text.split("\n")[:row-1])

    async def bookmark(self):
        result = await self.form("Set bookmark", [("Name", "")])
        if result and result[1][0].strip():
            self.doc.checkpoint()
            self.doc.bookmarks[result[1][0].strip()] = self.editor.buffer.cursor_position
            self.notify("Bookmark set")

    async def goto_bookmark(self):
        name = await self.choose("Go to bookmark", [(k, k) for k in self.doc.bookmarks])
        if name:
            self.editor.buffer.cursor_position = self.doc.bookmarks[name]

    async def change_case(self):
        start, end = self.range()
        if start == end:
            self.notify("Select the text to change first")
            return
        name = await self.choose("Change case", [(v, v.title()) for v in ("upper", "lower", "title", "swapcase")])
        if name:
            value = getattr(self.doc.text[start:end], name)()
            self.insert(value)

    async def sort(self):
        start, end = self.range()
        first = self.doc.text.rfind("\n", 0, start) + 1
        last = self.doc.text.find("\n", max(start, end-1))
        last = len(self.doc.text) if last < 0 else last
        if start == end:
            first, last = 0, len(self.doc.text)
        direction = await self.choose("Sort paragraphs", [(False, "Ascending (A–Z)"), (True, "Descending (Z–A)")],
                                      "Sorts whole selected paragraphs, or the entire document when nothing is selected.")
        if direction is None:
            return
        lines = self.doc.text[first:last].split("\n")
        first_row = self.doc.row_at(first)
        offset, blocks = first, []
        starts = []
        for index, line in enumerate(lines):
            starts.append(offset)
            blocks.append((line, self.doc.styles[offset:offset+len(line)], self.doc.paragraphs[first_row+index], index))
            offset += len(line) + 1
        blocks.sort(key=lambda block: block[0].casefold(), reverse=direction)
        bookmarks, objects = self.doc.bookmarks.copy(), self.doc.objects.copy()
        self.doc.replace(first, last, "\n".join(b[0] for b in blocks))
        offset = first
        destinations = [0] * len(blocks)
        for index, (line, styles, para, original_row) in enumerate(blocks):
            destinations[original_row] = offset
            self.doc.styles[offset:offset+len(line)] = styles
            self.doc.paragraphs[first_row+index] = para
            offset += len(line) + 1

        def map_position(position: int) -> int:
            if not first <= position <= last:
                return position
            index = bisect.bisect_right(starts, position)-1
            return destinations[index] + position-starts[index]

        self.doc.bookmarks = {name: map_position(position) for name, position in bookmarks.items()}
        self.doc.objects = [replace(item, anchor=map_position(item.anchor)) for item in objects]
        self.sync()

    async def symbol(self):
        value = await self.choose("Special character", [(v, f"{v}   {name}") for v, name in [
            ("—", "Em dash"), ("–", "En dash"), ("…", "Ellipsis"), ("©", "Copyright"), ("®", "Registered"),
            ("™", "Trademark"), ("°", "Degree"), ("±", "Plus/minus"), ("½", "One half"), ("€", "Euro"),
            ("£", "Pound"), ("\u00a0", "Nonbreaking space")]])
        if value:
            self.insert(value)

    def insert_table(self, rows):
        start, end = self.range()
        prefix = "\n" if start and self.doc.text[start-1] != "\n" else ""
        suffix = "\n" if end < len(self.doc.text) and self.doc.text[end] != "\n" else ""
        text = prefix + "\n".join("\t".join(row) for row in rows) + suffix
        self.insert(text)
        first = self.doc.row_at(start) + bool(prefix)
        for row in range(first, first+len(rows)):
            self.doc.paragraphs[row] = Paragraph(kind="table")
        self.doc.cursor = start + len(prefix)
        self.sync()

    async def table(self):
        result = await self.form("Insert table", [("Rows (1–100)", "3"), ("Columns (1–12)", "3")],
                                 "Editable tab-separated cells. Exports to real tables in DOCX and HTML.")
        if result:
            rows, columns = map(int, result[1])
            if not 1 <= rows <= 100 or not 1 <= columns <= 12:
                raise ValueError("Use 1–100 rows and 1–12 columns.")
            self.insert_table([[f"Column {c+1}" if r == 0 else "…" for c in range(columns)] for r in range(rows)])

    @staticmethod
    def csv_records(path):
        with Path(path).expanduser().open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if not reader.fieldnames or any(not name or not name.strip() for name in reader.fieldnames):
                raise ValueError("CSV requires nonempty column names in its first row.")
            if len(reader.fieldnames) != len(set(reader.fieldnames)):
                raise ValueError("CSV column names must be unique.")
            records = list(reader)
            if any(None in row or any(value is None for value in row.values()) for row in records):
                raise ValueError("CSV rows must have the same number of columns as the header.")
            if len(records) > 1000:
                raise ValueError("Import up to 1,000 CSV records at a time.")
            return reader.fieldnames, records

    async def import_csv(self):
        result = await self.form("Import CSV table", [("CSV file path", "")])
        if result:
            headers, records = self.csv_records(result[1][0])
            clean = lambda value: value.replace("\r", " ").replace("\n", " ").replace("\t", " ")
            self.insert_table([[clean(h) for h in headers]] + [[clean(row[h]) for h in headers] for row in records])

    async def table_total(self):
        row = self.doc.row_at(self.editor.buffer.cursor_position)
        if self.doc.paragraphs[row].kind != "table":
            raise ValueError("Place the cursor in a table first.")
        lines = self.doc.text.split("\n")
        first, last = row, row
        while first > 0 and self.doc.paragraphs[first-1].kind == "table":
            first -= 1
        while last+1 < len(lines) and self.doc.paragraphs[last+1].kind == "table":
            last += 1
        result = await self.form("Total table column", [("Column number (1-based)", "2")], "Nonnumeric cells, including column titles, are skipped.")
        if result:
            from decimal import Decimal, InvalidOperation
            col = int(result[1][0])-1
            if not 0 <= col < max(len(lines[r].split("\t")) for r in range(first, last+1)):
                raise ValueError("Column is outside this table.")
            values = []
            for index in range(first, last+1):
                cells = lines[index].split("\t")
                if col < len(cells):
                    try:
                        value = Decimal(cells[col].replace(",", "").strip())
                        if value.is_finite():
                            values.append(value)
                    except InvalidOperation:
                        pass
            if not values:
                raise ValueError("That column has no numeric values.")
            cells = [""] * max(2, col+1)
            cells[0], cells[col] = "Total", str(sum(values))
            pos = sum(len(line)+1 for line in lines[:last+1])-1
            self.doc.replace(pos, pos, "\n"+"\t".join(cells))
            self.doc.paragraphs[last+1] = Paragraph(kind="table")
            self.sync()

    async def note(self):
        result = await self.form("Insert endnote", [("Note text", "")])
        if result and result[1][0]:
            self.insert(f"[{len(self.doc.notes)+1}]")
            self.doc.notes.append(result[1][0])

    async def comment(self):
        result = await self.form("Document comment", [("Comment", "")])
        if result and result[1][0]:
            self.doc.checkpoint()
            self.doc.comments.append(result[1][0])

    async def show_notes(self):
        await self.info("Notes and document comments", "NOTES\n" + "\n".join(f"[{i}] {v}" for i, v in enumerate(self.doc.notes, 1))
                        + "\n\nCOMMENTS\n" + "\n".join(self.doc.comments))

    def contents(self):
        _, page_numbers = self.doc.paginate()
        entries = []
        for row, line in enumerate(self.doc.text.split("\n")):
            kind = self.doc.paragraphs[row].kind
            if kind in ("heading1", "heading2"):
                entries.append(("  " if kind == "heading2" else "") + line + "  …  " + str(page_numbers[row]))
        if not entries:
            self.notify("Apply heading styles before generating a table of contents")
            return
        self.insert("Contents\n" + "\n".join(entries) + "\n\n")
        self.notify("Inserted table of contents snapshot; regenerate after pagination changes")

    async def merge_field(self):
        result = await self.form("Insert merge field", [("CSV column name", "name")])
        if result and result[1][0].strip():
            self.insert("{{" + result[1][0].strip() + "}}")

    async def mail_merge(self):
        result = await self.form("Mail merge", [("CSV file path", "")],
                                 "Use {{column}} fields in this document. Each record opens a new unsaved document (up to 100).")
        if result:
            _, records = self.csv_records(result[1][0])
            if not records or len(records) > 100:
                raise ValueError("Mail merge needs 1–100 records.")
            docs = self.doc.merge(records)
            self.documents.extend(docs)
            self.switch(len(self.documents)-len(docs))
            self.notify(f"Merged {len(docs)} documents. F6 switches; Ctrl+S saves each result.")

    async def word_count(self):
        text = "\n".join(f"{key}: {value:,}" for key, value in self.doc.stats().items())
        start, end = self.range()
        if start != end:
            text += f"\n\nSelection: {len(self.doc.text[start:end].split())} words; {end-start} characters"
        await self.info("Document statistics", text)

    async def preview(self):
        pages, _ = self.doc.paginate()
        text = "\n\n".join(f"{'─'*20} PAGE {i} / {len(pages)} {'─'*20}\n"+page for i, page in enumerate(pages, 1))
        await self.info("Print preview • arrows scroll • Export .prn or HTML to print", text, wrap=False, width=self.doc.page.width+2)

    def true_render(self):
        self.focus_document()
        self.raster.toggle(self.app)
        if not self.raster.enabled:
            self.release_raster_layout()
        self.notify("trueRender on • Alt+M switches panes • Alt+P hides it"
                    if self.raster.enabled else "trueRender off")

    def release_raster_layout(self):
        self.raster_pages = self.raster_frame = None
        self.raster_layout_key = self.raster_scene_key = self.raster_override = None

    def switch_raster_pane(self):
        self.focus_document()
        self.raster.switch_pane(self.app)

    def raster_scene(self) -> tuple[object, Scene]:
        doc = self.canvas.preview_document()
        key = (self.doc, doc.text, doc.page, tuple(doc.paragraphs), tuple(doc.styles),
               tuple(doc.objects), tuple(doc.notes))
        if self.raster_pages is None or key != self.raster_layout_key:
            self.raster_pages = DocumentPages(doc)
            self.raster_layout_key = key
        pages = self.raster_pages
        cursor = self.editor.buffer.cursor_position
        row = pages.layout.cursor_positions[cursor][0]
        selected = self.selected_object
        if selected is not None:
            row = next((y for n, _, y, _, _ in pages.layout.bounds if n == selected), row)
        index = row//pages.capacity
        if self.raster_override:
            original, old_cursor, old_selected, requested = self.raster_override
            if (original, old_cursor, old_selected) == (self.doc, cursor, selected):
                index = requested
            else:
                self.raster_override = None
        self.raster_index = min(pages.count-1, index)
        selection = self.range() if self.editor.buffer.selection_state else None
        scene_key = (pages, self.raster_index, cursor, selected, selection)
        if self.raster_frame is None or scene_key != self.raster_scene_key:
            self.raster_frame = pages.scene(self.raster_index, cursor, selected, self.raster_select, selection)
            self.raster_scene_key = scene_key
        return (self.doc, self.raster_index), self.raster_frame

    def raster_turn(self, delta: int):
        if self.raster_pages:
            index = max(0, min(self.raster_pages.count-1, self.raster_index+delta))
            self.raster_override = (self.doc, self.editor.buffer.cursor_position, self.selected_object, index)

    def raster_select(self, position: int, item: int | None):
        if self.dialog_depth:
            return
        self.canvas.clear_pointer()
        self.canvas.scroll_y = None
        self.selected_object = item
        self.editor.buffer.exit_selection()
        self.editor.buffer.cursor_position = position
        self.focus_document()
        self.app.invalidate()

    async def spelling(self):
        from spellchecker import SpellChecker
        checker = SpellChecker()
        dictionary = self.config_dir / "dictionary.txt"
        if dictionary.exists():
            checker.word_frequency.load_words(dictionary.read_text(encoding="utf-8").splitlines())
        ignored, pos, checked = set(), 0, 0
        while True:
            match = re.search(r"\b[A-Za-z]+(?:'[A-Za-z]+)?\b", self.doc.text[pos:])
            if not match:
                break
            start, end = pos + match.start(), pos + match.end()
            word, pos = self.doc.text[start:end], end
            if word.lower() in ignored or word.lower() in checker:
                continue
            self.select_range(start, end)
            candidates = sorted(checker.candidates(word.lower()) or [], key=lambda s: -checker.word_frequency[s])[:5]
            suggestion = candidates[0] if candidates else word
            if word.istitle():
                suggestion = suggestion.title()
            result = await self.form("Check spelling", [(f"Replace “{word}” with", suggestion)],
                                     "Suggestions: " + (", ".join(candidates) or "none"), ("Replace", "Ignore", "Add", "Cancel"))
            if not result:
                self.notify("Spelling check stopped")
                return
            action, fields = result
            if action == "Replace":
                self.doc.replace(start, end, fields[0])
                pos = start + len(fields[0])
                self.sync()
                checked += 1
            else:
                ignored.add(word.lower())
                if action == "Add":
                    checker.word_frequency.add(word.lower())
                    words = set(dictionary.read_text(encoding="utf-8").splitlines()) if dictionary.exists() else set()
                    words.add(word.lower())
                    atomic_write(dictionary, ("\n".join(sorted(words))+"\n").encode("utf-8"))
        self.editor.buffer.exit_selection()
        self.notify(f"Spelling complete — {checked} corrections")

    async def thesaurus(self):
        start, end = self.range()
        selected = self.doc.text[start:end]
        result = await self.form("Offline thesaurus shortlist", [("Word", selected)],
                                 "A small built-in shortlist; no network requests. Select a word first to replace it.")
        if result:
            word = result[1][0].strip().lower()
            value = await self.choose("Synonyms for " + word, [(w, w) for w in SYNONYMS.get(word, [])], "No shortlist entry for this word." if word not in SYNONYMS else "Choose a synonym.")
            if value:
                self.select_range(start, end)
                self.insert(value)

    def record(self, action, *args):
        if self.recording and not self.replaying:
            self.recorded.append([action, *args])

    async def record_macro(self):
        if self.recording:
            self.macros[self.recording] = self.recorded
            atomic_write(self.config_dir / "macros.json", json.dumps(self.macros, ensure_ascii=False, indent=2).encode("utf-8"))
            self.notify(f"Saved macro “{self.recording}” ({len(self.recorded)} actions)")
            self.recording = None
            return
        result = await self.form("Record macro", [("Name", "")],
                                 "Records text edits, character toggles and paragraph formatting. Choose this command again to stop.")
        if result and result[1][0].strip():
            self.recording, self.recorded = result[1][0].strip(), []
            self.notify(f"Recording macro “{self.recording}”")

    async def play_macro(self):
        if self.recording:
            raise ValueError("Stop recording before playing a macro.")
        name = await self.choose("Play macro", [(k, k) for k in self.macros])
        if not name:
            return
        original = self.doc.state(), self.doc.cursor
        original_typing = self.typing
        self.replaying = True
        try:
            for action in self.macros[name]:
                key, *args = action
                if key == "edit":
                    start, end, value, style = args
                    base = self.doc.cursor
                    attributes = TextStyle(**style)
                    attributes.validate()
                    self.doc.replace(base+start, base+end, value, attributes, record=False)
                elif key == "style":
                    attribute, value, *bounds = args
                    if attribute not in ("bold", "italic", "underline", "strike") or type(value) is not bool:
                        raise ValueError("Invalid macro style.")
                    self.typing = replace(self.typing, **{attribute: value})
                    if bounds:
                        start, end = (self.doc.cursor + offset for offset in bounds)
                        if not 0 <= start <= end <= len(self.doc.text):
                            raise ValueError("Macro text selection is outside the document.")
                        self.doc.format_text(start, end, record=False, **{attribute: value})
                elif key == "paragraph":
                    changes, *bounds = args
                    start, end = (self.doc.cursor + offset for offset in bounds) if bounds else (self.doc.cursor, self.doc.cursor)
                    if not 0 <= start <= end <= len(self.doc.text):
                        raise ValueError("Macro paragraph selection is outside the document.")
                    self.doc.format_paragraph(start, end, record=False, **changes)
                elif key == "move":
                    delta, = args
                    if type(delta) is not int or not 0 <= self.doc.cursor+delta <= len(self.doc.text):
                        raise ValueError("Macro cursor movement is outside the document.")
                    self.doc.cursor += delta
                else:
                    raise ValueError("Unsupported macro action: " + str(key))
            self.sync()
            self.doc.checkpoint(original)
            self.notify(f"Played macro “{name}” — Ctrl+Z undoes the entire macro")
        except Exception:
            self.doc._restore(original)
            self.sync()
            self.typing = original_typing
            raise
        finally:
            self.replaying = False

    def run(self):
        def ready():
            self.app.create_background_task(self.autosave_loop())
            count = len(list(self.recovery_dir.glob("*.twp")))
            if count:
                self.notify(f"{count} recovery snapshot(s) available — File > Recover autosave")
        self.app.run(pre_run=ready)
