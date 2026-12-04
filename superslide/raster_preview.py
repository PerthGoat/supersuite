"""TrueRender slide scenes."""
from bisect import bisect_right
from collections.abc import Callable
from functools import lru_cache

from superwrite.model import TextStyle
from superwrite.objects import decode_image
from superwrite.system_fonts import system_font_face
from true_render import Raster, Scene, font

from .deck import Slide


@lru_cache(maxsize=2048)
def glyph_width(char: str, size: int, style: TextStyle | None = None) -> float:
    return slide_font(size, style).getlength(char.expandtabs(4))


def slide_font(size: int, style: TextStyle | None):
    if style is None:
        return font(size, size == 32, False, False)
    return font(size, style.bold, style.italic, False, system_font_face(style.font, style.bold, style.italic))


def wrap(text: str, width: int, size: int, offset: int = 0, *, style: TextStyle | None = None) -> list[tuple[str, int]]:
    """Wrap to the available raster width while keeping every source offset."""
    lines = []
    start = 0
    while start < len(text):
        end = whitespace = start
        length = 0.0
        while end < len(text):
            char = text[end]
            length += glyph_width(char, size, style)
            if length > width and end > start:
                if whitespace > start:
                    end = whitespace
                break
            end += 1
            if char.isspace():
                whitespace = end
        lines.append((text[start:end], offset+start))
        start = end
    return lines or [("", offset)]


def slide_scene(slide: Slide, caret: tuple[bool, int] | None = None,
                select: Callable[[bool, int], None] | None = None) -> Scene:
    paper = "#f1f6f4"
    title_style, body_style = slide.title_style, slide.body_style
    title_step, body_step = title_style.size+2, body_style.size+4
    title = wrap(slide.title, 566, title_style.size, style=title_style)
    body: list[tuple[str, int, bool, bool]] = []
    offset = 0
    for line in slide.body.split("\n"):
        bullet = line.startswith("- ")
        skip = 2 if bullet else 0
        wrapped = wrap(line[skip:], 546 if bullet else 566, body_style.size, offset+skip, style=body_style)
        body.extend((value, start, bullet, subline == 0) for subline, (value, start) in enumerate(wrapped))
        offset += len(line)+1
    body_top = 65+title_step*len(title)
    image = decode_image(slide.image) if slide.image else None
    image_top = body_top+len(body)*body_step+12
    scale = min(1.0, 566/image.width, 280/image.height) if image else 0.0
    image_width, image_height = (image.width*scale, image.height*scale) if image else (0.0, 0.0)
    height = max(360, int(image_top+image_height+20))

    def field(is_title: bool, row: int) -> tuple[str, int, int, int, TextStyle]:
        if is_title:
            text, start = title[row]
            return text, start, 37, 43+row*title_step, title_style
        text, start, bullet, _ = body[row]
        return text, start, 57 if bullet else 37, body_top+row*body_step, body_style

    def measure(text: str, style: TextStyle) -> float:
        return slide_font(style.size, style).getlength(text.expandtabs(4))

    focus = None
    marker = None
    if caret is not None:
        is_title, cursor = caret
        source = title if is_title else body
        row = max(0, bisect_right(source, cursor, key=lambda line: line[1])-1)
        value, start, x, y, style = field(is_title, row)
        marker = (x+measure(value[:max(0, cursor-start)], style), y, style.size)
        focus = (marker[0], marker[1]+style.size/2)

    def hit(x: float, y: float):
        if select is None:
            return
        is_title = y < body_top-8
        if is_title:
            row = max(0, min(len(title)-1, int((y-43)//title_step)))
        else:
            row = max(0, min(len(body)-1, int((y-body_top)//body_step)))
        value, start, left, _, style = field(is_title, row)
        index = min(range(len(value)+1), key=lambda i: abs(left+measure(value[:i], style)-x))
        select(is_title, start+index)

    def draw_text(canvas: Raster, line: str, x: int, y: int, style: TextStyle, default_color: str):
        color = style.color or default_color
        face = system_font_face(style.font, style.bold, style.italic)
        canvas.text(x, y, line.expandtabs(4), style.size, color, bold=style.bold, italic=style.italic, face=face)
        if style.underline or style.strike:
            end = x+measure(line, style)
            for offset in ([style.size] if style.underline else []) + ([style.size//2] if style.strike else []):
                canvas.rect((x, y+offset, end, y+offset+max(1, canvas.pixel/2)), color)

    def paint(canvas: Raster):
        canvas.rect((0, 0, 640, 12), "#2b6c71")
        _, top, _, bottom = canvas.visible
        for row in range(max(0, int((top-43)//title_step)), min(len(title), int((bottom-43)//title_step)+1)):
            draw_text(canvas, title[row][0], 37, 43+row*title_step, title_style, "#173746")
        for row in range(max(0, int((top-body_top)//body_step)), min(len(body), int((bottom-body_top)//body_step)+1)):
            line, _, bullet, first = body[row]
            y = body_top+row*body_step
            if bullet and first:
                canvas.rect((40, y+6, 46, y+12), "#2b6c71")
            draw_text(canvas, line, 57 if bullet else 37, y, body_style, "#233d49")
        if image is not None:
            left = (640-image_width)/2
            canvas.picture((left, image_top, left+image_width, image_top+image_height), image)
        if marker:
            x, y, size = marker
            canvas.rect((x, y, x+max(2, canvas.pixel), y+size), "#287c70")

    return Scene(640, height, paint, paper, focus, hit if select else None)
