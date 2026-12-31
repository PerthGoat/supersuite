"""Sparse sheet storage, edit history, and persistence."""
from __future__ import annotations

import csv
import json
from collections.abc import Mapping
from copy import copy
from dataclasses import asdict, dataclass, field, replace
from decimal import Decimal
from html import escape
from io import StringIO
from itertools import chain
from pathlib import Path

from suite_files import atomic_write
from superwrite.objects import EmbeddedImage

from .formulas import (
    COLUMNS, NUMERIC, ROWS, Address, Bounds, CellError, Formula, FormulaError, Scalar, cell_name, column_name, finite,
    parse_address, shifted_formula,
)

Value = Scalar | CellError

NUMBER_FORMATS = {"general": "General", "decimal": "Two decimal places", "percent": "Percent", "currency": "USD ($)"}
ALIGNMENTS = ("auto", "left", "center", "right")
MIN_WIDTH, MAX_WIDTH = 5, 120


@dataclass(frozen=True)
class ColumnProperties:
    width: int | None = None
    alignment: str = "auto"
    number: str = "general"

    def __post_init__(self):
        if self.width is not None and (type(self.width) is not int or not MIN_WIDTH <= self.width <= MAX_WIDTH):
            raise ValueError(f"Column width must be between {MIN_WIDTH} and {MAX_WIDTH}.")
        if self.alignment not in ALIGNMENTS or not isinstance(self.number, str) or self.number not in NUMBER_FORMATS:
            raise ValueError("Invalid column format.")

    def align(self, value: Value) -> str:
        if self.alignment == "auto":
            return "right" if isinstance(value, float) else "left"
        return self.alignment


DEFAULT_COLUMN = ColumnProperties()


@dataclass(frozen=True)
class CellProperties:
    number: str = "general"
    bold: bool = False
    italic: bool = False
    underline: bool = False
    note: str = ""
    strike: bool = False

    def validate(self):
        if not isinstance(self.number, str) or self.number not in NUMBER_FORMATS:
            raise ValueError("Invalid cell number format.")
        if any(type(value) is not bool for value in (self.bold, self.italic, self.underline, self.strike)) or not isinstance(self.note, str):
            raise ValueError("Invalid cell properties.")

    def style(self) -> str:
        return " ".join(key for key, enabled in (("bold", self.bold), ("italic", self.italic),
                                                 ("underline", self.underline), ("strike", self.strike)) if enabled)

    def format_number(self, value: float) -> str:
        if self.number == "decimal":
            return f"{value:,.2f}"
        if self.number == "percent":
            return f"{Decimal(str(value)).scaleb(2):.2f}%"
        if self.number == "currency":
            return f"{'-' if value < 0 else ''}${abs(value):,.2f}"
        return format(value or 0.0, ".12g")


DEFAULT_PROPERTIES = CellProperties()


@dataclass(frozen=True)
class Cell:
    raw: str = ""
    properties: CellProperties = DEFAULT_PROPERTIES
    image: EmbeddedImage | None = None


EMPTY_CELL = Cell()
SheetState = tuple[dict[Address, str], dict[Address, CellProperties], dict[Address, EmbeddedImage],
                   dict[int, ColumnProperties]]


@dataclass
class Changes:
    cells: dict[Address, Cell] = field(default_factory=dict)
    columns: dict[int, ColumnProperties] = field(default_factory=dict)


Edit = tuple[Address, Changes, Changes]


