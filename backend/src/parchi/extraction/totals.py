"""Sub total, tax and the total: which of a bill's many figures is the one to pay.

Labels alone don't settle it. Bills print "Total Qty", a total before "Round Off",
another in the tax table, and OCR misreads digits. So the bill's own arithmetic
has a say: a total is believed when it equals sub total + tax, the items added up,
or the money given less the change.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

from .amounts import Amount
from .lines import (
    CASH,
    ITEM_HEADER,
    QTY_COLUMN,
    TAX_TABLE,
    Candidates,
    Line,
    Settled,
    amounts_in,
    label_of,
    largest_price,
    money_in,
    nearest,
    pool,
    settle,
    value_at,
)
from .model import LineItem

EXACT = Decimal("0.02")
ROUND_OFF = Decimal("0.50")  # "Round Off" takes a bill to the nearest rupee
COIN = Decimal("0.05")  # and other currencies to their smallest coin

TOTAL_RULES = [
    (re.compile(r"\b(?:grand|rounded)\s*total\b|\btotal\b.{0,12}\b(?:round(?:ed|ing)|after\s*adj)", re.I), 10.0),
    (re.compile(r"\bnett?\s*(?:payable|amount|amt|total)\b|\b(?:amount|amt|total)\s*payable\b", re.I), 9.0),
    (
        re.compile(
            r"\btotal\b.*\binc|\btotal\s*(?:sales|(?:amount|amt|paid|fees?|bill|due|received)\b)"
            r"|\b(?:bill|invoice)\s*(?:total|amount|amt|value)\b",
            re.I,
        ),
        8.0,
    ),
    (re.compile(r"\b(?:balance|amount|amt)\s*due\b", re.I), 7.0),
    (re.compile(r"\btotal\b", re.I), 5.0),
    (re.compile(r"\b(?:amount|amt)\s*(?:paid|received)\b|\bpaid\s*(?:amount|amt)\b", re.I), 4.0),
    (re.compile(r"^\W*(?:amount|amt)\b|^\W*(?:pay|due|nett?)\W*(?:rs\.?|rm|inr)?\W*\d", re.I), 3.0),
]
PLAIN_TOTAL = 5.0
_NOT_TOTAL = re.compile(
    r"\bsub\s*[-.]?\s*total|\btotal\s*(?:no\.?\s*of\s*)?(?:qty|quantity|items?|pcs|pieces|units?|discount|disc|savings?"
    r"|tax|gst|cgst|sgst|igst|vat|sst|cess|rounding|includ(?:es|ed)|points)\b|\b(?:tax|gst|vat|qty|parts|labou?r)\s*total\b"
    r"|\bincluded\s*in\b|\bexcl|\btaxable\b|\bbefore\s*(?:tax|gst)\b|\bafter\s*(?:the\s*)?due\b|\blate\b|\bchange\b"
    r"|\bdiscount\b|\bsaved?\b|\bsavings?\b|\badvance\b|\bprevious\b|\barrears\b|\bsupplies\b|\baccepted\b|\btendered\b"
    r"|\bin\s+words\b|\brupees\b.*\bonly\b",
    re.I,
)
SUBTOTAL = re.compile(
    r"\bsub\s*[-.]?\s*total\b|\btaxable\s*(?:value|amount|amt)\b|\bgross(?:\s*(?:amount|amt|total))?\b"
    r"|\btotal\b(?!.*\bsupplies).*\bexcl|\bbase\s*(?:price|amount)\b",
    re.I,
)
TAX_TOTAL = re.compile(r"\btotal\s*(?:tax|gst|vat)\b|\b(?:tax|gst)\s*total\b", re.I)
_HALVES = {"cgst": "central", "sgst": "state", "utgst": "state"}
TAX_PART = re.compile(r"\b(?P<kind>cgst|sgst|utgst|igst|vat|cess)\d{0,2}(?:\.\d+)?\b", re.I)  # "IGST18 (18%)" too
_TAX_PLAIN = re.compile(r"\b(?:gst|tax(?:es)?|sst)\b", re.I)
_NOT_TAX = re.compile(
    r"\btaxable\b|\btax\s*invoice\b|\b(?:gst|tax)\s*(?:no|id|in|reg\w*|summary|code)\b|\bincl|\bexcl|\bbefore\b|\btotal\b",
    re.I,
)
_ROUNDING = re.compile(r"\bround", re.I)
_ROUNDED_BY = re.compile(r"(?<!\d)[0oOJ]?[.,]\s?(\d\d)\D*$")  # "-0.02", "RM -.02", "0,04"
_CHANGE = re.compile(r"\bchange\b|\bbalance\s*return", re.I)
# Between the sub total and the total: added (+1) or taken off (-1). The names are the ones Textract's path uses.
EXTRAS = [
    ("Discount", -1, re.compile(r"\bdisc(?:ount)?\b", re.I)),
    (
        "Service charge",
        1,
        re.compile(r"\b(?:serv(?:ice|\.)?|sv[cr]|delivery|packing|convenience)\s*(?:charge|chg|fee)", re.I),
    ),
]
EXTRA_SIGN = {name: sign for name, sign, _ in EXTRAS}


def _with_point(amount: Amount, largest: Decimal | None, *, tax: bool = False) -> Decimal:
    """ "3045" on a bill of 13.05 and 16.05 is 30.45 with its point not read; "1240" next to 640.00 is 1240."""
    value = amount.value
    if largest is None or amount.marked or value < 100 or value != value.to_integral_value():
        return value
    lost = value > largest if tax else value / 100 >= largest * Decimal("0.8")
    return value / 100 if lost else value


def subtotal_of(lines: list[Line]) -> Decimal | None:
    largest = largest_price(lines)
    for index, line in enumerate(lines):
        if SUBTOTAL.search(label_of(line.text)) and not TAX_TABLE.search(line.text):
            amount, _ = value_at(lines, index)
            if amount is not None:
                return _with_point(amount, largest)
    return None


def extras_of(lines: list[Line]) -> list[tuple[str, Decimal]]:
    """A discount or a service charge: the last figure of the last line that names it."""
    found = {}
    for line in lines:
        for name, _, pattern in EXTRAS:
            if pattern.search(line.text) and (amounts := money_in(line.text)):
                found[name] = amounts[-1].value
    return list(found.items())


def taxes_of(lines: list[Line]) -> Candidates:
    taxes = Candidates()
    largest = largest_price(lines)
    for index, line in enumerate(lines):
        label = label_of(line.text)
        if TAX_TOTAL.search(label) and not re.search(r"\b(?:in|ex)cl", label, re.I):
            amount, confidence = value_at(lines, index)
            if amount is not None and (amount.marked or largest is None or amount.value >= 100):
                taxes.offer(_with_point(amount, largest, tax=True), 4.0, min(confidence, 0.95))
                return taxes
    parts: dict[tuple[str, Decimal], float] = {}
    halves: set[str] = set()  # of the state and the central half of GST: which ones were read
    for line in lines:
        if TAX_TABLE.search(line.text):
            continue
        labels = list(TAX_PART.finditer(line.text))
        together = len({label.group("kind").lower() for label in labels}) > 1  # "CGST+SGST 5% 51.98"
        for label, end in zip(labels, [m.start() for m in labels[1:]] + [len(line.text)], strict=False):
            # A label's figure stands between it and the next label: "CGST 55.74 SGST 55.74".
            amounts = amounts_in(line.text[label.end() : end])
            if 1 <= len(amounts) <= 2:
                kind = label.group("kind").lower()
                parts[(kind, amounts[-1].value)] = line.confidence
                halves |= {"central", "state"} if together or kind not in _HALVES else {_HALVES[kind]}
    if parts:
        tax, sure = sum((amount for _, amount in parts), Decimal("0")), min(min(parts.values()), 0.95) * 0.9
        if len(halves) == 1:  # one of the two lines was not read, but by law they are the same
            tax, sure = 2 * tax, sure * 0.8
        taxes.offer(tax, 2.5 if len(halves) == 1 else 3.0, sure)
        return taxes
    for line in lines:  # one line for all of it: "GST (5%) 15.77", "Taxes 107.82"
        label = label_of(line.text)
        amounts = money_in(line.text)
        if _TAX_PLAIN.search(label) and not _NOT_TAX.search(label) and len(amounts) == 1:
            taxes.offer(amounts[0].value, 2.0, min(line.confidence, 0.95) * 0.85)
            return taxes
    return taxes


@dataclass
class Proof:
    """The total as the bill's other figures give it, in three ways that don't lean on each other."""

    parts: set[Decimal] = field(default_factory=set)  # sub total + tax + service charge - discount
    items: set[Decimal] = field(default_factory=set)  # the items added up, with the same added and taken off
    paid: set[Decimal] = field(default_factory=set)  # cash or card, less the change
    likeliest: list[Decimal] = field(default_factory=list)  # the same figures, the most trusted first

    def ways(self, value: Decimal) -> int:
        return sum(nearest(value, figures) <= EXACT for figures in (self.parts, self.items, self.paid))

    def points(self, value: Decimal) -> float:
        gap = nearest(value, self.parts | self.items | self.paid)
        return 3.0 if gap <= EXACT else 1.5 if gap <= ROUND_OFF else 0.0

    def unnamed_total(self) -> Candidates:
        """For a bill whose total has no line of its own, or one that could not be read."""
        offers = Candidates()
        agreed = {value for value in self.likeliest if self.ways(value) >= 2}
        if agreed:
            offers.offer(max(agreed, key=lambda value: (nearest(value, self.paid) <= EXACT, value)), 6.0, 0.6)
        elif self.likeliest:
            offers.offer(self.likeliest[0], 3.0, 0.5)
        return offers


def prove(
    readings: list[list[Line]], subtotals: list[Decimal | None], taxes: list[Candidates], items: list[list[LineItem]]
) -> Proof:
    """Work out what the total ought to be, from the figures of all readings."""
    proof = Proof()
    zero = Decimal("0")
    tax = {zero, *(offers.best() for offers in taxes if offers)}
    extra = {zero}
    for rows in readings:
        found = [EXTRA_SIGN[name] * value for name, value in extras_of(rows)]
        extra |= {sum(found, zero), *found}
    added = [sum((item.amount or zero for item in found), zero) for found in items]
    for bases, figures in ((subtotals, proof.parts), (added, proof.items)):
        figures |= {base + t + e for base in bases if base for t in tax for e in extra}
    for rows in readings:
        change = next((f[-1].value for row in rows if _CHANGE.search(row.text) and (f := amounts_in(row.text))), zero)
        for row in rows:
            given = money_in(row.text) if CASH.search(row.text) and not _CHANGE.search(row.text) else []
            if given and given[-1].value > change:
                proof.paid.add(given[-1].value - change)
    everything = max(tax) + max(extra, key=abs)
    proof.likeliest = [
        *(base + everything for base in subtotals if base),
        *sorted(proof.paid, reverse=True),
        *(base + everything for base in added if base),
        *sorted(proof.parts | proof.items, reverse=True),
    ]
    return proof


def _first_digit_off(value: Decimal) -> Decimal | None:
    """Tesseract's English data has no rupee sign: "₹999.00" comes out as "5999.00". This gives 999.00."""
    rest = f"{value:f}"[1:]
    return Decimal(rest) if re.match(r"[1-9]\d", rest) else None


