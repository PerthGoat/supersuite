"""Draw a sheet overview from the same calculated values as the editor."""
from bisect import bisect_left, bisect_right
from collections.abc import Callable

from superwrite.objects import decode_image
from true_render import Raster, Scene, font

from .formulas import Address, Bounds, column_name, nearest_cell
from .grid import COLUMN, value_text
from .sheet import Sheet

ROW, COL, GUTTER = 23, 115, 45
PAPER, INK, AXIS, RULE = "#f3f7f5", "#23434a", "#c3ddda", "#a8c2bf"


def sheet_scene(sheet: Sheet, selected: Address, select: Callable[[Address], None] | None,
                bounds: Bounds | None = None, *, references: tuple[Bounds, ...] = ()) -> Scene:
    row, column = selected
    selection_top, selection_left, selection_bottom, selection_right = bounds or (row, column, row, column)
    addresses = sheet.occupied()
    rows = max(8, selection_bottom+1, max((r+1 for r, _ in addresses), default=0))
    columns = max(4, selection_right+1, max((c+1 for _, c in addresses), default=0), max(sheet.columns, default=-1)+1)
    for _, _, bottom, right in references:
        rows = max(rows, bottom+1)
        columns = max(columns, right+1)
    edges = [GUTTER]
    for c in range(columns):
        edges.append(edges[-1]+round(COL*(sheet.column(c).width or COLUMN)/COLUMN))
    image_sizes = {(r, c): image.fit((edges[c+1]-edges[c]-8)//7, 12) for (r, c), image in sheet.images.items()}
    extra_height: dict[int, int] = {}
    for (r, _), (_, h) in image_sizes.items():
        extra_height[r] = max(extra_height.get(r, 0), h*14+4)
    row_tops = [ROW]
    for r in range(rows):
        row_tops.append(row_tops[-1]+ROW+extra_height.get(r, 0))
    width, height = edges[-1], row_tops[-1]

    def paint(canvas: Raster):
        canvas.rect((0, 0, width, ROW), AXIS)
        canvas.rect((0, 0, GUTTER, height), AXIS)
        if select is not None:
            canvas.rect((edges[selection_left], row_tops[selection_top],
                         edges[selection_right+1], row_tops[selection_bottom+1]), "#d7efe7")
            canvas.rect((edges[column], row_tops[row], edges[column+1], row_tops[row+1]),
                        "#b9e6da", outline="#2b7b72")
            for top, left, bottom, right in references:
                canvas.rect((edges[left], row_tops[top], edges[right+1], row_tops[bottom+1]),
                            "#f4d7a4", outline="#97622f")
        x, y, right, bottom = canvas.visible
        rule_width = max(1, canvas.pixel/3)
        first_row, last_row = max(0, bisect_right(row_tops, y)-1), min(rows, bisect_left(row_tops, bottom))
        first_col, last_col = max(0, bisect_right(edges, x)-1), min(columns, bisect_left(edges, right))
        if COL >= 2*canvas.pixel:
            for c in range(first_col, last_col):
                left = edges[c]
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
                    props = sheet.display_properties((r, c))
                    raw = sheet.value((r, c))
                    value = value_text(raw, props)[:2*(sheet.column(c).width or COLUMN)]
                    left, end_x, top = edges[c], edges[c+1], row_tops[r]
                    if value:
                        length = font(14, props.bold, props.italic, True).getlength(value)
                        space = max(0, end_x-left-8-length)
                        align = sheet.column(c).align(raw)
                        start = left+4+(space if align == "right" else space/2 if align == "center" else 0)
                        canvas.layer((left+4, top+3, end_x-4, top+ROW-2),
                                     lambda cell: cell.text(start, top+4, value, 14, INK, mono=True,
                                                            bold=props.bold, italic=props.italic))
                        if props.underline or props.strike:
                            for offset in ([18] if props.underline else []) + ([11] if props.strike else []):
                                canvas.rect((start, top+offset, min(start+length, end_x-4), top+offset+1), INK)
                    if props.note and select is not None:
                        canvas.rect((end_x-7, top+2, end_x-2, top+7), "#ad6720")
                    if (image := sheet.images.get((r, c))) is not None:
                        w, h = image_sizes[r, c]
                        canvas.picture((left+4, top+ROW, left+4+w*7, top+ROW+h*14), decode_image(image.data))

    def hit(x: float, y: float):
        if select is not None and GUTTER <= x < width and ROW <= y < height:
            select((bisect_right(row_tops, y)-1, bisect_right(edges, x)-1))

    focus_row, focus_col = nearest_cell(selected, references[0]) if references else selected
    focus = ((edges[focus_col]+edges[focus_col+1])/2, row_tops[focus_row]+ROW/2) if select is not None else None
    return Scene(width, height, paint, PAPER, focus, hit if select is not None else None)
