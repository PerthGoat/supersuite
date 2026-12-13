"""Sparse sheet storage, edit history, and persistence."""
from __future__ import annotations

import csv
import json
from collections.abc import Mapping
from copy import copy
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
from html import escape
from io import StringIO
from itertools import chain
from pathlib import Path

from suite_files import atomic_write
from superwrite.objects import EmbeddedImage

from .formulas import (
    COLUMNS, NUMERIC, ROWS, Address, CellError, Formula, FormulaError, Scalar, cell_name, finite, parse_address,
)

Value = Scalar | CellError

NUMBER_FORMATS = {"general": "General", "decimal": "Two decimal places", "percent": "Percent", "currency": "USD ($)"}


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
Edit = tuple[Address, dict[Address, Cell], dict[Address, Cell]]
SheetState = tuple[dict[Address, str], dict[Address, CellProperties], dict[Address, EmbeddedImage]]


def normalized(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


class Sheet:
    def __init__(self, cells: dict[Address, str] | None = None, path: Path | None = None,
                 properties: dict[Address, CellProperties] | None = None,
                 images: dict[Address, EmbeddedImage] | None = None):
        self.cells = {address: normalized(text) for address, text in (cells or {}).items() if text}
        self.path = path
        self.source = path
        self.properties = {address: style for address, style in (properties or {}).items() if style != DEFAULT_PROPERTIES}
        self.images = dict(images or {})
        self.saved: SheetState | None = self.snapshot()
        self.cache: dict[Address, Value] = {}
        self.revision = 0
        self.undo_stack: list[Edit] = []
        self.redo_stack: list[Edit] = []

    @property
    def dirty(self) -> bool:
        return self.saved != (self.cells, self.properties, self.images)

    def snapshot(self) -> SheetState:
        return self.cells.copy(), self.properties.copy(), self.images.copy()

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
        draft.cache = {}
        draft.undo_stack = self.undo_stack.copy()
        draft.redo_stack = self.redo_stack.copy()
        draft._write_cells({address: replace(self.cell(address), raw=normalized(text))})
        return draft

    def edit(self, address: Address, text: str):
        self.edit_cells({address: text}, address)

    def _write_cells(self, changes: dict[Address, Cell]):
        for address, cell in changes.items():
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

    def edit_data(self, changes: dict[Address, Cell], focus: Address):
        before, after = {}, {}
        for address, cell in changes.items():
            old = self.cell(address)
            raw = normalized(cell.raw)
            if raw != cell.raw:
                cell = replace(cell, raw=raw)
            if cell != old:
                before[address], after[address] = old, cell
        if after:
            self._write_cells(after)
            self.undo_stack.append((focus, before, after))
            if len(self.undo_stack) > 300:
                del self.undo_stack[0]
            self.redo_stack.clear()

    def undo(self) -> Address | None:
        if self.undo_stack:
            edit = self.undo_stack.pop()
            self.redo_stack.append(edit)
            self._write_cells(edit[1])
            return edit[0]
        return None

    def redo(self) -> Address | None:
        if self.redo_stack:
            edit = self.redo_stack.pop()
            self.undo_stack.append(edit)
            self._write_cells(edit[2])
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
        data = {"format": "supersheet", "version": version,
                "cells": {cell_name(address): value for address, value in sorted(self.cells.items())}}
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
                    props = self.properties.get((row, column), DEFAULT_PROPERTIES)
                    style = props.style()
                    if isinstance(value, float):
                        label, style = props.format_number(value), style + " number"
                    else:
                        label = value.value if isinstance(value, CellError) else value or ""
                    safe = escape(str(label))
                    image = self.images.get((row, column))
                    if image is not None:
                        safe += image.html()
                    output.write(f'<td class="{style}">{safe}</td>' if style else f"<td>{safe}</td>")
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
            or type(data.get("version")) is not int or data["version"] not in (1, 2, 3)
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
    sheet = Sheet(cells, None if backup else path, properties, images)
    if backup:
        sheet.saved = None
        sheet.source = path
    return sheet
