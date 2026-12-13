"""Evaluate arithmetic, cell references, and aggregates without executing code."""
from __future__ import annotations

import math
import re
from collections.abc import Callable, Collection, Iterable, Iterator
from enum import Enum

ROWS, COLUMNS = 10_000, 256
Address = tuple[int, int]
Bounds = tuple[int, int, int, int]
Scalar = float | str | None
NUMBER = r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?"
NUMERIC = re.compile(r"[+-]?" + NUMBER)
TOKEN = re.compile(NUMBER + r"|[A-Za-z]+[0-9]*|\S")
REFERENCE = re.compile(r"([A-Za-z]{1,2})([1-9][0-9]{0,4})")
PRECEDENCE = {"+": 1, "-": 1, "*": 2, "/": 2}
FUNCTIONS = {"SUM", "AVERAGE", "MIN", "MAX", "COUNT"}


class CellError(Enum):
    SYNTAX = "#ERROR!"
    REFERENCE = "#REF!"
    TYPE = "#VALUE!"
    DIVISION = "#DIV/0!"
    CYCLE = "#CYCLE!"
    NUMBER = "#NUM!"
    LIMIT = "#LIMIT!"


class FormulaError(ValueError):
    def __init__(self, code: CellError):
        super().__init__(code.value)
        self.code = code


def column_name(column: int) -> str:
    if column < 26:
        return chr(65 + column)
    first, second = divmod(column-26, 26)
    return chr(65 + first) + chr(65 + second)


def cell_name(address: Address) -> str:
    row, column = address
    return f"{column_name(column)}{row+1}"


def range_name(bounds: Bounds) -> str:
    top, left, bottom, right = bounds
    if top == 0 and bottom == ROWS-1:
        return f"{column_name(left)}:{column_name(right)}"
    if left == 0 and right == COLUMNS-1:
        return f"{top+1}:{bottom+1}"
    start, end = cell_name((top, left)), cell_name((bottom, right))
    return start if start == end else f"{start}:{end}"


def parse_address(text: str) -> Address:
    match = REFERENCE.fullmatch(text.strip())
    if match:
        letters, digits = match.groups()
        column = 0
        for letter in letters.upper():
            column = column*26 + ord(letter) - 64
        row = int(digits)
        if row <= ROWS and column <= COLUMNS:
            return row-1, column-1
    raise FormulaError(CellError.REFERENCE)


def parse_range(first: str, last: str) -> Bounds:
    if first.isalpha() and last.isalpha():
        left, right = sorted((parse_address(first + "1")[1], parse_address(last + "1")[1]))
        return 0, left, ROWS-1, right
    if first.isdecimal() and last.isdecimal():
        top, bottom = sorted((parse_address("A" + first)[0], parse_address("A" + last)[0]))
        return top, 0, bottom, COLUMNS-1
    row, column = parse_address(first)
    end_row, end_column = parse_address(last)
    top, bottom = sorted((row, end_row))
    left, right = sorted((column, end_column))
    return top, left, bottom, right


def finite(number: float) -> float:
    if not math.isfinite(number):
        raise FormulaError(CellError.NUMBER)
    return number


def numeric(value: Scalar) -> float:
    if isinstance(value, str):
        raise FormulaError(CellError.TYPE)
    return value or 0.0


class Formula:
    def __init__(self, text: str, resolve: Callable[[Address], Scalar], populated: Collection[Address] | None = None):
        self.tokens = TOKEN.findall(text)
        self.index = 0
        self.resolve = resolve
        self.populated = populated

    def peek(self, offset: int = 0) -> str:
        index = self.index + offset
        return self.tokens[index] if index < len(self.tokens) else ""

    def take(self) -> str:
        token = self.peek()
        self.index += 1
        return token

    def expect(self, token: str):
        if self.take() != token:
            raise FormulaError(CellError.SYNTAX)

    def calculate(self) -> Scalar:
        value = self.expression()
        if self.peek():
            raise FormulaError(CellError.SYNTAX)
        return value

    def expression(self, minimum: int = 1) -> Scalar:
        token = self.take()
        if token in ("-", "+"):
            value = numeric(self.expression(3))
            if token == "-":
                value = -value
        elif token == "(":
            value = self.expression()
            self.expect(")")
        elif NUMERIC.fullmatch(token):
            value = finite(float(token))
        elif token.upper() in FUNCTIONS:
            value = self.aggregate(token.upper())
        elif token and token[0].isascii() and token[0].isalpha():
            value = self.resolve(parse_address(token))
        else:
            raise FormulaError(CellError.SYNTAX)

        while (precedence := PRECEDENCE.get(self.peek(), 0)) >= minimum:
            operator = self.take()
            left, right = numeric(value), numeric(self.expression(precedence+1))
            if operator == "+":
                value = left + right
            elif operator == "-":
                value = left - right
            elif operator == "*":
                value = left * right
            else:
                if not right:
                    raise FormulaError(CellError.DIVISION)
                value = left / right
            finite(value)
        return value

    def arguments(self) -> Iterator[Scalar]:
        self.expect("(")
        while True:
            if self.peek(1) == ":":
                first = self.take()
                self.expect(":")
                top, left, bottom, right = parse_range(first, self.take())
                area = (bottom-top+1)*(right-left+1)
                addresses: Iterable[Address]
                if self.populated is not None and area > 4*len(self.populated):
                    # Aggregates ignore blanks. Keep row-major order for sums and errors.
                    addresses = sorted((r, c) for r, c in self.populated if top <= r <= bottom and left <= c <= right)
                else:
                    addresses = ((r, c) for r in range(top, bottom+1) for c in range(left, right+1))
                yield from map(self.resolve, addresses)
            else:
                yield self.expression()
            separator = self.take()
            if separator == ")":
                return
            if separator != ",":
                raise FormulaError(CellError.SYNTAX)

    def aggregate(self, name: str) -> float:
        total, count = 0.0, 0
        smallest = largest = 0.0
        for value in self.arguments():
            if isinstance(value, float):
                total += value
                smallest = min(smallest, value) if count else value
                largest = max(largest, value) if count else value
                count += 1
        if name == "COUNT":
            return float(count)
        if name == "MIN":
            return smallest
        if name == "MAX":
            return largest
        if name == "AVERAGE":
            if not count:
                raise FormulaError(CellError.DIVISION)
            return finite(total/count)
        return finite(total)
