"""The rows of a bill's item table: name, quantity, rate and amount.

A row is one line ("Sugar 1kg  2  48.00  96.00") or, on many till receipts, two:
the name, and under it (or over it) "2 x 48.00  96.00".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from decimal import Decimal

from .amounts import Amount, find_amounts
from .lines import (
    ITEM_HEADER,
    QTY_COLUMN,
    TAX_TABLE,
    Line,
    amounts_in,
    label_of,
    largest_price,
    letters,
    money_in,
    nearest,
    respace,
)
from .model import LineItem
from .totals import EXTRAS, SUBTOTAL, TAX_PART, TAX_TOTAL, TOTAL_RULES

_COLUMN_WORDS = re.compile(r"\b(?:[qo]ty|quantity|rate|amount|amt|price|mrp|value|charges|fees?|(?:sub)?total)\b", re.I)
_RATE_COLUMN = re.compile(r"\b(?:rate|price|mrp|tariff)\b", re.I)
_CODE_COLUMN = re.compile(  # "HSN/SAC", "Batch No" and "Exp. Date" are one column each
    r"\b(?:hsn|sac|batch|b\.?\s*no|code|sku|lot|exp\w*|mrp)\b(?:\W{0,2}(?:hsn|sac|code|no|dt|date)\b)*", re.I
)
_SERIAL_COLUMN = re.compile(r"^\W*#|^\W*(?:[s58]{1,2}[rli]?\W{0,2}no|sr|sl|si|no)(?![A-Za-z])", re.I)  # "S.No", "8.No"
_NOT_ITEM = re.compile(
    r"\b(?:discount|round(?:ing|ed)?\s*(?:off|adj\w*)?|sav(?:ed|ings?)|cash|change|tender\w*|paid|payments?\s*received"
    r"|previous\s*(?:balance|dues)|arrears|cashier|token|table)\b",
    re.I,
)
_NUMBER_TOKEN = re.compile(r"^(?:\d[\d\-/]*|\d+[./-]\d+(?:[./-]\d+)?)$")  # "8471", "05/27"
_CODE_TOKEN = re.compile(r"^(?:[A-Z]{0,3}\d[\dA-Z\-/]*|[A-Z]{1,5}[\-/]?\d{2,}[\dA-Z\-/]*)$", re.I)  # "AZ771"
# Looks like a code but is part of the item's name: "8GB", "9g", "7-in-1".
_SIZE_TOKEN = re.compile(r"^(?:\d+(?:\.\d+)?(?:mc?g|gm?|kg|ml|l|[mgt]b|[cm]?m|w|v|mah|hz|pk|s)|\d+-in-\d+)$", re.I)
_NOT_WORD = re.compile(r"^(?:[x×*@#\-–|:;.,'\"~=_]+|rs\.?|inr|\d+(?:\.\d+)?%)$", re.I)
_ONE = re.compile(r"^(?:[lIi|!1]{1,2}|a)$")  # how OCR often reads a lone "1"
_UNIT = re.compile(r"^(?:x|pcs?|nos?|units?|uni|qty|kgs?|gms?|ltrs?|rs|inr|rm|ea|each|pkts?|at)$", re.I)
# "2 x 45.00", "3 @ Rs 20"
_TIMES = re.compile(r"(?<![\w.])\d{1,4}(?:\.\d{1,3})?\s*(?:pcs|nos?|units?)?\s*[x×@*]\s*\D{0,4}\d", re.I)
_GROUP_TOTAL = re.compile(r"\bsupplies\b", re.I)  # "Total 5% supplies: 61.95", and more items after it
# "GST (5%) 15.77", but not "Tax consultation 500.00"
_TAX_LINE = re.compile(r"^\W*(?:gst|sst|vat|tax(?:es)?)\b(?:.*%|[^A-Za-z]*(?:rs\.?|rm)?[^A-Za-z]*$)", re.I)


@dataclass
class _Columns:
    """What the table's heading says about its columns."""

    quantity_before_rate: bool = True
    quantity_leads: bool = False  # "Qty  Item  Amount"
    quantities: bool = False  # there is a quantity column
    codes: int = 9  # HSN, batch, expiry columns; without a heading there may be any number
    numbered: bool = False  # a serial number in front
    paise: bool = False  # the bill writes its amounts with two decimals