def normalized(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


class Sheet:
    def __init__(self, cells: dict[Address, str] | None = None, path: Path | None = None,
                 properties: dict[Address, CellProperties] | None = None,
                 images: dict[Address, EmbeddedImage] | None = None,
                 columns: dict[int, ColumnProperties] | None = None):
        self.cells = {address: normalized(text) for address, text in (cells or {}).items() if text}
        self.path = path
        self.source = path
        self.properties = {address: style for address, style in (properties or {}).items() if style != DEFAULT_PROPERTIES}
        self.images = dict(images or {})
        self.columns = {c: props for c, props in (columns or {}).items() if props != DEFAULT_COLUMN}
        self.saved: SheetState | None = self.snapshot()
        self.cache: dict[Address, Value] = {}
        self.revision = 0
        self.undo_stack: list[Edit] = []
        self.redo_stack: list[Edit] = []

    @property
    def dirty(self) -> bool:
        return self.saved != (self.cells, self.properties, self.images, self.columns)

    def snapshot(self) -> SheetState:
        return self.cells.copy(), self.properties.copy(), self.images.copy(), self.columns.copy()

    def column(self, index: int) -> ColumnProperties:
        return self.columns.get(index, DEFAULT_COLUMN)

    def display_properties(self, address: Address) -> CellProperties:
        props = self.properties.get(address, DEFAULT_PROPERTIES)
        number = self.column(address[1]).number
        if number != "general" and props.number == "general":
            return replace(props, number=number)
        return props

    def raw(self, address: Address) -> str:
        return self.cells.get(address, "")

    def cell(self, address: Address) -> Cell:
        raw = self.raw(address)
        properties = self.properties.get(address, DEFAULT_PROPERTIES)
        image = self.images.get(address)
        return Cell(raw, properties, image) if raw or properties is not DEFAULT_PROPERTIES or image else EMPTY_CELL

    def occupied(self) -> set[Address]:
        return self.cells.keys() | self.properties.keys() | self.images.keys()

    def occupied_in(self, bounds: tuple[int, int, int, int]) -> set[Address]:
        top, left, bottom, right = bounds
        if (bottom-top+1)*(right-left+1) <= len(self.cells)+len(self.properties)+len(self.images):
            return {(r, c) for r in range(top, bottom+1) for c in range(left, right+1)
                    if (r, c) in self.cells or (r, c) in self.properties or (r, c) in self.images}
        return {(r, c) for r, c in chain(self.cells, self.properties, self.images) if top <= r <= bottom and left <= c <= right}

    def with_draft(self, address: Address, text: str) -> Sheet:
        """Calculate against an in-progress input without committing or touching undo."""
        draft = copy(self)
        draft.cells = self.cells.copy()
        draft.properties = self.properties.copy()
        draft.images = self.images.copy()
        draft.columns = self.columns.copy()
        draft.cache = {}
        draft.undo_stack = self.undo_stack.copy()
        draft.redo_stack = self.redo_stack.copy()
        draft._write(Changes({address: replace(self.cell(address), raw=normalized(text))}))
        return draft

    def edit(self, address: Address, text: str):
        self.edit_cells({address: text}, address)

    def _write(self, changes: Changes):
        for index, props in changes.columns.items():
            if props == DEFAULT_COLUMN:
                self.columns.pop(index, None)
            else:
                self.columns[index] = props
        for address, cell in changes.cells.items():
            if self.raw(address) != cell.raw:
                if cell.raw:
                    self.cells[address] = cell.raw
                else:
                    self.cells.pop(address, None)
                self.cache.clear()
            if cell.properties != DEFAULT_PROPERTIES:
                self.properties[address] = cell.properties
            else:
                self.properties.pop(address, None)
            if cell.image is not None:
                self.images[address] = cell.image
            else:
                self.images.pop(address, None)
        self.revision += 1

    def edit_cells(self, changes: Mapping[Address, str], focus: Address):
        self.edit_data({address: replace(self.cell(address), raw=text) for address, text in changes.items()}, focus)

    def fill(self, bounds: Bounds, focus: Address, *, vertical: bool, source: int):
        """Extend a source row or column into an already bounded selection."""
        top, left, bottom, right = bounds
        if vertical:
            source_bounds = source, left, source, right
            first, last = top, bottom
            axis = 0
        else:
            source_bounds = top, source, bottom, source
            first, last = left, right
            axis = 1
        # Blank source cells also replace existing destinations, without storing
        # every blank in a large rectangle.
        changes = {a: EMPTY_CELL for a in self.occupied_in(bounds) if a[axis] != source}
        for row, column in self.occupied_in(source_bounds):
            cell = self.cell((row, column))
            for index in range(first, last+1):
                if index == source:
                    continue
                target = (index, column) if vertical else (row, index)
                text = shifted_formula(cell.raw, target[0]-row, target[1]-column)
                changes[target] = replace(cell, raw=text) if text != cell.raw else cell
        self.edit_data(changes, focus)

    def edit_columns(self, columns: dict[int, ColumnProperties], focus: Address, *, reset_numbers: bool = False):
        # Changing a column's number format replaces earlier cell overrides in one undo step.
        changed = {c for c, props in columns.items() if reset_numbers or props.number != self.column(c).number}
        edits = {}
        if changed:
            for address, props in self.properties.items():
                if address[1] in changed and props.number != "general":
                    edits[address] = replace(self.cell(address), properties=replace(props, number="general"))
        self.edit_data(edits, focus, columns=columns)

    def edit_data(self, changes: dict[Address, Cell], focus: Address, *,
                  columns: dict[int, ColumnProperties] | None = None):
        before, after = Changes(), Changes()
        for index, props in (columns or {}).items():
            if not 0 <= index < COLUMNS:
                raise ValueError("Column outside the sheet.")
            if props != self.column(index):
                before.columns[index], after.columns[index] = self.column(index), props
        for address, cell in changes.items():
            old = self.cell(address)
            raw = normalized(cell.raw)
            if raw != cell.raw:
                cell = replace(cell, raw=raw)
            if cell != old:
                before.cells[address], after.cells[address] = old, cell
        if after.cells or after.columns:
            self._write(after)
            self.undo_stack.append((focus, before, after))
            if len(self.undo_stack) > 300:
                del self.undo_stack[0]
            self.redo_stack.clear()

    def undo(self) -> Address | None:
        if self.undo_stack:
            edit = self.undo_stack.pop()
            self.redo_stack.append(edit)
            self._write(edit[1])
            return edit[0]
        return None

    def redo(self) -> Address | None:
        if self.redo_stack:
            edit = self.redo_stack.pop()
            self.undo_stack.append(edit)
            self._write(edit[2])
            return edit[0]
        return None

    def value(self, address: Address) -> Value:
        if address not in self.cells:
            return None
        if address in self.cache:
            return self.cache[address]
        try:
            return self._value(address, set())
        except FormulaError as exc:
            return exc.code
        except RecursionError:
            return CellError.LIMIT

    def _value(self, address: Address, active: set[Address]) -> Scalar:
        text = self.raw(address)
        if not text:
            return None
        if address in self.cache:
            result = self.cache[address]
            if isinstance(result, CellError):
                raise FormulaError(result)
            return result
        if address in active:
            raise FormulaError(CellError.CYCLE)
        active.add(address)
        try:
            if text.startswith("="):
                result = Formula(text[1:], lambda ref: self._value(ref, active), self.cells.keys()).calculate()
                if result is None:
                    result = 0.0
            elif text.startswith("'"):
                result = text[1:]
            elif NUMERIC.fullmatch(text.strip()):
                result = finite(float(text))
            else:
                result = text
        except FormulaError as exc:
            self.cache[address] = exc.code
            raise
        finally:
            active.remove(address)
        self.cache[address] = result
        return result

    def native_bytes(self, recovery_source: str | None = None) -> bytes:
        version = 2 if self.properties else 1
        if self.images or any(props.strike for props in self.properties.values()):
            version = 3
        if self.columns:
            version = 4
        data = {"format": "supersheet", "version": version,
                "cells": {cell_name(address): value for address, value in sorted(self.cells.items())}}
        if self.columns:
            data["columns"] = {column_name(c): asdict(props) for c, props in sorted(self.columns.items())}
        if self.properties:
            data["properties"] = {cell_name(address): {key: value for key, value in asdict(props).items()
                                                      if key != "strike" or value}
                                  for address, props in sorted(self.properties.items())}
        if self.images:
            data["images"] = {cell_name(address): asdict(image) for address, image in sorted(self.images.items())}
        if recovery_source is not None:
            data["recovery_source"] = recovery_source
        return (json.dumps(data, ensure_ascii=True, indent=2) + "\n").encode("utf-8")

    def save(self, path: Path) -> Path:
        self.path = atomic_write(path, self.native_bytes(), backup=True)
        self.source = self.path
        self.saved = self.snapshot()
        return self.path

    def export(self, path: Path) -> Path:
        kind = path.suffix.lower()
        if kind not in (".csv", ".html"):
            raise ValueError("Export to .csv or .html.")
        if self.source and path.expanduser().resolve() == self.source:
            raise ValueError("Choose a different path from the open sheet.")
        addresses = self.occupied() if kind == ".html" else self.cells
        last_row = max((row for row, _ in addresses), default=-1)
        last_column = max((column for _, column in addresses), default=-1)
        output = StringIO(newline="")
        if kind == ".html":
            title = escape(self.path.stem if self.path else "SuperSheet")
            output.write(f'<!doctype html><html lang="en"><meta charset="utf-8"><title>{title}</title>'
                         '<style>body{font:14px system-ui}table{border-collapse:collapse}'
                         'td{border:1px solid #aaa;padding:.3em;white-space:pre-wrap;overflow-wrap:anywhere}'
                         'tr{break-inside:avoid}.bold{font-weight:bold}.italic{font-style:italic}'
                         '.underline{text-decoration:underline}.strike{text-decoration:line-through}'
                         '.underline.strike{text-decoration:underline line-through}'
                         '.number{text-align:right}</style><table>')
            if self.columns:
                output.write("<colgroup>")
                for column in range(last_column+1):
                    width = self.column(column).width
                    output.write(f'<col style="width:{width}ch">' if width else "<col>")
                output.write("</colgroup>")
        writer = csv.writer(output)
        for row in range(last_row + 1):
            values = [self.value((row, column)) for column in range(last_column + 1)]
            if kind == ".csv":
                fields = []
                for value in values:
                    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "'")):
                        value = "'" + value
                    fields.append(value.value if isinstance(value, CellError) else value)
                writer.writerow(fields)
            else:
                output.write("<tr>")
                for column, value in enumerate(values):
                    props = self.display_properties((row, column))
                    style = props.style()
                    if isinstance(value, float):
                        label, style = props.format_number(value), style + " number"
                    else:
                        label = value.value if isinstance(value, CellError) else value or ""
                    safe = escape(str(label))
                    image = self.images.get((row, column))
                    if image is not None:
                        safe += image.html()
                    alignment = self.column(column).alignment
                    attrs = f' class="{style}"' if style else ""
                    if alignment != "auto":
                        attrs += f' style="text-align:{alignment}"'
                    output.write(f"<td{attrs}>{safe}</td>")
                output.write("</tr>\n")
        if kind == ".html":
            output.write("</table></html>")
        return atomic_write(path, output.getvalue().encode("utf-8", errors="replace"))


