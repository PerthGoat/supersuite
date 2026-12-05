"""Wrap a slide once per terminal width and paint only the visible rows."""
from collections.abc import Callable, Iterator

from prompt_toolkit.data_structures import Point
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.layout.controls import UIContent, UIControl
from prompt_toolkit.mouse_events import MouseEvent, MouseEventType
from prompt_toolkit.utils import get_cwidth

from superwrite.objects import EmbeddedImage
from terminal_ui import clip_cells

from .deck import Slide, emphasis


def wrap_cells(text: str, width: int) -> Iterator[str]:
    if not text:
        yield ""
        return
    if text.isascii() and text.isprintable():
        for start in range(0, len(text), width):
            yield text[start:start+width]
        return
    start, cells = 0, 0
    for index, char in enumerate(text):
        size = get_cwidth(char)
        if cells and cells + size > width:
            yield text[start:index]
            start, cells = index, 0
        cells += size
    yield text[start:]


def image_rows(image: EmbeddedImage, width: int, height: int) -> Iterator[StyleAndTextTuples]:
    alt = "".join(char if char.isprintable() else " " for char in image.alt).strip()
    yield [("class:dim", clip_cells(alt or "Embedded image", width))]
    if height > 1:
        width, height = image.fit(width, height-1)
        for row in range(height):
            yield image.terminal_row(width, height, row)


class SlideImage(UIControl):
    def __init__(self, picture: Callable[[], EmbeddedImage | None]):
        self.picture = picture

    def create_content(self, width: int, height: int) -> UIContent:
        image = self.picture()
        rows = list(image_rows(image, width, height)) if image is not None else []
        return UIContent(get_line=rows.__getitem__, line_count=len(rows), show_cursor=False)


class Presentation(UIControl):
    def __init__(self):
        self.slide = Slide()
        self.top = 0
        self.width = 0
        self.rows: list[StyleAndTextTuples] = []

    def show(self, slide: Slide):
        self.slide = slide
        self.top = self.width = 0
        self.rows.clear()

    def is_focusable(self) -> bool:
        return True

    def create_content(self, width: int, height: int) -> UIContent:
        width = max(1, width)
        if width != self.width:
            self.width = width
            slide = self.slide
            title_style = "#ddccff " + emphasis(slide.title_style)
            body_style = emphasis(slide.body_style)
            self.rows = [[(title_style, line)] for line in wrap_cells(slide.title.expandtabs(4), width)]
            self.rows.append([])
            for line in slide.body.split("\n"):
                line = line.expandtabs(4)
                if line.startswith("- "):
                    wrapped = wrap_cells("• " + line[2:], width)
                    self.rows.append([("class:stage-bullet", "•"), (body_style, next(wrapped)[1:])])
                    self.rows.extend([(body_style, part)] for part in wrapped)
                else:
                    self.rows.extend([(body_style, part)] for part in wrap_cells(line, width))
            if (image := slide.picture) is not None:
                self.rows.append([])
                self.rows.extend(image_rows(image, width, image.height+1))
        self.top = max(0, min(self.top, len(self.rows)-height))
        return UIContent(get_line=self.get_line, line_count=len(self.rows),
                         cursor_position=Point(x=0, y=self.top), show_cursor=False)

    def get_line(self, row: int) -> StyleAndTextTuples:
        return self.rows[row] if 0 <= row < len(self.rows) else []

    def mouse_handler(self, mouse_event: MouseEvent):
        if mouse_event.event_type == MouseEventType.SCROLL_UP:
            self.top -= 3
        elif mouse_event.event_type == MouseEventType.SCROLL_DOWN:
            self.top += 3
        else:
            return NotImplemented
        return None