def _one_digit_apart(a: Decimal, b: Decimal) -> bool:
    x, y = f"{a:.2f}", f"{b:.2f}"
    return len(x) == len(y) and sum(p != q for p, q in zip(x, y, strict=True)) == 1


def _totals_of(lines: list[Line], proof: Proof) -> Candidates:
    """Every figure of one reading that could be the total, with points for its label, its place and its proof."""
    end = len(lines)
    table = next(
        (
            i
            for i, line in enumerate(lines)
            if TAX_TABLE.search(line.text) and not (ITEM_HEADER.search(line.text) and QTY_COLUMN.search(line.text))
        ),
        end,
    )
    price = largest_price(lines)
    totals = Candidates()
    rounding, rounded_by, before = end, Decimal("0"), []
    largest = Decimal("0")
    for index, line in enumerate(lines):
        label = label_of(line.text)
        weight = next((w for pattern, w in TOTAL_RULES if pattern.search(label)), None)
        if _ROUNDING.search(label) and "total" not in label.lower():
            rounding = index
            if by := _ROUNDED_BY.search(line.text):
                rounded_by = Decimal(by.group(1)) / 100
            # "Rounded 182.00" is a total, "Rounding 0.02" is not.
            close = [v for v in totals if any(abs(a.value - v) <= 1 for a in money_in(line.text))]
            weight = 9.0 if close else None
        if weight is None or _NOT_TOTAL.search(label):
            continue
        amount, confidence = value_at(lines, index)
        if amount is None:
            continue
        value, points = amount.value, weight + confidence + index * 0.01
        if price is not None and not amount.has_decimals and not proof.points(value):
            value = value / 100 if proof.points(value / 100) else _with_point(amount, price)
            if value == amount.value and not amount.marked:  # the other amounts have paise: "4" is hardly the total
                points -= 6.0 if value < price / 2 else 2.0
                confidence /= 2
        shorter = _first_digit_off(value) if amount.currency is None else None
        sums = proof.parts | proof.items  # not what was paid: a part payment could be the shorter number
        gap = ROUND_OFF if rounding < end else EXACT
        if shorter is not None and nearest(value, sums) > ROUND_OFF and nearest(shorter, sums) <= gap:
            value = shorter
        points += (1.0 if amount.marked else 0.0) + proof.points(value)
        if weight == PLAIN_TOTAL and (index > table or len(money_in(line.text)) > 1):
            points -= 4.0  # the last row of a table: taxable value, tax and so on
        elif rounding < index < table:
            points += 4.0  # what is left to pay after "Round Off"
        elif rounding == end:
            before.append(value)
        if value < largest / 2:
            points -= 3.0  # "Total includes GST 1.61"
        largest = max(largest, value)
        sure = weight >= 8 or proof.points(value) == 3.0
        totals.offer(value, points, min(confidence, 0.97) * (1.0 if sure else 0.85))
    for value in before if rounded_by else ():
        for after in (value + rounded_by, value - rounded_by):  # the sign is easily lost
            if value % COIN and not after % COIN and value in totals:
                points, confidence = totals[value]
                totals.offer(after, points + 4.0 + proof.points(after) - proof.points(value), confidence * 0.9)
    return totals


