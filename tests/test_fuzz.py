"""Reproducible randomized checks for editing, layout, and native files."""
import json
import random
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

from prompt_toolkit.input import DummyInput
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.utils import get_cwidth

from supersheet.app import SuperSheet
from supersheet.formulas import CellError, Formula, FormulaError, Scalar, cell_name
from supersheet.grid import fit
from supersheet.sheet import Cell, CellProperties, Sheet, load_sheet
from superslide.deck import Slide, load_deck, save_deck
from superslide.presentation import wrap_cells
from superwrite.formats import load_document
from superwrite.model import Paragraph, RichDocument, TextStyle
from superwrite.objects import BORDERS, FLOWS, PALETTE, RASTER_COLUMNS, DocumentObject, compose, nearest_color
from terminal_ui import clip_cells, literal_pattern


class SeededFuzzTests(unittest.TestCase):
    def test_bulk_replacement_matches_reverse_edits_in_rich_documents(self):
        rng = random.Random(41237)
        for case in range(300):
            text = "".join(rng.choices("abAB   é漢\n\t", k=rng.randrange(1, 150)))
            start = rng.randrange(len(text))
            query = text[start:start+rng.randint(1, 4)]
            replacement = rng.choice(("", "ab", "x\n", "\r\nZ", "漢\\1", query))
            case_sensitive, whole = rng.choice((True, False)), rng.choice((True, False))
            doc = RichDocument(text)
            doc.styles = [TextStyle(bold=bool(i % 2), size=10+i%20) for i in range(len(text))]
            doc.paragraphs = [Paragraph(indent=i%20) for i in range(len(doc.paragraphs))]
            doc.bookmarks = {str(i): i for i in range(len(text)+1)}
            doc.objects = [DocumentObject(anchor=i) for i in (0, start, start+len(query), len(text))]
            doc.cursor = start
            expected = doc.clone()
            matches = list(literal_pattern(query, case_sensitive, whole).finditer(text))
            for match in reversed(matches):
                expected.replace(*match.span(), replacement, record=False)
            before = doc.state()
            with self.subTest(case=case, query=query, replacement=replacement):
                self.assertEqual(doc.replace_all(query, replacement, case_sensitive, whole), len(matches))
                self.assertEqual((doc.state(), doc.cursor), (expected.state(), expected.cursor))
                self.assertEqual(doc.undo(), bool(matches))
                self.assertEqual((doc.state(), doc.cursor), (before, start))
                self.assertFalse(doc.undo())

    def test_mutated_native_sheet_and_slide_data_is_rejected(self):
        rng = random.Random(51144)
        with tempfile.TemporaryDirectory() as directory:
            sheet_path = Path(directory) / "mutated.ssheet"
            slide_path = Path(directory) / "mutated.sslide"
            for case in range(100):
                invalid = rng.choice(({}, [], None, 42, False, 1.5))
                field = rng.choice(("cells", "properties", "images"))
                sheet = {"format": "supersheet", "version": 3, "cells": {}}
                if field == "cells":
                    sheet[field] = {"A1": invalid}
                elif field == "properties":
                    sheet[field] = {"A1": {"note": invalid}}
                else:
                    sheet[field] = {"A1": {"data": invalid, "width": 5, "height": 3, "alt": ""}}
                sheet_path.write_text(json.dumps(sheet), encoding="utf-8")
                with self.subTest(case=case, field=field), self.assertRaises(ValueError):
                    load_sheet(sheet_path)
                field = rng.choice(("title", "body", "image", "image_alt", "notes"))
                slide = {"title": "T", "body": "B", field: invalid}
                deck = {"format": "superslide", "version": 3, "slides": [slide]}
                slide_path.write_text(json.dumps(deck), encoding="utf-8")
                with self.subTest(case=case, field=field), self.assertRaises(ValueError):
                    load_deck(slide_path)

    def test_palette_matching_matches_exhaustive_search(self):
        rng = random.Random(7239)
        for rgb in [(value, value, value) for value in range(256)] + [
            tuple(rng.randrange(256) for _ in range(3)) for _ in range(2000)
        ]:
            r, g, b = rgb
            expected = min(PALETTE, key=lambda c: (r-c[0])**2 + (g-c[1])**2 + (b-c[2])**2)
            with self.subTest(rgb=rgb):
                self.assertEqual(nearest_color(r, g, b), expected)

    def test_table_width_iterator_matches_individual_rows(self):
        rng = random.Random(896)
        for case in range(100):
            lines = ["\t".join("x"*rng.randrange(10) for _ in range(rng.randrange(1, 7)))
                     for _ in range(rng.randrange(1, 35))]
            doc = RichDocument("\n".join(lines))
            for row in range(len(lines)):
                if rng.choice((True, True, False)):
                    doc.paragraphs[row] = Paragraph(kind="table")
            expected = [doc.table_widths(row) for row, para in enumerate(doc.paragraphs) if para.kind == "table"]
            with self.subTest(case=case):
                self.assertEqual(list(doc.iter_table_widths(lines)), expected)

    def test_slide_round_trips_and_wrapping_preserve_unicode(self):
        rng = random.Random(50927)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fuzz.sslide"
            for case in range(100):
                title = "".join(rng.choices(" abcé港😀e\u0301", k=rng.randrange(80)))
                body = "".join(rng.choices(" abcé港😀e\u0301\t\n", k=rng.randrange(200)))
                width = rng.randrange(2, 60)
                with self.subTest(case=case, width=width):
                    deck = [Slide(title, body, image_alt=rng.choice(("", "Map of the harbor")))]
                    save_deck(path, deck)
                    self.assertEqual(load_deck(path), deck)
                    for line in body.expandtabs(4).split("\n"):
                        wrapped = list(wrap_cells(line, width))
                        self.assertEqual("".join(wrapped), line)
                        self.assertTrue(all(get_cwidth(part) <= width for part in wrapped))

    def test_terminal_clipping_respects_cell_width(self):
        rng = random.Random(5561)
        for case in range(200):
            text = "".join(rng.choices(" abcé港😀\u0301", k=rng.randrange(55)))
            width = rng.randrange(20)
            with self.subTest(case=case, width=width):
                clipped = clip_cells(text, width)
                self.assertLessEqual(get_cwidth(clipped), width)
                self.assertEqual(get_cwidth(fit(text, width, right=True)), width)
                if width and get_cwidth(text) <= width:
                    self.assertEqual(clipped, text)
                elif width:
                    self.assertTrue(clipped.endswith("…"))

    def test_sparse_aggregate_ranges_match_full_range_evaluation(self):
        rng = random.Random(84021)
        output = (0, 16)
        for case in range(100):
            values = ("0", "20", "-5.25", "text", "'2", "=1+1", "=1/0", "=A1", "1e308", "")
            sheet = Sheet({(rng.randrange(48), rng.randrange(16)): rng.choice(values)
                           for _ in range(rng.randrange(35))})
            corners = [(rng.randrange(14), rng.randrange(5)), (rng.randrange(30, 49), rng.randrange(13, 16))]
            rng.shuffle(corners)
            first, last = map(cell_name, corners)
            aggregate = rng.choice(("SUM", "AVERAGE", "MIN", "MAX", "COUNT"))
            expression = f"{aggregate}({first}:{last}, {rng.randrange(-4, 5)})"

            def resolve(address: tuple[int, int]) -> Scalar:
                value = sheet.value(address)
                if isinstance(value, CellError):
                    raise FormulaError(value)
                return value

            try:
                expected = Formula(expression, resolve).calculate()
            except FormulaError as exc:
                expected = exc.code
            with self.subTest(case=case, expression=expression):
                sheet.edit(output, "=" + expression)
                self.assertEqual(sheet.value(output), expected)

    def test_edits_round_trip_through_history_and_native_format(self):
        for seed in range(16):
            rng = random.Random(seed)
            doc = RichDocument("First line\nSecond line")
            doc.bookmarks["mark"] = 11
            doc.add_object(DocumentObject(anchor=11))
            for step in range(40):
                with self.subTest(seed=seed, step=step):
                    start, end = sorted(rng.randrange(len(doc.text)+1) for _ in range(2))
                    value = "".join(rng.choices(" aaé漢😀\t\n\r\f", k=rng.randrange(16)))
                    normalized = value.replace("\r\n", "\n").replace("\r", "\n")
                    before, cursor = doc.state(), doc.cursor
                    old_anchor = doc.objects[0].anchor
                    style = TextStyle(bold=rng.choice((True, False)), size=rng.randint(6, 72))
                    expected = doc.text[:start] + normalized + doc.text[end:]
                    expected_styles = doc.styles[:start] + [style]*len(normalized) + doc.styles[end:]
                    anchor = old_anchor
                    if start <= old_anchor < end:
                        anchor = start
                    elif old_anchor >= end:
                        anchor += len(normalized)-(end-start)
                    doc.replace(start, end, value, style)
                    self.assertEqual(doc.text, expected)
                    self.assertEqual(doc.styles, expected_styles)
                    self.assertEqual(len(doc.paragraphs), doc.text.count("\n")+1)
                    self.assertEqual(doc.bookmarks["mark"], anchor)
                    self.assertEqual(doc.objects[0].anchor, anchor)
                    after = doc.state()
                    self.assertEqual(RichDocument.from_dict(doc.to_dict()).state(), after)
                    self.assertTrue(doc.undo())
                    self.assertEqual((doc.state(), doc.cursor), (before, cursor))
                    self.assertTrue(doc.redo())
                    self.assertEqual((doc.state(), doc.cursor), (after, start+len(normalized)))

    def test_history_restores_uniform_and_mixed_formatting_in_both_directions(self):
        for seed in range(20):
            rng = random.Random(seed)
            doc = RichDocument("Unformatted\nbody")
            states = [(doc.state(), doc.cursor)]
            for _ in range(40):
                start, end = sorted(rng.randrange(len(doc.text)+1) for _ in range(2))
                style = TextStyle(size=rng.choice((12, 24)), bold=rng.choice((True, False)))
                if start != end and rng.choice((True, False)):
                    doc.format_text(start, end, size=style.size, bold=style.bold)
                else:
                    doc.replace(start, end, rng.choice(("", "\n", "Aé", "🙂", "word")), style)
                states.append((doc.state(), doc.cursor))
            with self.subTest(seed=seed):
                for expected in reversed(states[:-1]):
                    self.assertTrue(doc.undo())
                    self.assertEqual((doc.state(), doc.cursor), expected)
                self.assertFalse(doc.undo())
                self.assertFalse(doc.dirty)
                for expected in states[1:]:
                    self.assertTrue(doc.redo())
                    self.assertEqual((doc.state(), doc.cursor), expected)
                self.assertFalse(doc.redo())

    def test_sparse_clipboard_matches_dense_reference_with_overlaps_and_undo(self):
        rng = random.Random(26711)
        with tempfile.TemporaryDirectory() as folder:
            editor = SuperSheet(config_dir=Path(folder), input=DummyInput(), output=DummyOutput())
            for case in range(150):
                sheet = Sheet()
                editor.replace_sheet(sheet)
                data = {(rng.randrange(12), rng.randrange(12)):
                        Cell(rng.choice(("", "3", "text", "=A1+2")),
                             CellProperties(bold=rng.choice((True, False)), note=rng.choice(("", "a note"))))
                        for _ in range(rng.randrange(60))}
                sheet.edit_data(data, (0, 0))
                before = sheet.snapshot()
                top, left = rng.randrange(8), rng.randrange(8)
                height, width = rng.randrange(1, 7), rng.randrange(1, 7)
                to_row, to_col = rng.randrange(10), rng.randrange(10)
                editor.select((top, left))
                editor.select((top+height-1, left+width-1), extend=True)
                dense = [[sheet.cell((r, c)) for c in range(left, left+width)] for r in range(top, top+height)]
                cut = bool(rng.randrange(2))
                editor.copy(cut)
                clipboard = editor.clipboard
                assert clipboard is not None

                expected = Sheet(before[0], properties=before[1])
                if cut:
                    expected.edit_data({(top+r, left+c): Cell() for r in range(height) for c in range(width)}, (0, 0))
                after_copy = expected.snapshot()
                expected.edit_data({(to_row+r, to_col+c): cell for r, row in enumerate(dense)
                                    for c, cell in enumerate(row)}, (to_row, to_col))
                editor.select((to_row, to_col))
                editor.paste(clipboard)
                with self.subTest(case=case, cut=cut):
                    self.assertEqual(sheet.snapshot(), expected.snapshot())
                    self.assertEqual(len(clipboard.cells), sum(cell != Cell() for row in dense for cell in row))
                    if expected.snapshot() != after_copy:
                        self.assertEqual(sheet.undo(), (to_row, to_col))
                        self.assertEqual(sheet.snapshot(), after_copy)
                        self.assertEqual(sheet.redo(), (to_row, to_col))
                        self.assertEqual(sheet.snapshot(), expected.snapshot())

    def test_composition_with_random_text_styles_and_objects(self):
        for seed in range(100):
            with self.subTest(seed=seed):
                rng = random.Random(seed)
                text = "\n".join("".join(rng.choices("abc  é漢😀\t\f", k=rng.randrange(100)))
                                 for _ in range(rng.randint(1, 5)))
                doc = RichDocument(text)
                offset = 0
                for line in text.split("\n"):
                    doc.format_paragraph(offset, offset, record=False,
                                         align=rng.choice(("left", "right", "center", "justify")),
                                         kind=rng.choice(("body", "numbered", "bullet", "table")),
                                         spacing=rng.choice((1, 2)), indent=rng.randrange(12))
                    offset += len(line)+1
                for _ in range(rng.randint(1, 4)):
                    doc.add_object(DocumentObject(anchor=rng.randrange(len(text)+1), text="Floating box",
                                                   x=rng.randrange(64), y=rng.randrange(8),
                                                   width=rng.randint(4, 64), height=rng.randint(3, 9),
                                                   flow=rng.choice(FLOWS), border=rng.choice(BORDERS)))
                layout = compose(doc, track_text=True)
                self.assertEqual(layout.lines, compose(doc).lines)
                self.assertEqual(len(layout.cursor_positions), len(text)+1)
                self.assertEqual(len(layout.row_lines), len(doc.paragraphs))
                self.assertEqual(layout.cursor_positions, sorted(layout.cursor_positions))
                for _ in range(15):
                    y, x = rng.randrange(len(layout.lines)), rng.randrange(len(layout.lines[0]))
                    self.assertIn(layout.source_at(x, y), range(len(text)+1))

    def test_raster_rows_and_hit_testing_with_mixed_font_sizes(self):
        for seed in range(60):
            rng = random.Random(seed)
            text = "".join(rng.choices("abc é漢😀\t\n\f", k=rng.randrange(100)))
            doc = RichDocument(text)
            for _ in range(6):
                start, end = sorted(rng.randrange(len(text)+1) for _ in range(2))
                doc.format_text(start, end, record=False, size=rng.randint(6, 72), bold=rng.choice((True, False)),
                                font=rng.choice(("Courier New", "Arial", "Uninstalled Font")))
            for row in range(len(doc.paragraphs)):
                doc.paragraphs[row] = Paragraph(align=rng.choice(("left", "center", "right", "justify")),
                                                kind=rng.choice(("body", "numbered", "table")))
            doc.add_object(DocumentObject(flow=rng.choice(FLOWS), width=rng.randint(6, 45)))
            with self.subTest(seed=seed):
                self.assertEqual(list(doc.iter_prefixes()), [doc.prefix(row) for row in range(len(doc.paragraphs))])
                layout = compose(doc, track_text=True, raster=True)
                self.assertEqual(len(layout.cursor_positions), len(text)+1)
                width = (doc.page.width-doc.page.left-doc.page.right)*RASTER_COLUMNS
                for y, runs in layout.raster_rows.items():
                    previous_end = 0
                    self.assertIn(y, range(len(layout.lines)))
                    for column, value, _ in runs:
                        self.assertGreaterEqual(column, previous_end)
                        previous_end = column+len(value)
                        self.assertLessEqual(previous_end, width)
                    for first, last, source in layout.source_spans.get(y, ()):
                        self.assertIn(source, range(len(text)))
                        self.assertEqual(layout.source_cell(first, y), source)
                        self.assertEqual(layout.source_cell(last-1, y), source)

    def test_reader_rejects_random_invalid_field_types(self):
        rng = random.Random(18231)
        fields = (
            ("version",), ("runs", 0, "start"), ("runs", 0, "end"),
            ("runs", 0, "style", "size"), ("runs", 0, "style", "bold"),
            ("paragraphs", 0, "spacing"), ("paragraphs", 0, "indent"),
            ("paragraphs", 0, "kind"), ("page", "width"), ("objects", 0, "anchor"),
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mutated.twp"
            doc = RichDocument("Sample")
            doc.add_object(DocumentObject())
            for iteration in range(120):
                field = rng.choice(fields)
                # False can be valid for a bold flag, but never for an integer.
                bad_values = [None, [], {}, "invalid", 0.5, -100]
                if field[-1] != "bold":
                    bad_values += [True, False]
                value = rng.choice(bad_values)
                with self.subTest(iteration=iteration, field=field, value=value):
                    data = doc.to_dict()
                    parent: Any = data
                    for key in field[:-1]:
                        parent = parent[key]
                    parent[field[-1]] = value
                    path.write_text(json.dumps(data), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_document(path)


class SparseSortFuzzTests(unittest.IsolatedAsyncioTestCase):
    async def test_sort_matches_dense_permutation_and_undo(self):
        rng = random.Random(672)
        with tempfile.TemporaryDirectory() as folder:
            editor = SuperSheet(config_dir=Path(folder), input=DummyInput(), output=DummyOutput())
            for case in range(80):
                height, width = rng.randint(2, 25), rng.randint(1, 12)
                data = {(rng.randrange(height+2), rng.randrange(width+2)):
                        Cell(str(rng.randrange(6)), CellProperties(note="note"))
                        for _ in range(height*2)}
                data[1, 1] = Cell("", CellProperties(italic=True))
                sheet = Sheet()
                sheet.edit_data(data, (0, 0))
                editor.replace_sheet(sheet)
                editor.select((height, width))
                editor.select((1, 1), extend=True)
                descending = rng.choice((False, True))
                editor.dialogs.choose = AsyncMock(return_value="desc" if descending else "asc")
                expected = dict(data)
                order = sorted(range(1, height+1), key=lambda row: (
                    not sheet.raw((row, 1)), int(sheet.raw((row, 1)) or 0)*(-1 if descending else 1)))
                for target, source in enumerate(order, 1):
                    for col in range(1, width+1):
                        expected[target, col] = sheet.cell((source, col))
                before = sheet.snapshot()
                await editor.sort_rows()
                with self.subTest(case=case):
                    self.assertEqual({addr: sheet.cell(addr) for addr in sheet.occupied()},
                                     {addr: cell for addr, cell in expected.items() if cell != Cell()})
                    if before != sheet.snapshot():
                        self.assertEqual(sheet.undo(), (1, 1))
                        self.assertEqual(sheet.snapshot(), before)