def _unglue(merged: Decimal, amount: Decimal) -> tuple[Decimal, Decimal] | None:
    """OCR can glue the quantity to the rate ("1 118.50" -> "1118.50"): cut where the amount proves it right."""
    digits = f"{merged:.2f}"
    for cut in range(1, min(4, len(digits) - 3)):
        quantity, rate = Decimal(digits[:cut]), Decimal(digits[cut:])
        if quantity * rate == amount:
            return quantity, rate
    return None


def _description(text: str, codes: int, numbered: bool) -> str:
    """The words in front of the figures, without the serial number and the HSN, batch or expiry columns."""
    tokens = text.split()
    left = codes - bool(re.match(r"\d{4,}\s", text))  # an item code in front is one of the columns
    while tokens:
        token = tokens[-1].strip("|:,.;")
        if _SIZE_TOKEN.match(token):
            break
        # No more short ones than there are columns: the 650 of "Dolo 650" belongs to the name.
        code = (left > 0 or (codes and len(token) >= 5)) and (_CODE_TOKEN.match(token) or _NUMBER_TOKEN.match(token))
        if not token or _NOT_WORD.match(token) or code or (not letters(token) and any(money_in(token))):
            tokens.pop()
            left -= bool(code)
            continue
        break
    description = " ".join(tokens).strip(" -|:.")
    description = re.sub(r"(?<!\w)[lI](?=(?:kg|g|ltr|l|ml|pcs?)\b)", "1", description)  # "lkg", "100m!"
    description = re.sub(r"(?<=\dm)[!|1I](?!\w)", "l", description)
    if numbered:  # the serial number, or the speck it was read as
        description = re.sub(r"^\W*(?:\d{1,3}|[A-Za-z]|[a-z]\d)?\s*[.):|]?\s+", "", " " + description)
    return re.sub(r"^\d{4,}\s+" if codes else r"^\d{6,}\s+", "", description)  # an HSN or item code in front


def _product(numbers: list[Amount], off: list[Decimal]) -> tuple[Amount, Amount] | None:
    """The two numbers of a row whose product is on the same row, with or without its discount."""
    near = Decimal("0.05")
    for j in range(len(numbers) - 2, 0, -1):
        for i in range(j - 1, -1, -1):
            product = numbers[i].value * numbers[j].value
            if any(abs(product - later.value) <= near for later in numbers[j + 1 :]):
                return numbers[i], numbers[j]
            if any(abs(product * (100 - percent) / 100 - numbers[-1].value) <= near for percent in off):
                return numbers[i], numbers[j]
    return None


def _names_something(text: str) -> bool:
    """Is there a name in front of the first price? "2x 2.10 4.20 SR" has none."""
    prices = [amount for amount in find_amounts(text) if amount.marked]
    words = re.findall(r"[A-Za-z]+", text[: prices[0].start] if prices else text)
    return sum(len(word) for word in words if len(word) >= 2 and not _UNIT.match(word)) >= 3


def _joined(lines: list[tuple[str, float]], columns: _Columns | None) -> list[tuple[str, float]]:
    """Bring the two lines of an item together. Without a heading, only around "2 x 45.00"."""
    kinds = []  # of each line: (names something, has figures)
    for index, (text, _) in enumerate(lines):
        amounts, named, times = find_amounts(text), _names_something(text), bool(_TIMES.search(text))
        priced = times or any(amount.marked for amount in amounts)
        if columns is None:
            priced = priced and (named or times)
        elif named and amounts and not priced and not text[amounts[-1].end :].strip(" |.*-"):
            # A whole number at the end is the amount, unless the next line has the figures: "SCOURPAD 8315".
            below = lines[index + 1][0] if index + 1 < len(lines) else ""
            priced = not columns.paise or not below or _names_something(below) or not find_amounts(below)
        elif not named and len(amounts) >= (3 if columns.paise else 2):
            priced = True  # "1471 1 477 477": no point was read
        kinds.append((named, priced))
    # Are the figures over the name or under it? The first item under the heading tells.
    figures_first = columns is not None and next((priced for named, priced in kinds if named != priced), False)
    rows: list[tuple[str, float]] = []
    waiting: tuple[str, float] | None = None  # the half that came first
    for (text, confidence), (named, priced) in zip(lines, kinds, strict=True):
        if named and priced:
            rows.append((text, confidence))
            waiting = None
        elif named or priced:
            if priced:
                text = re.sub(r"(?<!\S)\d{6,}(?!\S)", " ", text)  # an item code
            if priced == figures_first:
                # Of several names in a row the first is the item, the rest describe it. Without a
                # heading the lines before the first item are no items at all: the last one counts.
                if waiting is None or priced or columns is None:
                    waiting = (text, confidence)
            elif waiting:
                name, figures = (waiting[0], text) if priced else (text, waiting[0])
                rows.append((f"{name} {figures}", min(waiting[1], confidence)))
                waiting = None
    return rows


