"""How well the offline reader does on real receipts whose answers are known.

    pip install pyarrow
    python local/evaluate_receipts.py train.parquet   # 626: the reader's rules were written looking at these
    python local/evaluate_receipts.py test.parquet    # 361: never used for that, so these are the numbers to quote

SROIE (ICDAR 2019, https://rrc.cvc.uab.es/?ch=13) is 987 scanned shop receipts from Malaysia with the
shop, the date and the total typed in by people. Both files come from
https://huggingface.co/datasets/jsdnrs/ICDAR2019-SROIE (CC BY 4.0) and stay out of this repository.

Right means the exact total, the exact day, and a shop name at least 80% like the typed one (letters and
digits only). "Filed" are the receipts Parchi would file without asking a person to check them.
"""

from __future__ import annotations

import os
import re
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime
from decimal import Decimal
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from parchi.engines import PermanentError  # noqa: E402
from parchi.engines.tesseract_engine import TesseractEngine  # noqa: E402
from parchi.extraction import summarize  # noqa: E402

DATE_FORMATS = ("%d %m %Y", "%d %m %y", "%Y %m %d", "%d %b %Y", "%d %b %y", "%b %d %Y", "%m %d %Y")


def typed_date(text: str) -> str | None:
    """The day a person typed, read without the reader's own date parser: that one is on trial here."""
    words = " ".join(re.findall(r"\d+|[A-Za-z]+", text))
    for pattern in DATE_FORMATS:
        try:
            return datetime.strptime(words, pattern).date().isoformat()
        except ValueError:
            continue
    return None


def typed_total(text: str) -> Decimal | None:
    number = re.search(r"\d[\d,]*(?:\.\d+)?", text.replace(" ", ""))
    return Decimal(number.group().replace(",", "")) if number else None


def alike(typed: str, read: str | None) -> bool:
    a, b = (re.sub(r"[^A-Z0-9]", "", (name or "").upper()) for name in (typed, read))
    return SequenceMatcher(None, a, b).ratio() >= 0.8


def check(receipt: tuple[bytes, dict[str, str]]) -> tuple[bool, dict[str, bool | None]]:
    """Read one receipt: was it filed without a question, and what was right? None: no answer to compare with."""
    picture, typed = receipt
    try:
        # The receipts are from 2016 to 2018; seen from today, their dates would be questioned.
        got = summarize(TesseractEngine().extract_bytes(picture, "image/jpeg"), today=date(2019, 1, 1))
    except PermanentError:
        got = {"needsReview": True}
    total, day = typed_total(typed["total"]), typed_date(typed["date"])
    return not got["needsReview"], {
        "Total": None if total is None else got.get("total") == total,
        "Date": None if day is None else got.get("documentDate") == day,
        "Shop": alike(typed["company"], got.get("vendor")),
    }


def main() -> None:
    import pyarrow.parquet as pq  # only needed here, so it is not among the requirements

    if len(sys.argv) != 2:
        sys.exit(__doc__)
    if not TesseractEngine().binary:
        sys.exit("Tesseract is not installed (brew install tesseract).")
    rows = pq.read_table(sys.argv[1], columns=["image", "entities"]).to_pylist()
    os.environ["OMP_THREAD_LIMIT"] = "1"  # one receipt per core is faster than several cores per receipt
    with ProcessPoolExecutor() as pool:
        checked = list(pool.map(check, [(row["image"]["bytes"], row["entities"]) for row in rows], chunksize=4))
    print("| Receipts | Total | Date | Shop |\n|---|---|---|---|")
    for name, wanted in (("All", (True, False)), ("Filed", (True,)), ("Flagged for review", (False,))):
        group = [marks for filed, marks in checked if filed in wanted]
        cells = []
        for field in ("Total", "Date", "Shop"):
            scored = [marks[field] for marks in group if marks[field] is not None]
            cells.append(f"{sum(scored)}/{len(scored)} ({sum(scored) / max(1, len(scored)):.1%})")
        print(f"| {name}: {len(group)} | {' | '.join(cells)} |")


if __name__ == "__main__":
    main()
