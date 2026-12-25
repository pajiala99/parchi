"""Words at their places on the page, put together into printed lines.

Tesseract groups its words into lines itself; the text layer of a digital PDF does
not: accounting programs write all the labels first and then all the figures.
"""

from __future__ import annotations

import csv
import io
from collections import OrderedDict
from dataclasses import dataclass
from itertools import pairwise
from statistics import median
from typing import Any

from ..extraction.lines import Line

COLUMN_GAP = 3.0  # letters; a space between words is about one
PDF_CONFIDENCE = 0.99  # the text itself is in the file, nothing has to be recognised
MAX_PDF_CHARS = 20_000  # far more than a bill's first page holds


@dataclass
class _Word:
    text: str
    confidence: float
    left: float
    right: float
    height: float
    middle: float = 0.0  # how high up the page; only needed where the lines are not known


def _line(words: list[_Word]) -> Line:
    """One printed line: its text, its columns (cut where the gap is several letters wide) and its size."""
    letter = sum(word.right - word.left for word in words) / sum(len(word.text) for word in words)
    cells = [[words[0].text]]
    for previous, word in pairwise(words):
        if word.left - previous.right > COLUMN_GAP * letter:
            cells.append([])
        cells[-1].append(word.text)
    return Line(
        text=" ".join(word.text for word in words),
        confidence=round(sum(word.confidence for word in words) / len(words), 4),
        cells=tuple(" ".join(cell) for cell in cells),
        height=median(word.height for word in words),
    )


def lines_from_tsv(tsv: str) -> list[Line]:
    """Group Tesseract's word-level TSV into lines with a mean confidence."""
    grouped: OrderedDict[tuple[str, ...], list[_Word]] = OrderedDict()
    for row in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
        text = (row.get("text") or "").strip()
        if row.get("level") != "5" or not text:
            continue
        key = (row["page_num"], row["block_num"], row["par_num"], row["line_num"])
        try:
            confidence = max(0.0, float(row.get("conf") or 0)) / 100.0
        except ValueError:
            confidence = 0.0
        left = int(row["left"])
        grouped.setdefault(key, []).append(_Word(text, confidence, left, left + int(row["width"]), int(row["height"])))
    return [_line(words) for words in grouped.values()]


def lines_from_pdf(page: Any) -> list[Line]:
    """The text layer of a digital PDF page (pypdfium2), line by line from the top."""
    textpage = page.get_textpage()
    if page.get_rotation():  # the places are those of the page before it was turned
        return [Line(row, PDF_CONFIDENCE) for row in textpage.get_text_range().splitlines() if row.strip()]
    words: list[_Word] = []
    joined = False
    for index in range(min(textpage.count_chars(), MAX_PDF_CHARS)):
        char = textpage.get_text_range(index, 1).strip()
        if not char:
            joined = False
            continue
        left, bottom, right, top = textpage.get_charbox(index, loose=True)
        height, middle = top - bottom, (top + bottom) / 2
        last = words[-1] if words else None
        if joined and last and abs(middle - last.middle) < 0.3 * height and abs(left - last.right) < 0.2 * height:
            last.text += char
            last.right = max(last.right, right)
        else:
            words.append(_Word(char, PDF_CONFIDENCE, left, right, height, middle))
        joined = True
    lines: list[list[_Word]] = []
    for word in sorted(words, key=lambda word: -word.middle):
        if not lines or lines[-1][0].middle - word.middle > 0.4 * min(word.height, lines[-1][0].height):
            lines.append([])
        lines[-1].append(word)
    return [_line(sorted(line, key=lambda word: word.left)) for line in lines]
