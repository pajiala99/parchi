"""Field extraction from raw OCR text (the Tesseract engine has no AnalyzeExpense).

Works line by line, the way a person skims a bill: the shop name is near the
top, the total sits on a line that says "Grand Total" or "Net Payable", tax is
the CGST + SGST lines, and items are the rows between the header and the totals.

The same picture can be read more than once, at different sizes. Every reading
then puts up its candidates for a field, their points are added up, and where the
readings would have answered differently, the bill is marked for a person to check.

The figures are in totals.py and the item rows in items.py.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from decimal import Decimal
from difflib import SequenceMatcher

from .amounts import detect_currency
from .dates import find_dates
from .gstin import find_gstins, is_valid_gstin, names_a_gstin
from .items import best_items, is_heading, items_of
from .lines import Candidates, Line, Settled, clearly_read, letters, settle
from .model import Extraction
from .totals import EXTRA_SIGN, ROUND_OFF, extras_of, prove, subtotal_of, taxes_of, total_of

_SKIP_VENDOR = re.compile(
    r"^(?:(?:tax|gst|retail|sales|simplified|proforma|cash|original|e)[\s\-]*)*(?:i[a-z]?voice|bill|receipt|memo)\b"
    r"|^(?:\w+[\s\-]+){1,3}(?:invoice|bill|receipt|memo)\W*$"  # "Rent Receipt", "Water and Sewerage Bill"
    r"|^(?:fee\s+receipt|estimate|quotation|original|duplicate|triplicate|copy|customer\s+copy|welcome|thank|page)\b",
    re.I,
)
_NOT_VENDOR = re.compile(
    r"\b(?:gstin|gst\s*(?:no|id|reg)|reg\w*\.?\s*no|ph(?:one)?|mob(?:ile)?|tel|fax|e-?mail|www\.|address|date"
    r"|bill\s*no|invoice\s*no|order\s*(?:no|number)|company\s*(?:no|reg)|co\W*(?:reg|no)|licen[cs]e|pin|table|cashier"
    r"|time|goods\s*sold|returnable|exchangeable|feedback|sales\s*(?:person|man)|server|counter|qty|amount|total|thank\s*you)\b|@|\bhttps?:"
    r"|^\W*(?:cash|items?|desc\w*|particulars|details|rate|(?:unit\s+)?price|mrp|amt|hsn|sac|nights|hours|units?(?:\s+consumed)?)\W*$"
    r"|^\W*[a-z]{2,12}\s*[:=]",
    re.I,
)
_LABELLED = re.compile(r"^\W*[a-z][a-z/. ]+[:=]", re.I)  # "Place of Supply: Punjab"
_ADDRESS = re.compile(
    r"^\W*(?:no|lot|shop|plot|sco|scf|flat|unit|h\.?\s?no|door|floor|near|opp|behind)\b\W*\d?|^\W*\d+[A-Z]?\s*,"
    r"|^\W*\d+[/&]\s*\d|\b\d{5,6}\b|\b(?:road|street|marg|nagar|jalan|jln|taman|dist(?:rict)?|sector|phase)\b",
    re.I,
)
_BUSINESS = re.compile(
    r"\b(?:pvt|ltd|limited|llp|inc|sdn|bhd|co|corp\w*|compan(?:y|ies)|enterprises?|traders?|trading|agenc(?:y|ies)|stores?"
    r"|marts?|supermarket|bazaa?r|medicos?|pharmac(?:y|ies)|chemists?|hospital|clinic|diagnostics?|lab(?:s|oratory)?"
    r"|restaurant|cafe|kitchen|bakery|sweets|hotel|canteen|dhaba|school|college|university|institute|academy|classes"
    r"|electronics?|electricals?|hardware|motors|station|services?|solutions|industries|jewell?ers|textiles|books?|studio)\b",
    re.I,
)
# A line with nothing but these is the rest of the name above it: "SHREE BALAJI" / "ENTERPRISES PVT. LTD."
_REST_OF_NAME = re.compile(
    r"^\W*(?:(?:&|and|m|co|company|pvt|private|ltd|limited|llp|inc|sdn|bhd|sons|bros|brothers|enterprises?|traders?"
    r"|trading|agenc(?:y|ies)|industries|services?|solutions|stores?|restaurant)\b\W*)+$",
    re.I,
)
# "ENTERPRISE (SETIA ALAM) SDN BHD" goes on with a name too, if there is one above it.
_GOES_ON = re.compile(
    r"^\W*(?:&|and\b|pvt|ltd|llp|sdn|bhd|sons\b|bros\b|enterprises?\b|traders?\b|trading\b|industries\b)", re.I
)
_DATE_WORD = re.compile(r"\b(?:date|dated|dt)\b", re.I)
_NOT_DOC_DATE = re.compile(
    r"\b(?:exp(?:iry)?|mfg|manufactur\w*|valid\w*|due|dob|birth|next|last|pay\s*by|period)\b|\b(?:from|to|till)\W*$",
    re.I,
)
_BILL_DATE = re.compile(
    r"\b(?:invoice|inv|bill|receipt|rcpt|memo)\b.*\b(?:date|dated|dt)\b|\bdate\s*of\s*(?:issue|invoice|bill)\b", re.I
)
_OTHER_DATE = re.compile(  # dated things on a bill that are not the bill
    r"\b(?:check\W*(?:in|out)|admission|discharge|order|deliver\w*|ship\w*|dispatch\w*|despatch\w*|reading|sample"
    r"|collected|report\w*|cheque|chq|dd|neft|utr|p\.?o\.?|journey|booking|visit|start|end|joining)\b",
    re.I,
)
_INVOICE_NO = re.compile(
    r"\b(?P<kind>invoice|inv|bill|receipt|rcpt|voucher|challan|txn|transaction|ref(?:erence)?|order|token|memo"
    r"|job\s*card)\.?\s*(?:no\.?\s*#?|number|num|#|id)\s*[:.#\-]?\s*(?P<id>[A-Z0-9][A-Z0-9/\-_.]{1,29})",
    re.I,
)
_BARE_NO = re.compile(r"^\W*no\.?\s*[:.]?\s*(?P<id>\d[A-Z0-9/\-]{1,19})\b(?!\s*,)", re.I)  # a cash memo's "No. 663"
_ID_PRIORITY = {"invoice": 0, "inv": 0, "bill": 1, "receipt": 1, "rcpt": 1, "voucher": 2, "challan": 2, "memo": 2}
_RECEIVER = re.compile(
    r"\b(?:patient(?:'s)?(?:\s*name)?|student(?:'s)?(?:\s*name)?|name\s+of\s+(?:the\s+)?(?:student|patient)"
    r"|(?:consumer|guest)\s*name|received\s+(?:with\s+thanks\s+)?from|bill(?:ed)?\s+to|customer(?:\s*name)?|buyer"
    r"|party)\s*[:\-]\s*(?P<name>.+)",
    re.I,
)
_RECEIVER_ABOVE = re.compile(
    r"^\W*(?:bill(?:ed)?\s+to|buyer|sold\s+to|customer\s+details)\b\W*(?:ship(?:ped)?\s+to\W*)?$", re.I
)
_RECEIVER_STOP = re.compile(
    r"\s{2,}|\s+(?:roll|age|sex|dr\.?|doctor|ph|mob|gstin|date|uhid|enrol\w*|programme|class|invoice|bill|room|account)\b",
    re.I,
)


def _clean_name(text: str) -> str:
    # Trim edge junk but keep a closing "." ("PVT. LTD."); drop stray OCR specks such as
    # a lone "2" or "|" beside the name, and a registration number behind it.
    text = re.sub(r"^(?:(?:[^A-Za-z0-9\s]{1,2}|\d)\s+)+", "", text.strip(" :-|*=_~#'\"‘’“”").lstrip("."))
    text = re.sub(r"\s*[(\[{$]\s*(?:[\dA-Z]{0,3}\d{4,}|(?=\S*\d\S*\d)[\dA-Z\-]{6,}[)\]}]).*$", "", text, flags=re.I)
    text = re.sub(r"(?:\s+(?:[^A-Za-z0-9\s]{1,3}|[A-Za-z0-9]))+$", "", text)
    return text.strip(" :-|*=_~#,")


def _runs_on(text: str) -> bool:
    """Does a name go on in the next line: "HARDWARE &", "INSTITUTE OF", "ENTERPRISE (SOUTH"?"""
    return bool(re.search(r"(?:&|\band|\bof)\W*$|\([A-Za-z ]+$", text, re.I))


def _reads_like_words(text: str) -> bool:
    words = [word for word in re.findall(r"[A-Za-z]+", text)]
    return sum(len(word) for word in words if len(word) >= 3) >= 0.5 * sum(map(len, words))


def _vendors(lines: list[Line]) -> Candidates:
    """The line near the top that looks most like a name: high up, large, clearly read, before any address."""
    heights = sorted(line.height for line in lines if line.height)
    usual = heights[len(heights) // 2] if heights else 0.0
    names = Candidates()
    address_seen = False
    first = [line.cells[0] if line.cells else line.text for line in lines[:11]]
    for index, line in enumerate(lines[:10]):
        if is_heading(line.text):
            break  # the name is printed above the items
        for cell in line.cells or (line.text,):
            text = _clean_name(cell)
            compact = text.replace(" ", "")
            if len(text) < 3 or letters(text) < 3 or letters(text) / max(len(compact), 1) < 0.5:
                continue
            if not _reads_like_words(text) or (index and _runs_on(first[index - 1]) and letters(first[index - 1]) >= 3):
                continue  # specks, or the second half of the name above
            if _SKIP_VENDOR.match(text) or _NOT_VENDOR.search(text) or _RECEIVER.search(text):
                continue
            address = bool(_ADDRESS.search(text)) or cell.rstrip().endswith(",")
            business = bool(_BUSINESS.search(text))
            if _LABELLED.match(text) and not business:
                continue
            if address and not business and _ADDRESS.search(text):
                address_seen = True
                continue
            score = line.confidence - 0.1 * index
            score += 0.4 if business else 0.0
            score += 0.1 * min(1.0, max(0.0, line.height / usual - 1.0)) if usual else 0.0
            score -= 0.4 if address else 0.0
            score -= 0.2 if address_seen else 0.0
            score -= 0.4 if text == text.lower() else 0.0
            address_seen = address_seen or address
            above = _clean_name(first[index - 1]) if index else ""
            below = _clean_name(first[index + 1]) if index + 1 < len(first) else ""
            headed = letters(above) >= 3 and not _NOT_VENDOR.search(above) and not _SKIP_VENDOR.match(above)
            if _REST_OF_NAME.match(text) and not headed:
                continue  # "PVT LTD" on its own
            if headed and _GOES_ON.match(text):
                text = f"{above} {text}"
            if _runs_on(cell):
                text = f"{text} & {below}" if cell.rstrip().endswith("&") else f"{text} {below}"
            elif _REST_OF_NAME.match(below) or (_GOES_ON.match(below) and not _NOT_VENDOR.search(below)):
                text = f"{text} {below}"
            names.offer(text[:160], score + 1.0, min(line.confidence * (1.0 if index < 3 else 0.85), 0.95))
    return names


def _same_names(readings: list[Candidates]) -> list[Candidates]:
    """One spelling for a name that the readings spell a letter or two apart: the better read one."""
    known: dict[str, float] = {}
    merged = []
    for names in readings:
        out = Candidates()
        for name, (points, confidence) in names.items():
            twin = next((k for k in known if SequenceMatcher(None, k.lower(), str(name).lower()).ratio() >= 0.8), None)
            if twin is None:
                known[str(name)] = confidence
            elif confidence > known[twin]:
                for earlier in [*merged, out]:
                    if twin in earlier:
                        earlier[name] = earlier.pop(twin)
                known.pop(twin)
                known[str(name)] = confidence
            else:
                name = twin
            out.offer(name, points, confidence)
        merged.append(out)
    return merged


def _dates(lines: list[Line]) -> Candidates:
    """Dates by the words in front of them: "Invoice Date" beats "Date", which beats "Check-in Date"."""
    dates = Candidates()
    for line in lines:
        start = 0
        for iso, begin, end in find_dates(line.text):
            label, start = line.text[start:begin], end
            if _BILL_DATE.search(label) and not _NOT_DOC_DATE.search(label):
                points = 16.0
            elif _OTHER_DATE.search(label):
                points = 1.0
            elif _NOT_DOC_DATE.search(label):
                continue
            else:
                points = 9.0 if _DATE_WORD.search(label) else 4.0
            confidence = min(line.confidence, 0.97) * (1.0 if points >= 9 else 0.8)
            dates.offer(iso, points + confidence, confidence)
    return dates


def _invoice_numbers(lines: list[Line]) -> Candidates:
    numbers = Candidates()
    for line in lines:
        found = [(_ID_PRIORITY.get(m.group("kind").lower(), 3), m) for m in _INVOICE_NO.finditer(line.text)]
        if bare := _BARE_NO.search(line.text):
            found.append((4, bare))
        for rank, match in found:
            value = match.group("id").strip(" .:-/")
            if len(value) >= 2 and re.search(r"\d", value):
                confidence = min(line.confidence, 0.95)
                numbers.offer(value[:80], 2.0 ** (5 - rank) + confidence, confidence)
    return numbers


def _whole_numbers(readings: list[Candidates]) -> list[Candidates]:
    """ "QC-IND-77" in one reading and "QC-IND-7719028" in the other: a gap cut the first one short."""
    known = sorted({str(number) for numbers in readings for number in numbers}, key=len, reverse=True)
    merged = []
    for numbers in readings:
        out = Candidates()
        for number, (points, confidence) in numbers.items():
            out.offer(next(k for k in known if k.startswith(str(number))), points, confidence)
        merged.append(out)
    return merged


def _receiver(lines: list[Line]) -> str | None:
    for index, line in enumerate(lines):
        match = _RECEIVER.search(line.text)
        name = match.group("name") if match else ""
        if not match and _RECEIVER_ABOVE.match(line.text) and index + 1 < len(lines):
            below = lines[index + 1]  # "Bill To" as a heading, the name under it
            name = below.cells[0] if below.cells else below.text
        name = _RECEIVER_STOP.split(name.strip(), maxsplit=1)[0].strip(" .,:-")
        if letters(name) >= 2:
            return name[:160]
    return None


def _seller_gstin(readings: list[list[Line]]) -> str | None:
    """The first GSTIN on a bill. Where no look can read it there is no answer: the next one is the buyer's."""
    votes: Counter[str] = Counter()
    for rows in readings:
        for row in rows:
            numbers = find_gstins(row.text)
            if numbers or names_a_gstin(row.text):
                votes.update(numbers[:1])
                break
    return max(votes, key=lambda number: (is_valid_gstin(number), votes[number]), default=None)


