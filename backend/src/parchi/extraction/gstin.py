"""GSTIN (Indian GST registration number) detection and checksum validation.

A GSTIN is 15 characters: 2-digit state code, the holder's 10-character PAN,
an entity number, the letter Z, and a mod-36 check character. Checking it
catches OCR misreads that a format regex alone would accept.
"""

from __future__ import annotations

import re

_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GSTIN_RE = re.compile(r"(?<![A-Z0-9])(\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z])(?![A-Z0-9])")
_VALID_STATES = set(range(1, 39)) | {97, 99}

_PLACES = "99AAAAA9999A*Z*"  # what stands where: 9 a digit, A a letter, * either

# Look-alikes that OCR mixes up, the likeliest first. Most places in a GSTIN take only digits
# or only letters, so there the format itself says which of the two was printed.
_AS_DIGIT = dict(zip("OQDILJZASGTB", "000111245678", strict=True))
_AS_LETTER = {"0": "OQD", "1": "IJL", "2": "Z", "4": "A", "5": "S", "6": "G", "7": "T", "8": "B", "9": "Q"}

_TOKEN = re.compile(r"(?<![A-Z0-9])[A-Z0-9]{15,16}(?![A-Z0-9])")
_LABEL = re.compile(r"\bG[S5]T\s*(?:[I1L]N|N[O0]|[I1]D|REG)\b(?:\s*/\s*U[I1L]N)?(?:\s*N[O0]\b)?")
_LABELLED = re.compile(_LABEL.pattern + r"(?=.*\d)(?:\W*\w){8}")


def checksum_char(first14: str) -> str:
    total = 0
    for index, char in enumerate(first14.upper()):
        product = _CHARS.index(char) * (2 if index % 2 else 1)
        total += product // 36 + product % 36
    return _CHARS[(36 - total % 36) % 36]


def normalize(value: str) -> str:
    return re.sub(r"[\s\-]", "", value).upper()


def is_valid_gstin(value: str | None) -> bool:
    if not value:
        return False
    gstin = normalize(value)
    if not GSTIN_RE.fullmatch(gstin):
        return False
    if int(gstin[:2]) not in _VALID_STATES:
        return False
    return checksum_char(gstin[:14]) == gstin[14]


def _meant(place: str, char: str) -> str:
    """What a character may have been, the likeliest first; nothing if it can't stand there."""
    if place == "Z":
        return "Z" if char in "Z27" else ""
    if place == "*":
        return char + _AS_DIGIT.get(char, "") + _AS_LETTER.get(char, "")[:1]
    if char.isdigit() == (place == "9"):
        return char
    return (_AS_DIGIT if place == "9" else _AS_LETTER).get(char, "")


def _put_right(token: str) -> str | None:
    """The GSTIN that OCR misread: what the format rules out is put right, and one more look-alike may be wrong.

    Only a single answer that passes the checksum counts: O3AAFCK7781M1Z2 -> 03AAFCK7781M1Z2.
    """
    shapes = [token]
    if len(token) == 16:  # one printed character came out as two look-alikes: "Q12ZP" for "Q1ZP"
        twins = [i for i in range(15) if _AS_DIGIT.get(token[i], token[i]) == _AS_DIGIT.get(token[i + 1], token[i + 1])]
        shapes = [token[:i] + token[i + 1 :] for twin in twins for i in (twin, twin + 1)]
    likely, guesses = [], []
    for shape in shapes:
        places = [_meant(place, char) for place, char in zip(_PLACES, shape, strict=True)]
        if all(places):
            likely.append("".join(options[0] for options in places))
            for index, options in enumerate(places):
                guesses += [likely[-1][:index] + other + likely[-1][index + 1 :] for other in options[1:]]
    for answers in (likely, guesses if len(token) == 15 else []):
        if valid := {answer for answer in answers if is_valid_gstin(answer)}:
            return valid.pop() if len(valid) == 1 else None
    return None


def find_gstins(text: str) -> list[str]:
    """Candidate GSTINs in reading order.

    A format-valid one counts whatever its checksum says (a failure is worth
    showing); one that had to be put right counts only if the checksum agrees.
    """
    found: list[str] = []
    for line in text.upper().splitlines():
        numbers = []
        for match in _TOKEN.finditer(line):
            token = match.group()
            number = (
                token if is_valid_gstin(token) else _put_right(token) or (token if GSTIN_RE.fullmatch(token) else "")
            )
            numbers.append((match.start(), number))
        for label in _LABEL.finditer(line):  # the number may have come out with a gap: "GSTIN: 07 AABCS1234K1ZQ"
            rest = _LABEL.split(line[label.end() :], maxsplit=1)[0]
            token = re.sub(r"[^A-Z0-9]", "", rest)[:15]
            if len(token) == 15 and not _TOKEN.search(rest) and (number := _put_right(token)):
                numbers.append((label.end(), number))
        found += [number for _, number in sorted(numbers) if number and number not in found]
    return found


def names_a_gstin(text: str) -> bool:
    """Is there a "GSTIN: ..." here, readable or not?"""
    return bool(_LABELLED.search(text.upper()))