def _pointed(numbers: list[Amount]) -> list[Amount]:
    """ "2 477 954" on a bill that writes 4.77: the numbers with their lost point put back."""
    return [n if n.marked or n.value < 100 else replace(n, value=n.value / 100, has_decimals=True) for n in numbers]


def _row(text: str, columns: _Columns) -> LineItem | None:
    first_word = re.search(r"[A-Za-z]{2,}", text)
    if not first_word:
        return None
    inside = [(m.start(), m.end()) for m in re.finditer(r"\([^)]*\)", text)]  # "(3 days)" is part of the name
    numbers = [
        a
        for a in find_amounts(text)
        if a.value > 0 and a.start > first_word.start() and not any(s < a.start < e for s, e in inside)
    ]
    if not numbers:
        return None
    off = [Decimal(p) for p in re.findall(r"(\d+(?:\.\d+)?)\s*%", text)]
    pair = _product(numbers, off)
    if columns.paise and (not pair or not numbers[-1].marked) and (put_back := _product(_pointed(numbers), off)):
        pair, numbers = put_back, _pointed(numbers)
    last, quantity, unit_price, begin = numbers[-1], None, None, numbers[-1].start
    amount = last.value / 100 if columns.paise and not last.marked and last.value >= 100 else last.value
    if pair:
        a, b = pair
        swap = not b.has_decimals if a.has_decimals != b.has_decimals else not columns.quantity_before_rate
        quantity, unit_price = (b.value, a.value) if swap else (a.value, b.value)
        begin = a.start
    elif len(numbers) >= 2:
        rate = numbers[-2]
        begin = rate.start
        if rate.marked and not last.marked and amount >= 100 and amount > 50 * rate.value:
            amount /= 100  # "2 45.00 9000" on a bill of whole rupees
        before = text[:begin].split()
        times = amount / rate.value  # what the quantity would have to be
        bare = re.search(r"(?<![\w.,/-])(\d{1,3})(?:\s*[x×@*])?\s*$", text[:begin].strip(), re.I)
        if not rate.marked and last.marked and rate.value <= 999:
            quantity = rate.value  # "Tea 1 145/-": a quantity and no rate
        elif rate.value > amount:  # a rate can't exceed the amount: two columns merged
            quantity, unit_price = _unglue(rate.value, amount) or (None, None)
        elif bare:
            quantity, unit_price, begin = Decimal(bare.group(1)), rate.value, bare.start(1)
            if quantity != times == times.to_integral_value() and times <= 999:
                quantity = Decimal(int(times))  # "2 280.00 280.00": one digit against two amounts
        elif times == 1:
            speck = bool(before) and (_ONE.match(before[-1]) or not re.search(r"\w", before[-1]))
            if speck or columns.quantities:
                quantity, unit_price = Decimal(1), rate.value
            if speck:
                begin = text.rindex(before[-1], 0, begin)
        else:
            unit_price = rate.value
            if times == times.to_integral_value() and times <= 999 and before and _NOT_WORD.match(before[-1]):
                quantity = Decimal(int(times))  # the quantity itself came out as a speck
    lead = None if columns.numbered else re.match(r"\W{0,3}(\d{1,3}(?:\.\d{1,3})?)\s+(?=\W?[A-Za-z(])", text)
    if lead and quantity is None and lead.end() < begin:  # "2 Masala Dosa 80.00 160.00"
        count = Decimal(lead[1])
        if count and (columns.quantity_leads or (unit_price and abs(count * unit_price - amount) <= Decimal("0.05"))):
            quantity, text, begin = count, text[lead.end() :], begin - lead.end()
    description = _description(text[:begin], columns.codes, columns.numbered)
    if len(description) < 2 or letters(description) < 2:
        return None
    return LineItem(description=description[:200], quantity=quantity, unit_price=unit_price, amount=amount)


