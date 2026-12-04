"""Raster scenes and a zoomable Unicode half-block viewer for terminal apps."""
from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby
from pathlib import Path
from typing import cast

from PIL import Image, ImageDraw, ImageFont
from prompt_toolkit import Application
from prompt_toolkit.filters import Condition, Filter
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import AnyContainer, ConditionalContainer, Dimension, DynamicContainer, Float, HSplit, VSplit, Window
from prompt_toolkit.layout.controls import FormattedTextControl, UIContent, UIControl
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType

from terminal_ui import action_text

RGB = tuple[int, int, int]
Bounds = tuple[float, float, float, float]
FontFace = tuple[Path, int]
ZOOM = (1, 1.5, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64)
SURROUND = "#14232c"


@lru_cache(maxsize=96)
def font(size: int, bold: bool, italic: bool, mono: bool,
         face: FontFace | None = None) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if face is not None:
        path, index = face
        try:
            return ImageFont.truetype(str(path), size, index=index)
        except OSError:
            pass
    windows = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    base = "consola" if mono else "arial"
    windows_suffix = (("z" if bold and italic else "b" if bold else "i" if italic else "")
                      if mono else ("bi" if bold and italic else "bd" if bold else "i" if italic else ""))
    linux = "DejaVuSansMono" if mono else "DejaVuSans"
    linux_suffix = "-BoldOblique" if bold and italic else "-Bold" if bold else "-Oblique" if italic else ""
    for name in (windows / f"{base}{windows_suffix}.ttf", f"{linux}{linux_suffix}.ttf"):
        try:
            return ImageFont.truetype(str(name), size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


class Raster:
    def __init__(self, image: Image.Image, scale: float, x: float, y: float, samples: int = 1):
        self.image, self.scale = image, scale
        self.x, self.y = x, y
        self.samples = samples
        self.draw = ImageDraw.Draw(image)

    @property
    def pixel(self) -> float:
        return self.samples/self.scale

    @property
    def visible(self) -> Bounds:
        return (-self.x/self.scale, -self.y/self.scale,
                (self.image.width-self.x)/self.scale, (self.image.height-self.y)/self.scale)

    def box(self, bounds: Bounds) -> tuple[int, int, int, int]:
        x, y, right, bottom = bounds
        return (round(x*self.scale+self.x), round(y*self.scale+self.y),
                round(right*self.scale+self.x), round(bottom*self.scale+self.y))

    def rect(self, bounds: Bounds, color: str | None, *, outline: str | None = None, stroke: float = 1):
        x, y, right, bottom = self.box(bounds)
        if right > x and bottom > y:
            self.draw.rectangle((x, y, right-1, bottom-1), fill=color, outline=outline,
                                width=max(1, round(stroke*self.scale)))

    def text(self, x: float, y: float, content: str, size: float, color: str,
             *, bold: bool = False, italic: bool = False, mono: bool = False, anchor: str = "lt",
             face: FontFace | None = None):
        if not content or size*self.scale < 1:
            return
        position = (round(x*self.scale+self.x), round(y*self.scale+self.y))
        self.draw.text(position, content, fill=color, anchor=anchor,
                       font=font(max(1, round(size*self.scale)), bold, italic, mono, face))

    def picture(self, bounds: Bounds, source: Image.Image):
        x, y, right, bottom = self.box(bounds)
        left, top = max(0, x), max(0, y)
        end_x, end_y = min(self.image.width, right), min(self.image.height, bottom)
        if end_x <= left or end_y <= top:
            return
        # Sample only the visible region, even when the scaled image is huge.
        sx, sy = source.width/(right-x), source.height/(bottom-y)
        drawn = source.resize((end_x-left, end_y-top), Image.Resampling.LANCZOS,
                              box=((left-x)*sx, (top-y)*sy, min(source.width, (end_x-x)*sx),
                                   min(source.height, (end_y-y)*sy)))
        self.image.paste(drawn, (left, top), drawn.getchannel("A") if drawn.mode == "RGBA" else None)

    def layer(self, bounds: Bounds, paint: Callable[[Raster], None]):
        left, top, right, bottom = self.box(bounds)
        left, top = max(0, left), max(0, top)
        right, bottom = min(right, self.image.width), min(bottom, self.image.height)
        if right > left and bottom > top:
            image = self.image.crop((left, top, right, bottom))
            paint(Raster(image, self.scale, self.x-left, self.y-top, self.samples))
            self.image.paste(image, (left, top))


@dataclass(frozen=True)
class Scene:
    width: float
    height: float
    paint: Callable[[Raster], None]
    paper: str
    focus: tuple[float, float] | None = None
    select: Callable[[float, float], None] | None = None


class Viewport(UIControl):
    def __init__(self, scene: Scene, source: Callable[[], tuple[object, Scene]] | None = None):
        self.scene = scene
        self.source = source
        self.context: object = None
        self.level = 0
        self.center = scene.focus or (scene.width/2, scene.height/2)
        self.width, self.height = 1, 2
        self.rows: list[StyleAndTextTuples] = []
        self.rendered: tuple[object, ...] | None = None

    @property
    def scale(self) -> float:
        return min(max(1, self.width-2)/self.scene.width,
                   max(1, self.height-2)/self.scene.height) * ZOOM[self.level]

    def is_focusable(self) -> bool:
        return True

    def change_scene(self, scene: Scene):
        self.scene = scene
        self.rendered = None
        self.center = scene.focus or (scene.width/2, scene.height/2)

    def clear(self):
        self.context = None
        self.change_scene(Scene(1, 1, lambda _: None, SURROUND))
        self.rows.clear()

    def fit(self):
        self.level = 0
        self.center = self.scene.focus or (self.scene.width/2, self.scene.height/2)

    def zoom(self, step: int, point: tuple[float, float] | None = None):
        self.refresh_scene()
        old = self.scale
        initial = self.level == 0
        self.level = max(0, min(len(ZOOM)-1, self.level+step))
        if self.level == 0:
            self.fit()
        elif point:
            factor = 1/old-1/self.scale
            self.center = (self.center[0]+(point[0]-self.width/2)*factor,
                           self.center[1]+(point[1]-self.height/2)*factor)
        elif initial and self.scene.focus:
            self.center = self.scene.focus

    def pan(self, dx: int, dy: int):
        self.center = (self.center[0] + dx/self.scale, self.center[1] + dy/self.scale)

    def refresh_scene(self):
        if self.source:
            context, scene = self.source()
            if context != self.context:
                self.context = context
                self.change_scene(scene)
            elif scene is not self.scene:
                if scene.focus and scene.focus != self.scene.focus and self.level:
                    x, y = self.center
                    fx, fy = scene.focus
                    if abs(fx-x)*self.scale > self.width*.42 or abs(fy-y)*self.scale > self.height*.42:
                        self.center = scene.focus
                self.scene = scene
                self.rendered = None

    def create_content(self, width: int, height: int) -> UIContent:
        self.width, self.height = max(1, width), max(2, height*2)
        self.refresh_scene()
        scale = self.scale
        half_x, half_y = self.width/(2*scale), self.height/(2*scale)
        self.center = (clamp_center(self.center[0], self.scene.width, half_x),
                       clamp_center(self.center[1], self.scene.height, half_y))
        key = self.width, self.height, scale, self.center
        if key != self.rendered:
            # Draw at subpixel resolution so glyphs smaller than one half-block
            # still leave a readable layout at Fit.
            samples = 4 if scale < .3 else 1
            frame = Image.new("RGB", (self.width*samples, self.height*samples), SURROUND)
            x, y = self.center
            raster = Raster(frame, scale*samples, (self.width/2-x*scale)*samples,
                            (self.height/2-y*scale)*samples, samples)
            raster.rect((0, 0, self.scene.width, self.scene.height), self.scene.paper)
            self.scene.paint(raster)
            if samples > 1:
                frame = frame.resize((self.width, self.height), Image.Resampling.BOX)
            pixels = frame.load()
            assert pixels is not None
            self.rows = [blocks([cast(RGB, pixels[x, y]) for x in range(self.width)],
                                [cast(RGB, pixels[x, y+1]) for x in range(self.width)])
                         for y in range(0, self.height, 2)]
            self.rendered = key
        return UIContent(get_line=self.get_line, line_count=len(self.rows), show_cursor=False)

    def get_line(self, row: int) -> StyleAndTextTuples:
        return self.rows[row] if 0 <= row < len(self.rows) else []

    def mouse_handler(self, mouse_event: MouseEvent):
        point = mouse_event.position
        if mouse_event.event_type in (MouseEventType.SCROLL_UP, MouseEventType.SCROLL_DOWN):
            self.zoom(1 if mouse_event.event_type == MouseEventType.SCROLL_UP else -1, (point.x+.5, point.y*2+1))
            return None
        if (self.scene.select and mouse_event.event_type == MouseEventType.MOUSE_UP
                and mouse_event.button in (MouseButton.LEFT, MouseButton.NONE)):
            x = self.center[0]+(point.x+.5-self.width/2)/self.scale
            y = self.center[1]+(point.y*2+1-self.height/2)/self.scale
            if 0 <= x < self.scene.width and 0 <= y < self.scene.height:
                self.scene.select(x, y)
            return None
        return NotImplemented


class InlineRender:
    """A raster surface that leaves keyboard focus in the editor in either pane mode."""
    def __init__(self, source: Callable[[], tuple[object, Scene]], *, navigate: Callable[[int], None] | None = None):
        self.enabled = False
        self.expanded = False
        self.viewport = Viewport(Scene(1, 1, lambda _: None, SURROUND), source)
        self.navigate = navigate
        bar = "bg:#25434f #e6ffff"
        self.panel = HSplit([
            Window(FormattedTextControl(self.toolbar), height=1, style=bar),
            Window(self.viewport, height=Dimension(min=1)),
            Window(FormattedTextControl(self.controls), height=1, style=bar),
        ], style="bg:" + SURROUND, width=Dimension(min=38, preferred=38, weight=1),
            height=Dimension(min=6, preferred=15))

    def attach(self, editor: AnyContainer, columns: Callable[[], int], *,
               normal: AnyContainer | None = None, breakpoint: int = 88) -> DynamicContainer:
        editing = HSplit([editor], width=Dimension(min=34, preferred=52, weight=1))
        split = VSplit([editing, Window(width=1, char="│", style="#526c79"), self.panel])
        stack = HSplit([editor, self.panel])
        # Keep the editing controls in the layout's focus tree for key bindings,
        # focus changes from raster clicks, and focus restoration after dialogs.
        full = HSplit([ConditionalContainer(editor, filter=False), self.panel])

        def content() -> AnyContainer:
            if not self.enabled:
                return normal if normal is not None else editor
            if self.expanded:
                return full
            return split if columns() >= breakpoint else stack

        return DynamicContainer(content)

    def toggle(self, app: Application):
        self.enabled = not self.enabled
        if not self.enabled:
            self.viewport.clear()
        app.invalidate()

    def add_bindings(self, keys: KeyBindings, available: Filter):
        @keys.add("escape", "m", filter=available)
        def switch(event):
            self.switch_pane(event.app)

        active = available & Condition(lambda: self.enabled)
        for key, action in (("=", lambda: self.viewport.zoom(1)), ("-", lambda: self.viewport.zoom(-1)),
                            ("0", self.viewport.fit)):
            def invoke(event, operation=action):
                operation()
            keys.add("escape", key, filter=active)(invoke)

    def toolbar(self) -> StyleAndTextTuples:
        status = f"{ZOOM[self.viewport.level]*100:g}%" if self.viewport.level else "Fit"
        return ([("bold", f" trueRender {status} ")]
                + action_text(" [−]", lambda: self.viewport.zoom(-1))
                + action_text(" [+]", lambda: self.viewport.zoom(1))
                + action_text(" [Fit]", self.viewport.fit)
                + action_text(" [Split]" if self.expanded else " [Full]", self.switch_pane))

    def switch_pane(self, app: Application | None = None):
        self.expanded = not self.expanded if self.enabled else True
        self.enabled = True
        if app is not None:
            app.invalidate()

    def controls(self) -> StyleAndTextTuples:
        actions: StyleAndTextTuples = [("", " Pan ")]
        for arrow, x, y in (("←", -12, 0), ("→", 12, 0), ("↑", 0, -8), ("↓", 0, 8)):
            actions += action_text(f" {arrow} ", lambda dx=x, dy=y: self.viewport.pan(dx, dy))
        if self.navigate:
            actions += action_text("  [‹] ", lambda: self.turn(-1)) + action_text(" [›] ", lambda: self.turn(1))
        else:
            actions += [("", "  Wheel zoom")]
        return actions

    def turn(self, delta: int):
        if self.navigate:
            self.navigate(delta)


def clamp_center(center: float, length: float, half: float) -> float:
    return length/2 if half*2 >= length else max(half, min(length-half, center))


def blocks(top: list[RGB], bottom: list[RGB]) -> StyleAndTextTuples:
    """Combine two raster scanlines into one row of styled Unicode cells."""
    row: StyleAndTextTuples = []
    for (upper, lower), run in groupby(zip(top, bottom)):
        style = "bg:#%02x%02x%02x" % lower
        char = " "
        if upper != lower:
            style += " #%02x%02x%02x" % upper
            char = "▀"
        row.append((style, char*sum(1 for _ in run)))
    return row


def open_view(app: Application, floats: list[Float], scene: Callable[[int], Scene],
              title: str, *, count: int = 1, index: int = 0):
    """Show a modal snapshot and restore the caller's focus on dismissal."""
    viewport = Viewport(scene(index))
    render_page: Callable[[int], Scene] | None = scene if count > 1 else None
    previous = app.layout.current_control
    keys = KeyBindings()
    window = Window(viewport, always_hide_cursor=True)

    def close():
        nonlocal render_page
        # The toolkit may cache bindings that still reference this window.
        # Release the scene and its file snapshot even while they are cached.
        render_page = None
        viewport.clear()
        floats.remove(overlay)
        app.layout.focus(previous)
        app.invalidate()

    def turn(delta: int):
        nonlocal index
        target = max(0, min(count-1, index+delta))
        if target != index and render_page is not None:
            index = target
            viewport.change_scene(render_page(index))

    for key, operation in (
        ("escape", close),
        ("+", lambda: viewport.zoom(1)), ("=", lambda: viewport.zoom(1)), ("-", lambda: viewport.zoom(-1)),
        ("0", viewport.fit), ("left", lambda: viewport.pan(-12, 0)), ("right", lambda: viewport.pan(12, 0)),
        ("up", lambda: viewport.pan(0, -8)), ("down", lambda: viewport.pan(0, 8)),
        ("pageup", lambda: turn(-1)), ("pagedown", lambda: turn(1)),
    ):
        def invoke(event, action=operation):
            action()
        keys.add(key, eager=True)(invoke)

    def toolbar() -> StyleAndTextTuples:
        status = "Fit" if viewport.level == 0 else f"{ZOOM[viewport.level]*100:g}% of fit"
        position = f"   {index+1}/{count}" if count > 1 else ""
        return ([("bold", f"  trueRender  /  {title}{position}   ")]
                + action_text(" [−] ", lambda: viewport.zoom(-1))
                + [("bold", f" {status} ")]
                + action_text(" [+] ", lambda: viewport.zoom(1))
                + action_text(" [0 Fit] ", viewport.fit)
                + action_text(" [Esc Close] ", close))

    hint = "  +/- Zoom   0 Fit   Arrows Pan   Wheel Zoom"
    if count > 1:
        hint += "   PgUp/PgDn Navigate"
    content = HSplit([
        Window(FormattedTextControl(toolbar), height=1, style="bg:#25434f #e6ffff"),
        window,
        Window(FormattedTextControl(hint), height=1, style="bg:#25434f #e6ffff"),
    ], style="bg:" + SURROUND, modal=True, key_bindings=keys)
    overlay = Float(content=content, top=0, bottom=0, left=0, right=0)
    floats.append(overlay)
    app.layout.update_parents_relations()
    app.layout.focus(window)
    app.invalidate()