def total_of(readings: list[list[Line]], proof: Proof) -> Settled:
    looks = [_totals_of(rows, proof) for rows in readings]
    pooled = pool([*looks, proof.unnamed_total()])
    if not pooled:
        priced = [a.value for row in readings[0] for a in amounts_in(row.text) if a.currency is not None]
        return Settled(max(priced), 0.5) if priced else Settled()

    # Totals before and after "Round Off" stand for each other; the later one is what was paid.
    def support(value: Decimal) -> float:
        return sum(points for other, (points, _) in pooled.items() if abs(other - value) <= ROUND_OFF)

    top = max(pooled, key=support)
    winner = max(
        (value for value in pooled if abs(value - top) <= ROUND_OFF),
        key=lambda value: max(look.get(value, (0.0, 0.0))[0] for look in [*looks, pooled if not any(looks) else {}]),
    )
    ways = proof.ways(winner)
    if not ways:
        misread = [v for v in proof.likeliest if proof.ways(v) >= 2 and _one_digit_apart(v, winner)]
        if misread:  # two sums give the same figure, one digit away from the printed one
            return Settled(misread[0], 0.6, (winner, misread[0]))
    result = settle(looks, winner)
    if ways >= 2:  # sums that don't lean on each other give this figure
        return Settled(winner, max(result.confidence, 0.9), (winner,))
    if not ways:
        result.confidence = round(result.confidence * 0.9, 4)
    return result
