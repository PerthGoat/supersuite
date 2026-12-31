"""Share a range as text while keeping the original sparse cells for SuperSheet."""
from __future__ import annotations

import csv
import os
from io import StringIO

import pyperclip
from prompt_toolkit.clipboard import Clipboard, ClipboardData

from .formulas import Address
from .sheet import EMPTY_CELL, Cell, normalized


class CellBlock(ClipboardData):
    def __init__(self, height: int, width: int, cells: dict[Address, Cell]):
        self.height = height
        self.width = width
        self.cells = cells
        super().__init__(self._text())

    def _text(self) -> str:
        if self.height == self.width == 1:
            return self.cells.get((0, 0), EMPTY_CELL).raw
        output = StringIO(newline="")
        writer = csv.writer(output, delimiter="\t", lineterminator="\n")
        # Whole-column selections can have thousands of empty rows. Don't
        # construct a dense grid of empty cells just to serialize the rectangle.
        populated = {r for r, _ in self.cells}
        blank = "\t" * (self.width-1) + "\n"
        for row in range(self.height):
            if row in populated:
                writer.writerow(self.cells.get((row, c), EMPTY_CELL).raw for c in range(self.width))
            else:
                output.write(blank)
        return output.getvalue()[:-1]


class SheetClipboard(Clipboard):
    """Keep one current item across the grid, formula bar and desktop."""

    def __init__(self, *, system: bool):
        self.system = system
        self.local_only = False
        self.data = ClipboardData()

    def set_data(self, data: ClipboardData) -> None:
        self.data = data
        if self.system:
            try:
                pyperclip.copy(normalized(data.text).replace("\0", "�").replace("\n", os.linesep))
            except (pyperclip.PyperclipException, OSError, UnicodeError):
                # A failed write must not let the old desktop contents replace a cut.
                self.local_only = True
            else:
                self.local_only = False

    def get_data(self) -> ClipboardData:
        if self.system and not self.local_only:
            try:
                text = pyperclip.paste()
            except (pyperclip.PyperclipException, OSError, UnicodeError):
                return self.data
            self.receive(text)
        return self.data

    def receive(self, text: str) -> ClipboardData:
        # Some terminals intercept Ctrl+V and send a bracketed text paste.
        # An echo of our own range must retain formulas, notes, images and gaps.
        text = normalized(text)
        if text != self.data.text.replace("\0", "�"):
            self.data = ClipboardData(text)
        return self.data
