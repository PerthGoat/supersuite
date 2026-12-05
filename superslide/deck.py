"""Slides and their native file format."""
import json
from dataclasses import asdict, dataclass, field
from functools import cached_property
from html import escape
from pathlib import Path

from suite_files import Recovery, atomic_write
from superwrite.model import TextStyle
from superwrite.objects import EmbeddedImage, decode_image, image_height

TITLE_STYLE = TextStyle(bold=True, font="", size=32)
BODY_STYLE = TextStyle(font="", size=18)
IMAGE_WIDTH = 42


@dataclass(frozen=True)
class Slide:
    title: str = ""
    body: str = ""
    title_style: TextStyle = TITLE_STYLE
    body_style: TextStyle = BODY_STYLE
    notes: str = ""
    image: str = ""
    image_alt: str = ""
    image_size: tuple[int, int] | None = None

    @cached_property
    def picture(self) -> EmbeddedImage | None:
        if not self.image:
            return None
        if self.image_size is None:
            source = decode_image(self.image)
            width, height = IMAGE_WIDTH, image_height(IMAGE_WIDTH, source.width, source.height)
        else:
            width, height = self.image_size
        return EmbeddedImage(self.image, self.image_alt, width, height)


DeckState = tuple[list[Slide], int, bool, int]


@dataclass
class Deck:
    slides: list[Slide]
    path: Path | None = None
    index: int = 0
    saved: list[Slide] | None = field(init=False)
    undo: list[DeckState] = field(default_factory=list)
    redo: list[DeckState] = field(default_factory=list)
    recovery: Recovery = field(default_factory=Recovery)

    def __post_init__(self):
        self.saved = None if self.path and self.path.suffix.lower() in (".txt", ".md", ".bak") else self.slides.copy()

    @property
    def dirty(self) -> bool:
        return self.saved != self.slides


def load_deck(path: Path) -> list[Slide]:
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() in (".txt", ".md"):
        slides = []
        for section in text.removesuffix("\n").split("\n\n---\n\n"):
            title, _, body = section.partition("\n")
            if path.suffix.lower() == ".md":
                title = title.removeprefix("# ")
            slides.append(Slide(title, body.removeprefix("\n")))
        return slides
    data = json.loads(text)
    if (not isinstance(data, dict) or data.get("format") != "superslide"
            or type(data.get("version")) is not int or data["version"] not in (1, 2, 3)):
        raise ValueError("This is not a supported SuperSlide deck.")
    slides = data.get("slides")
    if not isinstance(slides, list) or not slides:
        raise ValueError("A deck must contain at least one slide.")
    result = []
    for index, slide in enumerate(slides, 1):
        if not isinstance(slide, dict):
            raise ValueError(f"Invalid slide {index}.")
        title, body = slide.get("title"), slide.get("body")
        if not isinstance(title, str) or "\n" in title or "\r" in title or not isinstance(body, str):
            raise ValueError(f"Slide {index} needs a single-line title and a text body.")
        styles: list[TextStyle] = []
        for key, default in (("title_style", TITLE_STYLE), ("body_style", BODY_STYLE)):
            settings = slide.get(key)
            if settings is None:
                styles.append(default)
            else:
                if not isinstance(settings, dict):
                    raise ValueError(f"Invalid font settings on slide {index}.")
                try:
                    style = TextStyle(**settings)
                except TypeError as exc:
                    raise ValueError(f"Invalid font settings on slide {index}.") from exc
                style.validate()
                styles.append(style)
        notes, image, alt = (slide.get(key, "") for key in ("notes", "image", "image_alt"))
        if not all(isinstance(value, str) for value in (notes, image, alt)):
            raise ValueError(f"Invalid notes or image on slide {index}.")
        size = slide.get("image_size")
        if size is not None and (not image or not isinstance(size, list) or len(size) != 2):
            raise ValueError(f"Invalid image size on slide {index}.")
        item = Slide(title, body.replace("\r\n", "\n").replace("\r", "\n"), styles[0], styles[1],
                     notes=notes, image=image, image_alt=alt, image_size=(size[0], size[1]) if size else None)
        if item.picture is not None:
            item.picture.validate()
        result.append(item)
    return result


