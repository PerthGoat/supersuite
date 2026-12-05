"""Draw a sheet overview from the same calculated values as the editor."""
import math
from bisect import bisect_left, bisect_right
from collections.abc import Callable

from superwrite.objects import decode_image
from true_render import Raster, Scene, font

from .formulas import Address, column_name
from .grid import value_text
from .sheet import DEFAULT_PROPERTIES, Sheet

ROW, COL, GUTTER = 23, 115, 45
PAPER, INK, AXIS, RULE = "#f3f7f5", "#23434a", "#c3ddda", "#a8c2bf"


def sheet_scene(sheet: Sheet, selected: Address, select: Callable[[Address], None] | None,
                bounds: tuple[int, int, int, int] | None = None) -> Scene:
    row, column = selected
    selection_top, selection_left, selection_bottom, selection_right = bounds or (row, column, row, column)
    addresses = sheet.occupied()
    rows = max(8, selection_bottom+1, max((r+1 for r, _ in addresses), default=0))
    columns = max(4, selection_right+1, max((c+1 for _, c in addresses), default=0))
    image_sizes = {address: image.fit(15, 12) for address, image in sheet.images.items()}
    extra_height: dict[int, int] = {}
    for (r, _), (_, h) in image_sizes.items():
        extra_height[r] = max(extra_height.get(r, 0), h*14+4)
    row_tops = [ROW]
    for r in range(rows):
        row_tops.append(row_tops[-1]+ROW+extra_height.get(r, 0))
    width, height = GUTTER+columns*COL, row_tops[-1]

    def paint(canvas: Raster):
        canvas.rect((0, 0, width, ROW), AXIS)
        canvas.rect((0, 0, GUTTER, height), AXIS)
        if select is not None:
            canvas.rect((GUTTER+selection_left*COL, row_tops[selection_top],
                         GUTTER+(selection_right+1)*COL, row_tops[selection_bottom+1]), "#d7efe7")
            left, top = GUTTER+column*COL, row_tops[row]
            canvas.rect((left, top, left+COL, row_tops[row+1]), "#b9e6da", outline="#2b7b72")
        x, y, right, bottom = canvas.visible
        rule_width = max(1, canvas.pixel/3)
        first_row, last_row = max(0, bisect_right(row_tops, y)-1), min(rows, bisect_left(row_tops, bottom))
        first_col, last_col = max(0, math.floor((x-GUTTER)/COL)), min(columns, math.ceil((right-GUTTER)/COL))
        if COL >= 2*canvas.pixel:
            for c in range(first_col, last_col):
                left = GUTTER+c*COL
                canvas.rect((left, 0, left+rule_width, height), RULE)
                if ROW >= canvas.pixel:
                    canvas.text(left+7, 5, column_name(c), 13, INK, bold=True, mono=True)
        if ROW >= canvas.pixel:
            for r in range(first_row, last_row):
                top = row_tops[r]
                canvas.rect((0, top, width, top+rule_width), RULE)
                canvas.text(4, top+5, str(r+1), 12, INK, mono=True)
        if ROW >= canvas.pixel:
            for r in range(first_row, last_row):
                for c in range(first_col, last_col):
                    props = sheet.properties.get((r, c), DEFAULT_PROPERTIES)
                    value = value_text(sheet.value((r, c)), props)[:32]
                    left, top = GUTTER+c*COL, row_tops[r]
                    if value:
                        canvas.layer((left+4, top+3, left+COL-4, top+ROW-2),
                                     lambda cell: cell.text(left+4, top+4, value, 14, INK, mono=True,
                                                            bold=props.bold, italic=props.italic))
                        if props.underline or props.strike:
                            end = left+4+font(14, props.bold, props.italic, True).getlength(value)
                            for offset in ([18] if props.underline else []) + ([11] if props.strike else []):
                                canvas.rect((left+4, top+offset, min(end, left+COL-4), top+offset+1), INK)
                    if props.note and select is not None:
                        canvas.rect((left+COL-7, top+2, left+COL-2, top+7), "#ad6720")
                    if (image := sheet.images.get((r, c))) is not None:
                        w, h = image_sizes[r, c]
                        canvas.picture((left+4, top+ROW, left+4+w*7, top+ROW+h*14), decode_image(image.data))

    def hit(x: float, y: float):
        if select is not None and x >= GUTTER and y >= ROW:
            select((min(rows-1, bisect_right(row_tops, y)-1), math.floor((x-GUTTER)/COL)))

    focus = (GUTTER+(column+.5)*COL, row_tops[row]+ROW/2) if select is not None else None
    return Scene(width, height, paint, PAPER, focus, hit if select is not None else None)