def parse_readings(readings: list[list[Line]], engine: str = "tesseract", pages: int = 1) -> Extraction:
    """One bill from one or more readings of the same picture."""
    readings = [
        [Line(" ".join(r.text.split()), r.confidence, r.cells, r.height) for r in rows if r.text.strip()]
        for rows in readings
    ]
    readings = [rows for rows in readings if rows] or [[]]
    text = "\n".join(row.text for row in max(readings, key=clearly_read))
    extraction = Extraction(engine=engine, text=text, pages=pages)

    def keep(attribute: str, key: str, settled: Settled) -> None:
        if settled.value is not None:
            setattr(extraction, attribute, settled.value)
            extraction.field_confidence[key] = settled.confidence
            if len(settled.answers) > 1 and key in ("vendor", "documentDate", "total"):
                extraction.doubts[key] = [str(answer) for answer in settled.answers]

    keep("vendor", "vendor", settle(_same_names([_vendors(rows) for rows in readings])))
    keep("document_date", "documentDate", settle([_dates(rows) for rows in readings]))
    keep("invoice_number", "invoiceNumber", settle(_whole_numbers([_invoice_numbers(rows) for rows in readings])))

    subtotals = [subtotal_of(rows) for rows in readings]
    taxes = [taxes_of(rows) for rows in readings]
    items = [items_of(rows) for rows in readings]
    keep("total", "total", total_of(readings, prove(readings, subtotals, taxes, items)))
    keep("tax", "tax", settle(taxes))
    extraction.subtotal = next((value for value in subtotals if value is not None), None)
    extras = {name: value for rows in reversed(readings) for name, value in extras_of(rows) if value}
    extraction.other_fields = [{"label": name, "value": str(value)} for name, value in extras.items()]
    if extraction.total is not None:  # of two readings, the pair of figures that comes to the total
        between = sum((EXTRA_SIGN[name] * value for name, value in extras.items()), Decimal("0"))
        pairs = [
            (min(abs(subtotal + tax + extra - extraction.total) for extra in (0, between)), subtotal, tax)
            for tax in (offers.best() for offers in taxes if offers)
            for subtotal in subtotals
            if subtotal is not None
        ]
        if pairs and min(pairs)[0] <= ROUND_OFF:
            _, extraction.subtotal, extraction.tax = min(pairs)
    figures = {figure for figure in (extraction.subtotal, extraction.total) if figure is not None}
    extraction.line_items = best_items(items, figures)

    extraction.receiver = next((name for rows in readings if (name := _receiver(rows))), None)
    extraction.vendor_gstin = _seller_gstin(readings)
    extraction.currency = detect_currency(text) or "INR"
    return extraction


def parse_lines(lines: Iterable[Line | str], engine: str = "tesseract", pages: int = 1) -> Extraction:
    rows = [line if isinstance(line, Line) else Line(line) for line in lines]
    return parse_readings([rows], engine=engine, pages=pages)
