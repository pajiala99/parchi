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

# Look-alikes that OCR mixes up. Most places in a GSTIN take only digits or only
# letters, so there the format itself says which of the two was printed.
_TOKEN_RE = re.compile(r"(?<![A-Z0-9])[A-Z0-9]{15}(?![A-Z0-9])")
_AS_DIGIT = str.maketrans("OQDILZSGB", "000112568")
_AS_LETTER = str.maketrans("012568", "OIZSGB")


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


def _undo_misreads(token: str) -> str:
    """Put right what the format rules out: O3AAFCK7781M1Z2 -> 03AAFCK7781M1Z2."""
    return (
        token[:2].translate(_AS_DIGIT)
        + token[2:7].translate(_AS_LETTER)
        + token[7:11].translate(_AS_DIGIT)
        + token[11].translate(_AS_LETTER)
        + token[12]  # a digit or a letter: nothing to go by
        + token[13].translate(_AS_LETTER)
        + token[14]
    )


def find_gstins(text: str) -> list[str]:
    """Candidate GSTINs in reading order.

    A format-valid one counts whatever its checksum says (a failure is worth
    showing); one that had to be put right counts only if the checksum agrees.
    """
    found = []
    for match in _TOKEN_RE.finditer(text.upper()):
        token = match.group()
        if GSTIN_RE.fullmatch(token):
            found.append(token)
        elif is_valid_gstin(repaired := _undo_misreads(token)):
            found.append(repaired)
    return found
