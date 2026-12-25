"""Tesseract OCR engine: free and offline, for local development and cost-free demos.

A picture is read twice: with its paper evened out, and as it is with the letters 16
pixels tall. Each look misreads different words, so where the two agree the answer is
almost always right, and where they don't a third look helps to decide.

Needs the ``tesseract`` binary (``brew install tesseract`` / ``apt install
tesseract-ocr``). Pillow prepares pictures and pypdfium2 adds PDF support; both
are optional imports so the Lambda package stays dependency-free.
"""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import subprocess
import tempfile
from statistics import median

from .. import storage
from ..extraction.heuristics import parse_readings
from ..extraction.lines import Line, clearly_read
from ..extraction.model import Extraction
from . import PermanentError
from .pictures import even_paper, upright_grey
from .printed_lines import lines_from_pdf, lines_from_tsv

LOOK_SECONDS = 28  # three looks have to fit in the worker's 90 seconds


def _scale(lines: list[Line], letter_height: int) -> float:
    """How much to scale a picture so that its letters get this tall."""
    heights = [line.height for line in lines if line.confidence >= 0.5 and line.height]
    if not heights:
        return 2.0
    scale = min(2.5, max(0.25, letter_height / median(heights)))
    # Nearly the same size would give nearly the same mistakes.
    return 0.7 if 0.8 < scale <= 1 else 1.4 if 1 < scale < 1.25 else scale


def _voters(readings: list[list[Line]]) -> list[list[Line]]:
    """The looks worth asking: one that got less than half of what another did only adds noise."""
    best = max(map(clearly_read, readings))
    return [lines for lines in readings if clearly_read(lines) >= best / 2]


def _unsettled(extraction: Extraction) -> bool:
    return bool(extraction.doubts) or None in (extraction.vendor, extraction.document_date, extraction.total)


class TesseractEngine:
    name = "tesseract"

    def __init__(self, binary: str | None = None) -> None:
        self.binary = binary or os.environ.get("TESSERACT_BIN") or shutil.which("tesseract")

    def extract(self, bucket: str, key: str, content_type: str) -> Extraction:
        if not self.binary:
            raise PermanentError("Tesseract is not installed (brew install tesseract).")
        return self.extract_bytes(storage.read_object(bucket, key), content_type)

    def extract_bytes(self, data: bytes, content_type: str) -> Extraction:
        if not self.binary:
            raise PermanentError("Tesseract is not installed (brew install tesseract).")
        if not data:
            raise PermanentError("The uploaded file is empty.")
        extraction = self._pdf(data) if content_type == "application/pdf" else self._image(data)
        if not extraction.text:
            raise PermanentError("No text could be read from this file. Try a sharper, well-lit photo.")
        return extraction

    def _pdf(self, data: bytes) -> Extraction:
        try:
            import pypdfium2 as pdfium
        except ImportError as exc:
            raise PermanentError("Reading PDFs offline needs pypdfium2 (pip install pypdfium2).") from exc
        try:
            pdf = pdfium.PdfDocument(data)
        except pdfium.PdfiumError as exc:
            raise PermanentError("The PDF could not be opened.") from exc
        pages = len(pdf)
        if pages == 0:
            raise PermanentError("The PDF has no pages.")
        page = pdf[0]  # like Textract's synchronous API: the first page only
        if len(page.get_textpage().get_text_range().strip()) >= 40:  # a digital PDF: its text layer beats OCR
            return parse_readings([lines_from_pdf(page)], self.name, pages)
        return self._look(page.render(scale=300 / 72).to_pil(), pages)

    def _image(self, data: bytes) -> Extraction:
        try:
            from PIL import Image, UnidentifiedImageError
        except ImportError:
            return parse_readings([self._ocr_file(data, ".img")], self.name)
        try:
            image = Image.open(io.BytesIO(data))
            image.load()
        except (UnidentifiedImageError, OSError) as exc:
            raise PermanentError("The file is not a readable image.") from exc
        return self._look(image)

    def _look(self, image, pages: int = 1) -> Extraction:
        """Read one picture twice, and a third time if that doesn't settle it."""
        image = upright_grey(image)
        even = even_paper(image)
        readings = [self._ocr(even)]
        for picture, letter_height in ((image, 16), (even, 22)):
            with contextlib.suppress(subprocess.TimeoutExpired):  # one look is better than none
                readings.append(self._ocr(picture, _scale(readings[0], letter_height)))
            voters = _voters(readings)
            extraction = parse_readings(voters, self.name, pages)
            if len(voters) > 1 and not _unsettled(extraction):
                break
        return extraction

    def _ocr(self, image, scale: float = 1.0) -> list[Line]:
        from PIL import Image

        if scale != 1.0:
            size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
            image = image.resize(size, Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return self._ocr_file(buffer.getvalue(), ".png")

    def _ocr_file(self, data: bytes, suffix: str) -> list[Line]:
        with tempfile.NamedTemporaryFile(suffix=suffix) as handle:
            handle.write(data)
            handle.flush()
            try:
                result = subprocess.run(
                    [self.binary or "tesseract", handle.name, "stdout", "--psm", "6", "-l", "eng", "tsv"],
                    capture_output=True,
                    text=True,
                    timeout=LOOK_SECONDS,
                    check=True,
                )
            except subprocess.CalledProcessError as exc:
                raise PermanentError(f"Tesseract could not read the file: {exc.stderr.strip()[:200]}") from exc
        return lines_from_tsv(result.stdout)
