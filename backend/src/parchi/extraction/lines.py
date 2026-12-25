"""What the readers of an OCR'd bill share: printed lines, the money on them, and how several answers are settled."""

from __future__ import annotations

import re
from collections.abc import Hashable
from dataclasses import dataclass
from decimal import Decimal

from .amounts import Amount, find_amounts, fix_ocr_digits


@dataclass
class Line:
    text: str
    confidence: float = 0.9  # mean OCR word confidence, 0..1
    cells: tuple[str, ...] = ()  # the text cut at wide gaps: two columns often share a line
    height: float = 0.0  # of the letters, in pixels; 0 = not known (text from a PDF)


# Words that both the item table and the totals under it need to tell apart.
ITEM_HEADER = re.compile(
    r"\b(?:[ijl1|]?tems?|desc|descriptions?|particulars|medicines?|products?|services?|goods|tests?|investigations?|treatments?"
    r"|fee\s*heads?|heads?|details)\b",
    re.I,
)
QTY_COLUMN = re.compile(r"\b(?:[qo]ty|quantity|nos|nights|hours|units?)\b", re.I)
# The table many bills print under the total: tax by rate or by HSN code. Its "Total" row is not the bill's.
TAX_TABLE = re.compile(
    r"\b(?:gst|tax|sst|vat|hsn(?:\s*/\s*sac)?)\W*(?:summary|break\W*up|analysis|details?|rate|code)\b"
    r"|\btaxable\b.*\b(?:[csi]gst|tax)\b",
    re.I,
)
CASH = re.compile(r"\b(?:cash|tender\w*|paid|payments?|received|card|visa|master\w*|upi|paytm|debit|credit)\b", re.I)
_TOTAL_MISREAD = re.compile(
    r"(?<![A-Za-z])(?:[TJIFYl1|(]?[o0g][tl]a[l1iI2|!\])]|Tata[l1iI|!\]]|Tota|Tote\s?l)(?![A-Za-z])", re.I
)


def letters(text: str) -> int:
    return sum(char.isalpha() for char in text)


def clearly_read(lines: list[Line]) -> float:
    """How much of a picture a look got: the letters it read, each counted as far as it was sure of it."""
    return sum(line.confidence * len(line.text) for line in lines)


def respace(text: str) -> str:
    # "Total1240.00" -> "Total 1240.00" and "22.00SR" -> "22.00 SR"; "AZ771", "6x4" and "1.50kg" stay whole.
    text = re.sub(r"(?<=[A-Za-z])(?=[₹$]|\d[\d,]*\.\d\d(?!\d))|(?<=:)(?=[₹$]?\d)", " ", fix_ocr_digits(text))
    return re.sub(r"(?<=\d\.\d\d)(?=(?:SR|ZRL?|TX|[SZTNABE])\b)", " ", text)  # the letters are a tax code


def label_of(text: str) -> str:
    # "TotalGST" -> "Total GST", so that the words can be told apart; "Totai", "otal", "Tota]" -> "Total".
    return _TOTAL_MISREAD.sub("Total", re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text))


def amounts_in(text: str) -> list[Amount]:
    return find_amounts(respace(text))


def money_in(text: str) -> list[Amount]:
    """The amounts that are clearly money: with paise, a currency sign or "/-"."""
    return [amount for amount in amounts_in(text) if amount.marked and amount.value > 0]


def value_at(lines: list[Line], index: int) -> tuple[Amount | None, float]:
    """The figure a label stands for: the last one on its line, or alone on the next."""
    line = lines[index]
    amounts = [amount for amount in amounts_in(line.text) if amount.value > 0]
    if amounts:
        parted = re.search(r"(?<![\d.,])(\d{1,5}) (\d\d)\W*$", line.text)  # "Total RM 8 60": the point was not read
        if parted and not amounts[-1].marked and largest_price(lines) is not None:
            return find_amounts(f"{parted[1]}.{parted[2]}")[0], line.confidence * 0.8
        return amounts[-1], line.confidence
    specked = re.findall(r"\d[\d,]*\.\d\d(?=\D|\d$|\d\D)", respace(line.text))  # "63.35|", "42.004"
    if specked and (amounts := [amount for amount in find_amounts(specked[-1]) if amount.value > 0]):
        return amounts[-1], line.confidence * 0.8
    if index + 1 < len(lines) and letters(lines[index + 1].text) <= 3:
        following = [amount for amount in amounts_in(lines[index + 1].text) if amount.value > 0]
        if len(following) == 1:
            return following[0], lines[index + 1].confidence
    return None, 0.0


def largest_price(lines: list[Line]) -> Decimal | None:
    """The largest amount on a bill that writes its amounts with two decimals; None on one that doesn't."""
    paise = [a.value for line in lines if not CASH.search(line.text) for a in amounts_in(line.text) if a.has_decimals]
    return max(paise) if len(paise) >= 3 else None


class Candidates(dict[Hashable, tuple[float, float]]):
    """What one reading offers for a field: value -> (points, confidence)."""

    def offer(self, value: Hashable, points: float, confidence: float) -> None:
        if value not in self or points > self[value][0]:
            self[value] = (points, confidence)

    def best(self) -> Hashable:
        return max(self, key=lambda value: self[value][0])


def pool(readings: list[Candidates]) -> Candidates:
    """The points of all readings added up, with the best confidence each value was read at."""
    pooled = Candidates()
    for candidates in readings:
        for value, (points, confidence) in candidates.items():
            had = pooled.get(value, (0.0, 0.0))
            pooled[value] = (had[0] + max(points, 0.1), max(had[1], confidence))
    return pooled


@dataclass
class Settled:
    value: Hashable | None = None
    confidence: float = 0.0
    answers: tuple[Hashable, ...] = ()  # what each reading would have said on its own


def settle(readings: list[Candidates], winner: Hashable | None = None) -> Settled:
    """One answer from all readings: the most points win.

    How sure to be was measured on 626 scanned receipts: two readings that agree are right 98 times in 100
    even where the words were hard to read, two that differ about half the time.
    """
    pooled = pool(readings)
    if winner is None:
        if not pooled:
            return Settled()
        winner = pooled.best()
    answers = [candidates.best() for candidates in readings if candidates]
    confidence = pooled.get(winner, (0.0, 0.5))[1]
    if any(answer != winner for answer in answers):
        confidence /= 2
    elif len(answers) > 1:
        confidence = 1 - (1 - confidence) / 4  # read twice, the same both times
    return Settled(winner, round(confidence, 4), tuple(dict.fromkeys(answers)))


def nearest(value: Decimal, figures: set[Decimal]) -> Decimal:
    """How far the closest of ``figures`` is from ``value``."""
    return min((abs(value - figure) for figure in figures), default=Decimal("Infinity"))