def load_sheet(path: Path) -> Sheet:
    path = path.expanduser().resolve()
    if path.suffix.lower() == ".csv":
        cells = {}
        try:
            with path.open(encoding="utf-8-sig", newline="") as stream:
                for row, fields in enumerate(csv.reader(stream, strict=True)):
                    if row >= ROWS or len(fields) > COLUMNS:
                        raise ValueError(f"CSV must fit within {ROWS:,} rows and {COLUMNS} columns.")
                    for column, value in enumerate(fields):
                        if value:
                            cells[row, column] = value
        except csv.Error as exc:
            raise ValueError(f"Invalid CSV: {exc}") from exc
        sheet = Sheet(cells)
        sheet.source = path
        sheet.saved = None
        return sheet
    backup = path.name.lower().endswith(".ssheet.bak")
    if path.suffix.lower() != ".ssheet" and not backup:
        raise ValueError("Open a .ssheet or .csv file.")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if (not isinstance(data, dict) or data.get("format") != "supersheet"
            or type(data.get("version")) is not int or data["version"] not in (1, 2, 3, 4)
            or not isinstance(data.get("cells"), dict)):
        raise ValueError("This is not a supported SuperSheet file.")
    cells = {}
    for name, text in data["cells"].items():
        try:
            address = parse_address(name)
        except FormulaError as exc:
            raise ValueError(f"Invalid cell address: {name!r}") from exc
        if not isinstance(text, str) or address in cells:
            raise ValueError(f"Invalid or duplicate cell: {name}")
        cells[address] = text
    properties = {}
    values = data.get("properties", {})
    if not isinstance(values, dict):
        raise ValueError("Invalid cell properties.")
    for name, value in values.items():
        try:
            address = parse_address(name)
            if address in properties or not isinstance(value, dict):
                raise ValueError("Invalid or duplicate cell properties.")
            props = CellProperties(**value)
            props.validate()
        except (FormulaError, TypeError, ValueError) as exc:
            raise ValueError(f"Invalid cell properties at {name!r}.") from exc
        properties[address] = props
    images = {}
    values = data.get("images", {})
    if not isinstance(values, dict):
        raise ValueError("Invalid cell images.")
    for name, value in values.items():
        try:
            address = parse_address(name)
            if address in images or not isinstance(value, dict):
                raise ValueError("Invalid or duplicate cell image.")
            image = EmbeddedImage(**value)
            image.validate()
        except (FormulaError, TypeError, ValueError) as exc:
            raise ValueError(f"Invalid cell image at {name!r}. {exc}") from exc
        images[address] = image
    columns = {}
    values = data.get("columns", {})
    if not isinstance(values, dict):
        raise ValueError("Invalid columns.")
    for name, value in values.items():
        try:
            column = parse_address(name + "1")[1]
            if name.upper() != column_name(column) or column in columns or not isinstance(value, dict):
                raise ValueError("Invalid or duplicate column.")
            columns[column] = ColumnProperties(**value)
        except (FormulaError, TypeError, ValueError) as exc:
            raise ValueError(f"Invalid column properties at {name!r}.") from exc
    sheet = Sheet(cells, None if backup else path, properties, images, columns)
    if backup:
        sheet.saved = None
        sheet.source = path
    return sheet