def deck_bytes(slides: list[Slide], recovery_source: str | None = None) -> bytes:
    rich = any(slide.title_style != TITLE_STYLE or slide.body_style != BODY_STYLE
               or slide.notes or slide.image or slide.image_alt
               for slide in slides)
    version = 3 if any(slide.image_size is not None for slide in slides) else 2 if rich else 1
    data = {"format": "superslide", "version": version,
            "slides": [{key: value for key, value in asdict(slide).items() if key != "image_size" or value is not None}
                       if rich else {"title": slide.title, "body": slide.body} for slide in slides]}
    if recovery_source is not None:
        data["recovery_source"] = recovery_source
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def save_deck(path: Path, slides: list[Slide]) -> Path:
    return atomic_write(path, deck_bytes(slides), backup=True)


def emphasis(style: TextStyle) -> str:
    return " ".join(label for label, on in (("bold", style.bold), ("italic", style.italic),
                                             ("underline", style.underline), ("strike", style.strike)) if on)


def css(style: TextStyle) -> str:
    rules = [f"font-size:{style.size}px"]
    if style.font:
        family = "".join(char if char.isascii() and char.isalnum() else f"\\{ord(char):x} " for char in style.font)
        rules.append(f"font-family:'{family}',sans-serif")
    rules.append("font-weight:bold" if style.bold else "font-weight:normal")
    if style.italic:
        rules.append("font-style:italic")
    decoration = " ".join(name for name, enabled in (("underline", style.underline), ("line-through", style.strike)) if enabled)
    if decoration:
        rules.append("text-decoration:" + decoration)
    if style.color:
        style.validate()
        rules.append("color:" + style.color)
    return ";".join(rules)


def export_deck(path: Path, slides: list[Slide]) -> Path:
    if path.suffix.lower() == ".html":
        sections = []
        for slide in slides:
            lines = [f'<section><h1 style="{css(slide.title_style)}">{escape(slide.title)}</h1>'
                     f'<div style="{css(slide.body_style)}">']
            in_list = False
            for line in slide.body.split("\n"):
                bullet = line.startswith("- ")
                if bullet != in_list:
                    lines.append("<ul>" if bullet else "</ul>")
                    in_list = bullet
                if bullet:
                    lines.append(f"<li>{escape(line[2:])}</li>")
                else:
                    lines.append(f"<div>{escape(line) or '<br>'}</div>")
            if in_list:
                lines.append("</ul>")
            lines.append("</div>")
            if (image := slide.picture) is not None:
                lines.append(image.html())
                lines.append('<details><summary>Original image</summary>'
                             f'<img src="data:image/png;base64,{escape(image.data, quote=True)}" '
                             f'alt="{escape(image.alt, quote=True)}"></details>')
            sections.append("".join(lines) + "</section>")
        title = escape(slides[0].title or path.stem) if slides else escape(path.stem)
        output = (f'<!doctype html><html lang="en"><meta charset="utf-8"><title>{title}</title>'
                  '<style>body{font:18px system-ui;margin:2rem;color:#173746}'
                  'section{box-sizing:border-box;max-width:60rem;margin:0 auto 2rem;padding:2rem;'
                  'border-top:6px solid #2b6c71;overflow-wrap:anywhere;white-space:pre-wrap}'
                  'section img{display:block;max-width:100%;max-height:22rem;margin:1rem auto}'
                  '@media print{section+section{break-before:page}body{margin:0}}</style>'
                  + "".join(sections) + "</html>")
    elif path.suffix.lower() == ".txt":
        sections = []
        for slide in slides:
            text = f"{slide.title}\n\n{slide.body}"
            if (image := slide.picture) is not None:
                text += "\n\n" + "\n".join(image.plain_lines())
            sections.append(text)
        output = "\n\n---\n\n".join(sections) + "\n"
    else:
        raise ValueError("Export to .html or .txt.")
    return atomic_write(path, output.encode("utf-8"))


def demo_deck() -> list[Slide]:
    return [
        Slide("A weekend on the coast",
              "Three stops along the headland\n\n"
              "Start at the harbor, walk the bluff trail, and make time for the tide pools."),
        Slide("The harbor",
              "Saturday morning\n\n"
              "- Meet at the pier at 9:00.\n"
              "- Bring a warm layer and a packed lunch.\n"
              "- Pick up a trail map before leaving town."),
        Slide("Bluffs and tide pools",
              "Saturday afternoon\n\n"
              "- Follow the marked trail to the overlook.\n"
              "- Check the tide table before going down to the rocks.\n"
              "- Return to the harbor before dark."),
    ]