def is_heading(text: str) -> bool:
    item, tax = ITEM_HEADER.search(text), TAX_TABLE.search(text)
    if (
        not item
        or not _COLUMN_WORDS.search(text)
        or money_in(_SERIAL_COLUMN.sub("", text))
        or re.search(r":\s*\w", text)
    ):
        return False
    return not tax or item.start() < tax.start()  # "GST Summary  Item  Amount" is another table's


def _columns(title: str, paise: bool) -> _Columns:
    qty, rate, item = QTY_COLUMN.search(title), _RATE_COLUMN.search(title), ITEM_HEADER.search(title)
    return _Columns(
        quantity_before_rate=not (qty and rate and rate.start() < qty.start()),
        quantity_leads=bool(qty and item and qty.start() < item.start()),
        quantities=bool(qty),
        codes=sum(not (paise and name.lower() == "mrp") for name in _CODE_COLUMN.findall(title)),
        numbered=bool(_SERIAL_COLUMN.search(title)),
        paise=paise,
    )


def _table(lines: list[Line]) -> tuple[_Columns | None, list[tuple[str, float]]]:
    """The columns, if a heading names them, and the lines from there to the totals."""
    paise = largest_price(lines) is not None
    for index, line in enumerate(lines):
        if is_heading(line.text):
            rows = _until_totals(lines[index + 1 :], headed=True)
            if any(money_in(text) if paise else amounts_in(text) for text, _ in rows):
                return _columns(line.text, paise), rows
    return None, _until_totals(lines, headed=False)


def _until_totals(lines: list[Line], headed: bool) -> list[tuple[str, float]]:
    rows: list[tuple[str, float]] = []
    priced = False
    for line in lines:
        text = respace(line.text)
        label = label_of(text)
        if _GROUP_TOTAL.search(label):
            continue
        if SUBTOTAL.search(label) or TAX_TOTAL.search(label) or TAX_TABLE.search(label):
            break
        if TAX_PART.search(text):
            if priced:
                break
            continue  # a tax group's heading above its items
        # Any totals line ("Total Qty", "Grand Total", "Amount Paid"...) ends the item table.
        if any(pattern.search(label) for pattern, _ in TOTAL_RULES):
            if not headed and not priced:
                continue  # a bill that prints the total first
            break
        if _NOT_ITEM.search(label) or _TAX_LINE.search(text) or any(rule.search(text) for _, _, rule in EXTRAS):
            continue
        priced = priced or bool(money_in(text))
        rows.append((text, line.confidence))
    return rows


def items_of(lines: list[Line]) -> list[LineItem]:
    columns, rows = _table(lines)
    items = []
    for text, confidence in _joined(rows, columns):
        if letters(text) < 3:
            continue
        if columns is None:  # no table: only clear money columns, and not "Rate: 96.72"
            amounts = [a for a in find_amounts(text) if a.has_decimals]
            if not amounts or text[: amounts[-1].start].rstrip(" ₹$").endswith(":"):
                continue
        item = _row(text, columns or _Columns())
        if item is not None:
            item.confidence = confidence
            items.append(item)
    return items[:100]


def best_items(readings: list[list[LineItem]], figures: set[Decimal]) -> list[LineItem]:
    """The reading whose rows add up and are complete, with each name taken from where it was read best."""

    def fit(items: list[LineItem]) -> tuple[bool, int, int, float]:
        added = sum((item.amount or Decimal("0") for item in items), Decimal("0"))
        complete = sum(item.quantity is not None for item in items)
        return bool(items) and nearest(added, figures) <= 1, complete, len(items), sum(i.confidence for i in items)

    best = max(readings, key=fit)
    for other in readings:
        if other is not best and [item.amount for item in other] == [item.amount for item in best]:
            for mine, theirs in zip(best, other, strict=True):
                if theirs.confidence > mine.confidence:
                    mine.description, mine.confidence = theirs.description, theirs.confidence
    return best
