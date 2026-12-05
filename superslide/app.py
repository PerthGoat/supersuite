"""SuperSlide's deck editor and presentation view."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import date
from pathlib import Path
from re import Match

from prompt_toolkit import Application
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.input import Input
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import (
    ConditionalContainer, Dimension, FloatContainer, HSplit, VSplit, Window,
)
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.processors import TabsProcessor
from prompt_toolkit.lexers import DynamicLexer, SimpleLexer
from prompt_toolkit.output import Output
from prompt_toolkit.selection import SelectionState
from prompt_toolkit.styles import Style
from prompt_toolkit.widgets import TextArea

from suite_files import RecoveryStore
from superwrite.model import TextStyle
from terminal_ui import (SPECIAL_CHARACTERS, TEXT_CASES, SuiteDialogs, SuiteLayout, action_text, check_spelling,
                         clip_cells, create_terminal_output, literal_pattern, refresh_terminal_background, search_form)
from true_render import InlineRender, Scene, open_view

from .deck import IMAGE_WIDTH, Deck, DeckState, Slide, deck_bytes, demo_deck, emphasis, export_deck, load_deck, save_deck
from .presentation import Presentation, SlideImage


THEME = Style.from_dict({
    "workspace": "bg:#141827 #e2e6f5",
    "brand": "bg:#211c39 #ddccff bold",
    "toolbar": "bg:#262b40 #dfe4fc",
    "sidebar": "bg:#1d2235 #d6ddef",
    "section": "#adb9df bold",
    "slide-selected": "bg:#d2c4ff #201834 bold",
    "card": "bg:#242c43 #e5eaff",
    "title-input": "#f1ecff",
    "field-focused": "#a9eadb bold",
    "field-label": "#bcc5e6",
    "rule": "#596687",
    "status": "bg:#1d2235 #cbd4ed",
    "changed": "#a9eadb bold",
    "stage-bar": "bg:#211c39 #ddccff",
    "stage-title": "#ddccff bold",
    "stage-bullet": "#a9eadb bold",
    "dim": "#a9b4d3",
    "scrollbar.background": "bg:#252c43",
    "scrollbar.button": "bg:#65739b",
    "selected-text": "bg:#565179 #ffffff",
    "dialog": "bg:#2c3550 #e5eaff",
    "dialog frame.label": "#ddccff bold",
    "dialog.body": "bg:#2c3550 #e5eaff",
    "dialog text-area": "bg:#1d2235 #e5eaff",
    "button": "bg:#434e71 #e5eaff",
    "button.focused": "bg:#d2c4ff #201834 bold",
})

Action = Callable[[], None]


class SuperSlide:
    def __init__(self, slides: list[Slide] | None = None, path: Path | None = None,
                 *, config_dir: Path | None = None, input: Input | None = None, output: Output | None = None):
        self.decks = [Deck(list(slides) if slides else [Slide()], path)]
        self.active = 0
        self.recovery = RecoveryStore(config_dir or Path.home() / ".superslide", ".sslide")
        self.search = ("", False, False)
        self.presenting = False
        self.busy = False
        self.syncing = False
        self.message = ""

        self.title = TextArea(multiline=False, focus_on_click=True, style="class:card class:title-input",
                              lexer=DynamicLexer(lambda: SimpleLexer(emphasis(self.slides[self.index].title_style))))
        self.body = TextArea(scrollbar=True, focus_on_click=True, style="class:card",
                             lexer=DynamicLexer(lambda: SimpleLexer(emphasis(self.slides[self.index].body_style))),
                             input_processors=[TabsProcessor(tabstop=4, char1=" ", char2=" ")])
        self.presentation = Presentation()
        self.raster = InlineRender(self.raster_scene, navigate=lambda delta: self.select_slide(self.index+delta))
        self.raster_key = None
        self.raster_frame: Scene | None = None
        self.preview = Window(self.presentation, height=Dimension(min=1),
                              get_vertical_scroll=lambda window: self.presentation.top)
        for field in (self.title, self.body):
            field.buffer.on_text_changed += self.update_slide
        self.load_fields()

        editor = ConditionalContainer(self.editor(), filter=Condition(lambda: not self.presenting))
        stage = ConditionalContainer(self.stage(), filter=Condition(lambda: self.presenting))
        self.root = FloatContainer(HSplit([editor, stage], style="class:workspace"), floats=[])
        self.app: Application[None] = Application(
            layout=SuiteLayout(self.root, focused_element=self.title), key_bindings=self.bindings(),
            full_screen=True, mouse_support=True, style=THEME, input=input,
            output=output if output is not None else create_terminal_output(),
            after_render=refresh_terminal_background,
        )
        self.dialogs = SuiteDialogs(self.app, self.root)

    @property
    def deck(self) -> Deck:
        return self.decks[self.active]

    @property
    def slides(self) -> list[Slide]:
        return self.deck.slides

    @property
    def index(self) -> int:
        return self.deck.index

    @index.setter
    def index(self, index: int):
        self.deck.index = index

    @property
    def path(self) -> Path | None:
        return self.deck.path

    @property
    def dirty(self) -> bool:
        return self.deck.dirty

    def editor(self):
        def label(name: str, field: TextArea) -> StyleAndTextTuples:
            color = "class:field-focused" if self.app.layout.has_focus(field) else "class:field-label"
            return [(color, name)]

        card = HSplit([
            Window(height=1),
            Window(FormattedTextControl(lambda: label("Title", self.title)), height=1),
            self.title,
            Window(char="─", height=1, style="class:rule"),
            Window(FormattedTextControl(lambda: label("Body", self.body)), height=1),
            self.body,
            ConditionalContainer(
                Window(SlideImage(lambda: self.slides[self.index].picture),
                       height=Dimension(min=2, preferred=9, max=9)),
                filter=Condition(lambda: bool(self.slides[self.index].image)),
            ),
            Window(height=1),
        ])
        outline = HSplit([
            Window(FormattedTextControl("\n  Slides"), height=3, style="class:section"),
            Window(FormattedTextControl(self.slide_rows), wrap_lines=False),
            Window(FormattedTextControl(self.slide_actions), height=3),
        ], width=25, style="class:sidebar")
        workspace = HSplit([
            Window(height=1),
            Window(FormattedTextControl(lambda: f"Slide {self.index+1} of {len(self.slides)}"),
                   height=1, style="class:section"),
            Window(height=1),
            VSplit([Window(width=2), card, Window(width=2)], style="class:card"),
            Window(height=1),
        ])
        return HSplit([
            Window(FormattedTextControl(self.header), height=1, style="class:brand"),
            Window(FormattedTextControl(self.toolbar), height=1, style="class:toolbar"),
            self.raster.attach(VSplit([outline, Window(width=3), workspace, Window(width=3)]),
                               lambda: self.app.output.get_size().columns, breakpoint=104),
            Window(FormattedTextControl(self.footer), height=1, style="class:status"),
        ])

    def stage(self):
        screen = HSplit([Window(height=2), self.preview, Window(height=2)])
        return HSplit([
            Window(FormattedTextControl("  SuperSlide  /  Presentation"), height=1, style="class:brand"),
            Window(height=2),
            VSplit([Window(width=3), VSplit([Window(width=3), screen, Window(width=3)],
                                           width=Dimension(max=94, preferred=94), style="class:card"),
                    Window(width=3), Window(width=Dimension(weight=1))]),
            Window(height=2),
            Window(FormattedTextControl(self.stage_controls), height=1, style="class:stage-bar"),
        ])

    def header(self) -> StyleAndTextTuples:
        title = self.path.name if self.path else "Untitled deck"
        fragments: StyleAndTextTuples = [("", f"  SuperSlide   /   {clip_cells(title, 45)}")]
        if self.dirty:
            fragments.append(("class:changed", "   • Unsaved"))
        if len(self.decks) > 1:
            fragments.extend(action_text(f"   Deck {self.active+1}/{len(self.decks)}", lambda: self.start(self.pick_deck)))
        return fragments

    def toolbar(self) -> StyleAndTextTuples:
        return (action_text("  Commands F10 ", lambda: self.start(self.commands))
                + action_text(" New deck F2 ", lambda: self.start(self.new_deck))
                + action_text(" Open Ctrl+O ", lambda: self.start(self.open_deck))
                + action_text(" Save Ctrl+S ", lambda: self.start(self.save))
                + action_text(" Present  F5 ", self.present)
                + action_text(" trueRender Alt+P ", self.true_render))

    def slide_rows(self) -> StyleAndTextTuples:
        fragments: StyleAndTextTuples = []
        for index, slide in enumerate(self.slides):
            active = index == self.index
            if active:
                fragments.append(("[SetCursorPosition]", ""))
            marker = ">" if active else " "
            title = clip_cells(" ".join(slide.title.split()) or "Untitled slide", 17)
            fragments.extend(action_text(f" {marker} {index+1:02d}  {title:<17}",
                                         lambda i=index: self.select_slide(i),
                                         "class:slide-selected" if active else ""))
            fragments.append(("", "\n"))
        return fragments[:-1]

    def slide_actions(self) -> StyleAndTextTuples:
        return (
            action_text("  + Add   Ctrl+N", self.add_slide)
            + [("", "\n")]
            + action_text("  Duplicate F6", lambda: self.add_slide(duplicate=True))
            + action_text("  Del F7", lambda: self.start(self.delete_slide))
            + [("", "\n")]
            + action_text("  Move ↑", lambda: self.move_slide(-1))
            + action_text("  ↓", lambda: self.move_slide(1))
        )

    def footer(self) -> str:
        if self.message:
            return "  " + self.message
        return "  Tab Title/Body   Ctrl+↑/↓ Select slide   Ctrl+Q Quit"

    def stage_controls(self) -> StyleAndTextTuples:
        return (action_text("  ← Previous  ", lambda: self.select_slide(self.index-1),
                            "class:dim" if self.index == 0 else "")
                + [("", f"   Slide {self.index+1} / {len(self.slides)}   ")]
                + action_text("  Next →  ", lambda: self.select_slide(self.index+1),
                              "class:dim" if self.index+1 == len(self.slides) else "")
                + [("class:dim", "   ↑/↓ Scroll   ")]
                + action_text("   Esc Back to editor", self.stop_presenting)
                + action_text("   trueRender", self.true_render))

    def update_slide(self, buffer):
        if self.syncing:
            return
        title = self.title.text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
        body = self.body.text.replace("\r\n", "\n").replace("\r", "\n")
        slide = self.slides[self.index]
        updated = replace(slide, title=title, body=body)
        if updated != slide:
            is_title = buffer is self.title.buffer
            position = buffer.cursor_position
            self.checkpoint((is_title, position))
            self.slides[self.index] = updated
        clean = title if buffer is self.title.buffer else body
        if buffer.text != clean:
            self.syncing = True
            try:
                buffer.set_document(Document(clean, min(buffer.cursor_position, len(clean))))
            finally:
                self.syncing = False
        self.message = ""

    def state(self, caret: tuple[bool, int] | None = None) -> DeckState:
        if caret is None:
            is_title = self.app.layout.has_focus(self.title)
            caret = is_title, (self.title if is_title else self.body).buffer.cursor_position
        return self.slides.copy(), self.index, *caret

    def checkpoint(self, caret: tuple[bool, int] | None = None):
        self.deck.undo.append(self.state(caret))
        if len(self.deck.undo) > 300:
            del self.deck.undo[0]
        self.deck.redo.clear()

    def history(self, redo: bool):
        source, dest = (self.deck.redo, self.deck.undo) if redo else (self.deck.undo, self.deck.redo)
        if not source:
            return
        dest.append(self.state())
        self.deck.slides, self.index, is_title, cursor = source.pop()
        self.load_fields()
        self.raster_select(is_title, cursor)
        self.message = "Redid deck edit" if redo else "Undid deck edit"

    def load_fields(self):
        slide = self.slides[self.index]
        self.syncing = True
        try:
            self.title.buffer.reset(Document(slide.title, len(slide.title)))
            self.body.buffer.reset(Document(slide.body, 0))
        finally:
            self.syncing = False

    def select_slide(self, index: int):
        if not self.busy:
            self.show_slide(index)

    def show_slide(self, index: int):
        if 0 <= index < len(self.slides) and index != self.index:
            self.index = index
            self.message = ""
            if self.presenting:
                self.presentation.show(self.slides[index])
            else:
                self.load_fields()
            self.app.invalidate()

    def add_slide(self, duplicate: bool = False):
        if self.busy:
            return
        self.checkpoint()
        slide = self.slides[self.index] if duplicate else Slide()
        self.slides.insert(self.index+1, slide)
        self.select_slide(self.index+1)
        self.app.layout.focus(self.title)

    def move_slide(self, delta: int):
        if self.busy:
            return
        destination = self.index + delta
        if 0 <= destination < len(self.slides):
            self.checkpoint()
            self.slides.insert(destination, self.slides.pop(self.index))
            self.index = destination
            self.message = f"Moved to slide {destination+1}"
            self.app.invalidate()

    async def delete_slide(self):
        if len(self.slides) == 1:
            self.message = "A deck needs at least one slide."
            return
        if await self.ask("Delete slide", f"Remove slide {self.index+1} from this deck?", ("Delete", "Cancel")) == "Delete":
            self.checkpoint()
            self.slides.pop(self.index)
            self.index = min(self.index, len(self.slides)-1)
            self.load_fields()
            self.message = "Slide deleted"

    def present(self):
        if self.busy:
            return
        self.presenting = True
        self.presentation.show(self.slides[self.index])
        self.app.layout.focus(self.preview)

    def stop_presenting(self):
        self.presenting = False
        self.presentation.show(Slide())
        self.load_fields()
        self.app.layout.focus(self.title)

    def true_render(self):
        if self.presenting:
            self.preview_deck()
        elif not self.busy:
            self.raster.toggle(self.app)
            if not self.raster.enabled:
                self.raster_frame = self.raster_key = None

    def preview_deck(self):
        from .raster_preview import slide_scene

        open_view(self.app, self.root.floats, lambda i: slide_scene(self.slides[i]), "SuperSlide preview",
                  count=len(self.slides), index=self.index)

    def raster_scene(self) -> tuple[object, Scene]:
        from .raster_preview import slide_scene

        is_title = not self.app.layout.has_focus(self.body)
        cursor = (self.title if is_title else self.body).buffer.cursor_position
        slide = self.slides[self.index]
        key = (slide, is_title, cursor)
        if self.raster_frame is None or key != self.raster_key:
            self.raster_frame = slide_scene(slide, (is_title, cursor), self.raster_select)
            self.raster_key = key
        return self.index, self.raster_frame

    def raster_select(self, is_title: bool, cursor: int):
        if self.busy:
            return
        field = self.title if is_title else self.body
        field.buffer.exit_selection()
        field.buffer.cursor_position = cursor
        self.app.layout.focus(field)

    def change_slide(self, **changes):
        slide = replace(self.slides[self.index], **changes)
        if slide != self.slides[self.index]:
            self.checkpoint()
            self.slides[self.index] = slide
            self.app.invalidate()

    def text_style(self) -> tuple[str, TextStyle]:
        slide = self.slides[self.index]
        if self.app.layout.has_focus(self.title):
            return "title_style", slide.title_style
        return "body_style", slide.body_style

    def toggle_style(self, attribute: str):
        name, style = self.text_style()
        self.change_slide(**{name: replace(style, **{attribute: not getattr(style, attribute)})})

    async def font(self):
        name, style = self.text_style()
        form = await self.dialogs.form("Slide font", "Applies to the active title or body field.", ("Apply", "Cancel"),
                                       (("Font family (blank uses default)", style.font),
                                        ("Size (6–72)", str(style.size))))
        if form:
            family, size = form[1]
            updated = replace(style, font=family.strip(), size=int(size))
            updated.validate()
            self.change_slide(**{name: updated})
            self.message = "Slide font updated"

    async def speaker_notes(self):
        form = await self.dialogs.form("Speaker notes", "Notes are saved in the deck. Tab moves to Save.",
                                       ("Save", "Cancel"), (("", self.slides[self.index].notes),), multiline=True)
        if form:
            self.change_slide(notes=form[1][0])
            self.message = "Speaker notes updated"

    async def add_image(self):
        image = await self.dialogs.image(self.slides[self.index].picture, IMAGE_WIDTH)
        if image is not None:
            self.change_slide(image=image.data, image_alt=image.alt, image_size=(image.width, image.height))
            self.message = "Image embedded as color ASCII"

    async def remove_image(self):
        if not self.slides[self.index].image:
            self.message = "This slide has no image"
            return
        self.change_slide(image="", image_alt="", image_size=None)
        self.message = "Image removed"

    def active_buffer(self):
        return (self.title if self.app.layout.has_focus(self.title) else self.body).buffer

    def insert_text(self, value: str):
        buffer = self.active_buffer()
        start, end = buffer.document.selection_range()
        buffer.set_document(Document(buffer.text[:start] + value + buffer.text[end:], start + len(value)))

    async def insert_date(self):
        self.insert_text(date.today().isoformat())

    async def symbol(self):
        char = await self.dialogs.choose("Insert special character", SPECIAL_CHARACTERS)
        if char is not None:
            self.insert_text(char)

    async def change_case(self):
        buffer = self.active_buffer()
        start, end = buffer.document.selection_range() if buffer.selection_state else (0, len(buffer.text))
        choice = await self.dialogs.choose("Change case of selected text or active field", TEXT_CASES)
        if choice is not None:
            value = getattr(buffer.text[start:end], choice)()
            buffer.set_document(Document(buffer.text[:start] + value + buffer.text[end:], start + len(value)))

    async def strikeout(self):
        self.toggle_style("strike")

    async def spelling(self):
        fields = [((index, name), f"Slide {index+1} · {name.title()}", text)
                  for index, slide in enumerate(self.slides) for name, text in (("title", slide.title), ("body", slide.body))]

        def correct(key: tuple[int, str], text: str):
            index, field = key
            self.show_slide(index)
            if field == "title":
                text = " ".join(text.splitlines()) if "\n" in text or "\r" in text else text
            self.change_slide(**{field: text})
            self.load_fields()

        count = await check_spelling(self.dialogs, self.recovery.directory.parent / "dictionary.txt", fields, correct)
        self.message = f"Spelling complete • {count} corrections" if count is not None else "Spelling check stopped"

    def start(self, operation: Callable[[], Awaitable[object]]):
        if self.busy:
            return
        self.busy = True

        async def run():
            try:
                await operation()
            except (OSError, ValueError, RecursionError) as exc:
                self.message = str(exc)
            finally:
                self.busy = False
                self.app.invalidate()

        self.app.create_background_task(run())

    async def ask(self, title: str, prompt: str, options: tuple[str, ...], *, path: str | None = None) -> str | None:
        result = await self.dialogs.form(title, prompt, options, (("", path),) if path is not None else (),
                                         paths=path is not None)
        return (result[1][0] if path is not None else result[0]) if result else None

    def set_deck(self, slides: list[Slide], path: Path | None):
        self.decks[self.active] = Deck(slides, path)
        self.switch_deck(self.active)

    def switch_deck(self, index: int):
        self.active = index
        self.load_fields()
        self.raster.viewport.clear()
        self.raster_frame = self.raster_key = None
        self.app.layout.focus(self.title)
        self.app.invalidate()

    def add_deck(self, deck: Deck):
        self.decks.append(deck)
        self.switch_deck(len(self.decks)-1)

    async def save(self, save_as: bool = False) -> bool:
        path = self.path
        if path is None or save_as or path.suffix.lower() != ".sslide":
            suggested = path.with_suffix(".sslide") if path else Path("Untitled.sslide")
            if path is not None and path.suffix.lower() == ".bak":
                suggested = path.with_suffix("")
            value = await self.ask("Save deck", "File path (.sslide)", ("Save", "Cancel"), path=str(suggested))
            if value is None:
                return False
            if not value.strip():
                raise ValueError("Enter a file path to save the deck.")
            path = Path(value).expanduser()
            if not path.suffix:
                path = path.with_suffix(".sslide")
            if path.suffix.lower() != ".sslide":
                raise ValueError("Save the deck with a .sslide extension.")
            path = path.resolve()
            if any(deck is not self.deck and deck.path == path for deck in self.decks):
                raise ValueError("That path is open in another deck.")
            if path.exists() and path != self.path:
                if await self.ask("Replace file", f"Replace {path.name}?", ("Replace", "Cancel")) != "Replace":
                    return False
        self.deck.path = save_deck(path, self.slides)
        self.deck.saved = self.slides.copy()
        self.recovery.clear(self.deck.recovery, keep=self.path)
        self.message = f"Saved {path.name}"
        return True

    async def confirm_changes(self) -> bool:
        if not self.dirty:
            return True
        name = self.path.name if self.path else f"Untitled deck {self.active+1}"
        decision = await self.ask("Unsaved changes", f"Save changes to {name}?", ("Save", "Discard", "Cancel"))
        return decision == "Discard" or (decision == "Save" and await self.save())

    async def new_deck(self):
        if await self.confirm_changes():
            self.recovery.clear(self.deck.recovery)
            self.set_deck([Slide()], None)
            self.message = "New deck"

    async def open_deck(self, new_tab: bool = False):
        value = await self.ask("Open deck", "File path (.sslide, .txt or .md)", ("Open", "Cancel"), path="")
        if value:
            path = Path(value).expanduser().resolve()
            for index, deck in enumerate(self.decks):
                if deck.path == path and (new_tab or index != self.active):
                    self.switch_deck(index)
                    return
            slides = load_deck(path)
            saved = self.deck.saved
            if new_tab:
                self.add_deck(Deck(slides, path))
                self.message = f"Opened {path.name}"
            elif await self.confirm_changes():
                current = self.deck.saved
                if current is not None and current is not saved and self.path == path:
                    slides = current.copy()
                self.recovery.clear(self.deck.recovery)
                self.set_deck(slides, path)
                self.message = f"Opened {path.name}"

    async def close_deck(self):
        if await self.confirm_changes():
            self.recovery.clear(self.deck.recovery)
            self.decks.pop(self.active)
            if not self.decks:
                self.decks.append(Deck([Slide()]))
            self.switch_deck(min(self.active, len(self.decks)-1))
            self.message = "Deck closed"

    async def quit(self):
        original = self.active
        for index, deck in enumerate(self.decks):
            if deck.dirty:
                self.switch_deck(index)
                if not await self.confirm_changes():
                    self.switch_deck(original)
                    return
        for deck in self.decks:
            self.recovery.clear(deck.recovery)
        self.app.exit()

    async def pick_deck(self):
        index = await self.dialogs.choose("Switch deck", [
            (i, f"{i+1}. {d.path.name if d.path else 'Untitled'}{' • Unsaved' if d.dirty else ''}")
            for i, d in enumerate(self.decks)
        ])
        if index is not None:
            self.switch_deck(index)

    async def template(self):
        name = await self.dialogs.choose("New from template", [("blank", "Blank deck"), ("agenda", "Meeting agenda"),
                                                                ("demo", "Sample presentation")])
        if name is not None:
            slides = {"blank": [Slide()], "agenda": [Slide("Meeting agenda", "- Updates\n- Discussion\n- Decisions"),
                                                       Slide("Action items", "- Owner and due date")], "demo": demo_deck()}[name]
            deck = Deck(slides)
            if name != "blank":
                deck.saved = None
            self.add_deck(deck)

    async def export(self):
        default = str(self.path.with_suffix(".html")) if self.path else "Untitled.html"
        value = await self.ask("Export a copy", "File path (.html for printing or .txt)", ("Export", "Cancel"), path=default)
        if value:
            path = Path(value).expanduser().resolve()
            if any(deck.path == path for deck in self.decks):
                raise ValueError("Choose a different path from the open deck.")
            if not path.exists() or await self.ask("Replace file", f"Replace {path.name}?", ("Replace", "Cancel")) == "Replace":
                export_deck(path, self.slides)
                self.message = f"Exported {path.name}"

    def autosave_once(self):
        for deck in self.decks:
            if deck.dirty:
                self.recovery.write(deck.recovery, deck_bytes(deck.slides, str(deck.path or "Untitled deck")))
            else:
                self.recovery.clear(deck.recovery, include_original=False)

    async def recover(self):
        exclude = {self.recovery.path(deck.recovery) for deck in self.decks}
        exclude.update(deck.recovery.original for deck in self.decks if deck.recovery.original is not None)
        path = await self.dialogs.choose("Recover autosave", self.recovery.entries(exclude))
        if path is not None:
            deck = Deck(load_deck(path))
            deck.saved = None
            deck.recovery.original = path
            self.add_deck(deck)
            self.message = "Recovered deck. Save it to keep your changes."

    def run(self, present: bool = False):
        def ready():
            self.app.create_background_task(self.recovery.run(self.autosave_once, self.report))
            if self.recovery.entries(set()):
                self.report("Recovery snapshots available in Commands (F10).")
            if present:
                self.present()

        self.app.run(pre_run=ready)

    def report(self, message: str):
        self.message = message
        self.app.invalidate()

    def match(self) -> tuple[int, bool, Match[str]] | None:
        pattern = literal_pattern(*self.search)
        fields = [(index, is_title, slide.title if is_title else slide.body)
                  for index, slide in enumerate(self.slides) for is_title in (True, False)]
        is_title = self.app.layout.has_focus(self.title)
        start = self.index*2 + (0 if is_title else 1)
        cursor = (self.title if is_title else self.body).buffer.cursor_position
        order = fields[start:] + fields[:start+1]
        for n, (index, is_title, text) in enumerate(order):
            match = pattern.search(text, cursor if n == 0 else 0)
            if match:
                return index, is_title, match
        return None

    def highlight(self, index: int, is_title: bool, match: Match[str]):
        self.show_slide(index)
        field = self.title if is_title else self.body
        self.app.layout.focus(field)
        field.buffer.cursor_position = match.end()
        selection = SelectionState(original_cursor_position=match.start())
        selection.enter_shift_mode()
        field.buffer.selection_state = selection

    def find_next(self):
        if not self.search[0]:
            self.start(self.find)
            return
        result = self.match()
        if result:
            self.highlight(*result)
            self.message = f"Found on slide {self.index+1} • F3 for next"
        else:
            self.message = "No matches in this deck"

    async def find(self):
        form = await search_form(self.dialogs, self.search)
        if form:
            self.search = form[1]
            self.find_next()

    async def replace_text(self):
        form = await search_form(self.dialogs, self.search, replace=True)
        if not form:
            return
        action, self.search, value = form
        value = value.replace("\r\n", "\n").replace("\r", "\n")
        if action == "Replace all":
            pattern = literal_pattern(*self.search)
            slides = []
            count = 0
            for slide in self.slides:
                title, titles = pattern.subn(lambda _: value.replace("\n", " "), slide.title)
                body, bodies = pattern.subn(lambda _: value, slide.body)
                slides.append(replace(slide, title=title, body=body))
                count += titles + bodies
            if slides != self.slides:
                self.checkpoint()
                self.deck.slides = slides
                self.load_fields()
            self.message = f"Replaced {count} occurrences"
            return
        result = self.match()
        if not result:
            self.message = "No matches in this deck"
            return
        self.highlight(*result)
        index, is_title, match = result
        if await self.ask("Replace this occurrence?", f"Replace the match on slide {index+1}?",
                          ("Replace", "Cancel")) == "Replace":
            buffer = (self.title if is_title else self.body).buffer
            start, end = match.span()
            buffer.set_document(Document(buffer.text[:start] + value + buffer.text[end:], start + len(value)))

    async def go_to(self):
        form = await self.dialogs.form("Go to slide", "", ("Go", "Cancel"),
                                       ((f"Slide number (1–{len(self.slides)})", str(self.index+1)),))
        if form:
            value = form[1][0].strip()
            if not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= len(self.slides):
                raise ValueError("Enter a slide number within this deck.")
            self.show_slide(int(value)-1)

    async def new_tab(self):
        self.add_deck(Deck([Slide()]))
        self.message = "New deck"

    async def commands(self):
        commands = [
            (self.new_tab, "New deck in a tab"), (self.template, "New from template"),
            (lambda: self.open_deck(new_tab=True), "Open deck in a tab"), (self.pick_deck, "Switch deck"),
            (self.close_deck, "Close deck"), (lambda: self.save(save_as=True), "Save as   F4"),
            (self.export, "Export a copy / print"), (self.recover, "Recover autosave"),
            (self.find, "Find   Ctrl+F"), (self.replace_text, "Replace   F8"), (self.go_to, "Go to slide   Ctrl+G"),
            (self.font, "Font for active title or body"), (self.speaker_notes, "Speaker notes"),
            (self.add_image, "Embed or edit image as color ASCII"), (self.remove_image, "Remove slide image"),
            (self.change_case, "Change case"), (self.strikeout, "Toggle strikethrough"),
            (self.symbol, "Insert special character"), (self.spelling, "Check spelling"),
            (self.insert_date, "Insert today's date"),
            (self.help, "Help   F1"),
        ]
        command = await self.dialogs.choose("SuperSlide commands", commands)
        if command:
            await command()

    async def help(self):
        await self.ask("SuperSlide shortcuts",
                       "Tab / Shift+Tab   Move between title and body\n"
                       "Ctrl+↑/↓          Select a slide\n"
                       "Ctrl+N / F6 / F7   Add / duplicate / delete slide\n"
                       "Alt+↑/↓           Move slide earlier / later\n"
                       "F2 / Ctrl+O       New deck / open deck\n"
                       "Ctrl+S / F4       Save / save as\n"
                       "Ctrl+Z / Ctrl+Y   Undo / redo deck edits\n"
                       "Ctrl+C/X/V        Copy / cut / paste text\n"
                       "Ctrl+B/U, Alt+I   Bold, underline, italic for active field\n"
                       "Ctrl+F / F3 / F8  Find / next / replace\n"
                       "Ctrl+G            Go to slide\n"
                       "F10               Commands including images, export and recovery\n"
                       "F5                Present from selected slide\n"
                       "Alt+P             Toggle live trueRender\n"
                       "Alt+M             Switch trueRender between split and full pane\n"
                       "Ctrl+P            Open read-only preview\n"
                       "Ctrl+Q            Quit SuperSlide\n\n"
                       "In presentation, ←/→ or PgUp/PgDn change slides.\n"
                       "Up/Down scroll long slides. Esc returns to editing.\n\n"
                       "Embedded images appear as color ASCII below the slide text.",
                       ("Close",))

    def bindings(self) -> KeyBindings:
        keys = KeyBindings()
        editing = Condition(lambda: not self.busy and not self.presenting
                            and (self.app.layout.has_focus(self.title) or self.app.layout.has_focus(self.body)))
        presenting = Condition(lambda: self.presenting and self.app.layout.has_focus(self.preview))
        modal = Condition(lambda: self.dialogs.cancel is not None)
        title_focused = Condition(lambda: self.app.layout.has_focus(self.title))
        keys.add("escape", "p", filter=editing | presenting)(lambda event: self.true_render())
        self.raster.add_bindings(keys, editing)

        def bind(key: str, action: Action):
            @keys.add(key, filter=editing)
            def invoke(event):
                action()

        for key, operation in (("f1", self.help), ("f2", self.new_deck), ("c-o", self.open_deck),
                               ("c-s", self.save), ("f4", lambda: self.save(save_as=True)),
                               ("f7", self.delete_slide), ("c-q", self.quit), ("c-f", self.find),
                               ("f8", self.replace_text), ("c-g", self.go_to), ("f10", self.commands)):
            bind(key, lambda fn=operation: self.start(fn))
        for key, action in (("c-n", self.add_slide), ("f6", lambda: self.add_slide(duplicate=True)),
                            ("f5", self.present), ("c-p", self.preview_deck), ("c-up", lambda: self.select_slide(self.index-1)),
                            ("c-down", lambda: self.select_slide(self.index+1)), ("f3", self.find_next),
                            ("c-b", lambda: self.toggle_style("bold")), ("c-u", lambda: self.toggle_style("underline")),
                            ("c-z", lambda: self.history(False)), ("c-y", lambda: self.history(True))):
            bind(key, action)

        @keys.add("escape", "i", filter=editing)
        def italic(event):
            self.toggle_style("italic")

        @keys.add("escape", "up", filter=editing)
        def move_up(event):
            self.move_slide(-1)

        @keys.add("escape", "down", filter=editing)
        def move_down(event):
            self.move_slide(1)

        @keys.add("tab", filter=editing)
        @keys.add("s-tab", filter=editing)
        @keys.add("enter", filter=editing & title_focused)
        def switch_field(event):
            self.app.layout.focus(self.body if self.app.layout.has_focus(self.title) else self.title)

        @keys.add("escape", filter=modal, eager=True)
        def cancel(event):
            if self.dialogs.cancel:
                self.dialogs.cancel()

        @keys.add("c-a", filter=editing | modal)
        def select_all(event):
            buffer = event.current_buffer
            if buffer.text:
                buffer.cursor_position = len(buffer.text)
                selection = SelectionState(original_cursor_position=0)
                selection.enter_shift_mode()
                buffer.selection_state = selection

        @keys.add("c-c", filter=editing)
        def copy(event):
            if event.current_buffer.selection_state:
                event.app.clipboard.set_data(event.current_buffer.copy_selection())

        @keys.add("c-x", filter=editing)
        def cut(event):
            if event.current_buffer.selection_state:
                event.app.clipboard.set_data(event.current_buffer.cut_selection())

        @keys.add("c-v", filter=editing)
        def paste(event):
            buffer = event.current_buffer
            start, end = buffer.document.selection_range()
            value = event.app.clipboard.get_data().text
            if value:
                buffer.set_document(Document(buffer.text[:start] + value + buffer.text[end:], start + len(value)))

        @keys.add("escape", filter=presenting)
        @keys.add("f5", filter=presenting)
        def edit(event):
            self.stop_presenting()

        @keys.add("left", filter=presenting)
        @keys.add("pageup", filter=presenting)
        def previous(event):
            self.select_slide(self.index-1)

        @keys.add("right", filter=presenting)
        @keys.add("pagedown", filter=presenting)
        @keys.add(" ", filter=presenting)
        def next_slide(event):
            self.select_slide(self.index+1)

        @keys.add("home", filter=presenting)
        def first(event):
            self.select_slide(0)

        @keys.add("end", filter=presenting)
        def last(event):
            self.select_slide(len(self.slides)-1)

        @keys.add("up", filter=presenting)
        def scroll_up(event):
            self.presentation.top -= 1

        @keys.add("down", filter=presenting)
        def scroll_down(event):
            self.presentation.top += 1

        return keys
