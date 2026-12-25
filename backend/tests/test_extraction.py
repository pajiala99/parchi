"""Textract AnalyzeExpense normalisation, raw-OCR heuristics and the cross-checks."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from fakes import PHARMACY_GSTIN, PHARMACY_LINES, expense_response, field, item, pharmacy_response
from parchi.engines.printed_lines import lines_from_tsv
from parchi.engines.tesseract_engine import TesseractEngine
from parchi.extraction.heuristics import Line, parse_lines, parse_readings
from parchi.extraction.model import Extraction, LineItem
from parchi.extraction.summary import summarize
from parchi.extraction.textract import parse_analyze_expense

# ---------------------------------------------------------------- Textract


def test_pharmacy_bill_from_textract():
    ex = parse_analyze_expense(pharmacy_response())
    assert ex.vendor == "SANJEEVANI MEDICOS"  # the high-confidence candidate, not "GST INVOICE"
    assert ex.document_date == "2026-11-08"
    assert ex.invoice_number == "SM/2611/0457"  # "No:" prefix stripped
    assert ex.total == Decimal("607.42")  # "Grand Total", not the "Total Qty: 12" candidate
    assert ex.subtotal == Decimal("578.50")
    assert ex.tax == Decimal("28.92")  # CGST + SGST added up
    assert ex.vendor_gstin == PHARMACY_GSTIN
    assert ex.receiver == "Aarav Sharma"
    assert ex.currency == "INR"
    assert len(ex.line_items) == 5
    assert ex.line_items[0] == LineItem("Paracetamol 650 Tab", Decimal("2"), Decimal("32.00"), Decimal("64.00"))
    assert {"label": "D.L. No:", "value": "PB-PTA-20B-1187"} in ex.other_fields
    assert {"label": "Vendor address", "value": "Shop 12, Leela Bhawan Market, Patiala 147001"} in ex.other_fields
    assert ex.text.splitlines()[0] == "SANJEEVANI MEDICOS"
    assert 0.9 < ex.field_confidence["total"] <= 1


def test_total_falls_back_to_amount_paid():
    ex = parse_analyze_expense(expense_response([field("AMOUNT_PAID", "₹1,91,200.00", confidence=90)]))
    assert ex.total == Decimal("191200.00")
    assert ex.field_confidence["total"] < 0.9


def test_unlabelled_totals_prefer_confidence_then_amount():
    ex = parse_analyze_expense(
        expense_response([field("TOTAL", "100.00", confidence=80), field("TOTAL", "250.00", confidence=95)])
    )
    assert ex.total == Decimal("250.00")


def test_total_tax_label_wins_over_parts():
    ex = parse_analyze_expense(
        expense_response(
            [
                field("TAX", "45.00", label="CGST 9%"),
                field("TAX", "45.00", label="SGST 9%"),
                field("TAX", "90.00", label="Total Tax"),
            ]
        )
    )
    assert ex.tax == Decimal("90.00")


def test_identical_tax_lines_are_not_double_counted():
    ex = parse_analyze_expense(
        expense_response([field("TAX", "18.00", label="IGST"), field("TAX", "18.00", label="IGST")])
    )
    assert ex.tax == Decimal("18.00")


def test_order_date_fallback_and_expense_row():
    ex = parse_analyze_expense(
        expense_response(
            [field("ORDER_DATE", "3 Nov 2026", confidence=90)],
            items=[item(EXPENSE_ROW="USB-C Hub 7-in-1 1 2,499.00", PRICE="2,499.00")],
        )
    )
    assert ex.document_date == "2026-11-03"
    assert ex.field_confidence["documentDate"] < 0.9
    assert ex.line_items[0].description == "USB-C Hub 7-in-1"


def test_empty_response():
    ex = parse_analyze_expense({"ExpenseDocuments": []})
    assert ex.total is None and ex.vendor is None and ex.text == "" and ex.line_items == []


# -------------------------------------------------------- OCR heuristics

FEE_OCR = """NORTHFIELD INSTITUTE OF TECHNOLOGY
Bhadson Road, Patiala - 147004
FEE RECEIPT
Receipt No: NIT/FR/2026/08817 Date: 14-Jul-2026
Student Name: Aarav Sharma Roll No: 1024XXXXXX
Programme: B.E. Computer Engineering, Semester 5
Particulars Amount
Tuition Fee 1,25,000.00
Hostel & Mess Fee 58,500.00
Examination Fee 4,500.00
Library & Lab Fee 3,200.00
Total Amount Paid Rs. 1,91,200.00
Rupees One Lakh Ninety One Thousand Two Hundred Only"""


def test_fee_receipt_from_ocr_text():
    ex = parse_lines(FEE_OCR.splitlines())
    assert ex.vendor == "NORTHFIELD INSTITUTE OF TECHNOLOGY"
    assert ex.document_date == "2026-07-14"
    assert ex.invoice_number == "NIT/FR/2026/08817"
    assert ex.total == Decimal("191200.00")
    assert ex.receiver == "Aarav Sharma"
    assert [i.description for i in ex.line_items] == [
        "Tuition Fee",
        "Hostel & Mess Fee",
        "Examination Fee",
        "Library & Lab Fee",
    ]
    assert sum(i.amount for i in ex.line_items) == ex.total


def test_pharmacy_bill_from_ocr_text():
    ex = parse_lines(PHARMACY_LINES)
    assert ex.vendor == "SANJEEVANI MEDICOS"
    assert ex.invoice_number == "SM/2611/0457"
    assert ex.document_date == "2026-11-08"
    assert ex.total == Decimal("607.42")  # not "Total Qty: 12", not the sub total
    assert ex.subtotal == Decimal("578.50")
    assert ex.tax == Decimal("28.92")
    assert ex.vendor_gstin == PHARMACY_GSTIN
    assert ex.receiver == "Aarav Sharma"
    first = ex.line_items[0]
    assert (first.description, first.quantity, first.unit_price, first.amount) == (
        "Paracetamol 650 Tab",
        Decimal("2"),
        Decimal("32.00"),
        Decimal("64.00"),
    )
    assert len(ex.line_items) == 5


def test_total_value_on_the_next_line_and_fallback():
    ex = parse_lines(["SHOP", "Grand Total", "₹ 450.00"])
    assert ex.total == Decimal("450.00")
    # No line names the total: the items added up, at a low confidence.
    fallback = parse_lines(["SHOP", "Chai Rs. 40.00", "Samosa Rs. 30.00"])
    assert fallback.total == Decimal("70.00") and fallback.field_confidence["total"] == 0.5
    # The total to pay is the one after "Round Off", whatever the tax table under it says.
    tea = ["SHOP", "Item Qty Rate Amount", "Tea 5kg 3 339.33 1017.99", "Total 1017.99", "Round Off 0.01"]
    ex = parse_lines([*tea, "Total 1018.00", "HSN Code Taxable CGST SGST", "Total 969.51 24.24 24.24"])
    assert ex.total == Decimal("1018.00")
    # Every other figure has paise, so "8840" is 88.40 with its point not read.
    ex = parse_lines(["SHOP", "Item Qty Rate Amount", "Soap 2 24.20 48.40", "Rice 1 40.00 40.00", "Total Rs 8840"])
    assert ex.total == Decimal("88.40")
    # Tesseract has no rupee sign and reads it as a digit; the bill's own sums tell.
    ex = parse_lines(["SHOP", "Item Qty Rate Amount", "Fan 1 999.00 999.00", "Total 5999.00"])
    assert ex.total == Decimal("999.00")
    ex = parse_lines(["SHOP", "Item Qty Rate Amount", "Fan 1 5999.00 5999.00", "Total 5999.00"])
    assert ex.total == Decimal("5999.00")


def test_ocr_confidence_flows_into_fields():
    ex = parse_lines([Line("CITY CARE CLINIC", 0.62), Line("Net Payable Rs. 700.00", 0.58)])
    assert ex.field_confidence["vendor"] < 0.7 and ex.field_confidence["total"] < 0.7
    # Two looks at one picture. Where they agree the answer is sure even if the words were hard to read...
    look = [Line("CITY CARE CLINIC", 0.7), Line("Date: 05/11/2026", 0.7), Line("Net Payable Rs. 700.00", 0.7)]
    ex = parse_readings([look, look])
    assert ex.field_confidence["total"] > 0.8 and ex.doubts == {}
    assert summarize(ex, today=date(2026, 11, 11))["needsReview"] is False
    # ... and where they don't a person is asked, with both answers.
    ex = parse_readings([look, [*look[:2], Line("Net Payable Rs. 100.00", 0.6)]])
    assert ex.total == Decimal("700.00") and ex.field_confidence["total"] < 0.5
    result = summarize(ex, today=date(2026, 11, 11))
    assert result["needsReview"] and result["reviewReasons"] == ["total read as 700.00 and as 100.00"]
    # A column's title or "label: value" is no shop's name, even where the real one could not be read.
    unnamed = [
        Line("Place of Supply: Punjab"),
        Line("Rate"),
        Line("Item Qty Rate Amount"),
        Line("Toor Dal 1 9.00 9.00"),
    ]
    assert (
        parse_readings([[Line("DAILY BASKET SUPERMARKET", 0.7), *unnamed], unnamed]).vendor
        == "DAILY BASKET SUPERMARKET"
    )
    assert parse_readings([unnamed]).vendor is None
    # The seller's GSTIN can't be read: the buyer's is not taken for it.
    seller, buyer = Line("GSTIN: 03AAE~K77Bl N1"), Line("GSTIN: 03AABCS1234K1ZQ")
    assert parse_readings([[seller, Line("Bill To"), buyer]]).vendor_gstin is None
    assert parse_readings([[seller, buyer], [Line("GSTIN: 03AAFCK7781M1Z2"), buyer]]).vendor_gstin == "03AAFCK7781M1Z2"
    # By law CGST and SGST are the same amount, so one of the two lines is enough.
    assert parse_lines(["SHOP", "Sub Total 200.00", "CGST 2.5% (unreadable)", "SGST 2.5% 5.00"]).tax == Decimal("10.00")


def _pdf(texts: list[tuple[int, int, str]]) -> bytes:
    """A one-page PDF that writes ``(x, y, text)`` in the given order."""
    stream = "\n".join(f"BT /F1 10 Tf {x} {y} Td ({text}) Tj ET" for x, y, text in texts).encode()
    page = b"/MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >>"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R %s >>" % page,
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    body = b"".join(b"%d 0 obj\n%s\nendobj\n" % numbered for numbered in enumerate(objects, 1))
    return b"%PDF-1.4\n" + body + b"trailer << /Root 1 0 R /Size 6 >>\n%%EOF"


def test_lines_from_tsv_and_pdf():
    header = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
    rows = [
        "5\t1\t1\t1\t1\t1\t0\t0\t10\t10\t96\tGrand",
        "5\t1\t1\t1\t1\t2\t0\t0\t10\t10\t90\tTotal",
        "5\t1\t1\t1\t2\t1\t0\t0\t10\t10\t80\t450.00",
        "4\t1\t1\t1\t2\t0\t0\t0\t10\t10\t-1\t",
    ]
    lines = lines_from_tsv("\n".join([header, *rows]))
    assert [(line.text, line.confidence) for line in lines] == [("Grand Total", 0.93), ("450.00", 0.8)]
    # Two things printed side by side: the wide gap keeps the shop's name apart from the heading.
    rows = [
        "5\t1\t1\t1\t1\t1\t0\t0\t80\t18\t96\tSHARMA",
        "5\t1\t1\t1\t1\t2\t90\t0\t80\t20\t96\tTRADERS",
        "5\t1\t1\t1\t1\t3\t400\t0\t90\t20\t96\tINVOICE",
    ]
    (line,) = lines_from_tsv("\n".join([header, *rows]))
    assert line.cells == ("SHARMA TRADERS", "INVOICE") and line.height == 20
    assert parse_lines([line]).vendor == "SHARMA TRADERS"
    # Accounting programs write all labels into the PDF first and then all figures.
    labels = [(400, 700, "Bill No:"), (400, 685, "Date:"), (400, 600, "Sub Total"), (400, 585, "IGST 18%")]
    figures = [(480, 700, "NB/311"), (480, 685, "03/11/2026"), (480, 600, "4,500.00"), (480, 585, "810.00")]
    total = [(480, 570, "5,310.00"), (400, 570, "Total"), (40, 780, "NEW BHARAT TRADERS")]
    ex = TesseractEngine(binary="not needed").extract_bytes(_pdf([*labels, *figures, *total]), "application/pdf")
    assert (ex.vendor, ex.invoice_number, ex.document_date) == ("NEW BHARAT TRADERS", "NB/311", "2026-11-03")
    assert (ex.subtotal, ex.tax, ex.total) == (Decimal("4500.00"), Decimal("810.00"), Decimal("5310.00"))


# ------------------------------------------------------------ the checks


def _extraction(**overrides) -> Extraction:
    base = {
        "engine": "test",
        "text": "Sanjeevani Medicos pharmacy tablets",
        "vendor": "Sanjeevani Medicos",
        "document_date": "2026-11-08",
        "total": Decimal("607.42"),
        "subtotal": Decimal("578.50"),
        "tax": Decimal("28.92"),
        "vendor_gstin": PHARMACY_GSTIN,
        "field_confidence": {"vendor": 0.99, "documentDate": 0.99, "total": 0.99},
    }
    return Extraction(**{**base, **overrides})


def test_clean_document_needs_no_review():
    result = summarize(_extraction(), today=date(2026, 11, 11))
    assert result["needsReview"] is False and result["reviewReasons"] == []
    assert {c["name"]: c["ok"] for c in result["checks"]} == {
        "gstin_checksum": True,
        "totals_reconcile": True,
        "date_plausible": True,
    }
    assert result["confidence"] == 0.99 and result["docType"] == "MEDICAL_BILL"


def test_failed_checks_flag_the_document():
    result = summarize(
        _extraction(total=Decimal("6070.42"), vendor_gstin="03AABCS1234K1ZX", document_date="2001-01-01"),
        today=date(2026, 11, 11),
    )
    failed = {c["name"] for c in result["checks"] if not c["ok"]}
    assert failed == {"gstin_checksum", "totals_reconcile", "date_plausible"}
    assert result["needsReview"] and len(result["reviewReasons"]) == 3
    # A printed service charge explains the difference between sub total + tax and the total.
    charged = {"total": Decimal("660.00"), "other_fields": [{"label": "Service charge", "value": "52.58"}]}
    result = summarize(_extraction(**charged), today=date(2026, 11, 11))
    assert result["needsReview"] is False
    # One field that was hard to read is enough for a second look by a person.
    doubtful = _extraction(field_confidence={"vendor": 0.99, "documentDate": 0.99, "total": 0.45})
    assert summarize(doubtful, today=date(2026, 11, 11))["reviewReasons"] == ["total hard to read"]


def test_missing_fields_lower_confidence():
    result = summarize(_extraction(total=None, subtotal=None, field_confidence={"vendor": 0.9, "documentDate": 0.9}))
    assert "total not found" in result["reviewReasons"]
    assert result["confidence"] == round(0.9 * 0.75, 4)


def test_line_items_sum_check():
    items = [LineItem("a", amount=Decimal("100")), LineItem("b", amount=Decimal("80"))]
    ok = summarize(_extraction(subtotal=None, tax=Decimal("0"), total=Decimal("180"), line_items=items))
    assert {c["name"]: c["ok"] for c in ok["checks"]}["line_items_sum"] is True
    bad = summarize(_extraction(subtotal=None, tax=None, total=Decimal("500"), line_items=items))
    assert {c["name"]: c["ok"] for c in bad["checks"]}["line_items_sum"] is False


def test_dates_codes_and_row_numbers_stay_out_of_items():
    lines = [
        "SHOP",
        "Item Batch Exp Qty Rate Amount",
        "Azithromycin 500 Tab AZ771 05/27 1118.50 118.50",
        "Grand Total 118.50",
    ]
    (item,) = parse_lines(lines).line_items
    assert item.description == "Azithromycin 500 Tab"
    # OCR glued "1 118.50" together; it is cut only where quantity x rate gives the amount.
    assert (item.quantity, item.unit_price, item.amount) == (Decimal("1"), Decimal("118.50"), Decimal("118.50"))
    lines[2] = "Azithromycin 500 Tab AZ771 05/27 1119.50 118.50"
    (item,) = parse_lines(lines).line_items
    assert item.quantity is None and item.unit_price is None and item.amount == Decimal("118.50")
    # A strength is part of the name: no more short numbers come off than there are columns for them.
    for heading, codes in (("Batch Exp", "D301 09/27."), ("HSN/SAC", "3004"), ("HSN Code Batch No", "3004 DOL2291")):
        rows = [f"Dolo 650 {codes} 2 30.00 60.00", f"Vitamin D3 60K Cap {codes} 1 96.00 96.00"]
        items = parse_lines(["SHOP", f"Item {heading} Qty Rate Amount", *rows, "Grand Total 156.00"]).line_items
        assert [i.description for i in items] == ["Dolo 650", "Vitamin D3 60K Cap"]
    numbered = ["SHOP", "# Description HSN Qty Rate Amount"]
    numbered += ["1. Computer Kit 8GB 8471 2 7,450.00 14,900.00", "2 USB-C Hub 7-in-1 8473 1 2,499.00 2,499.00"]
    items = parse_lines([*numbered, "Grand Total 17,399.00"]).line_items
    assert [(i.description, i.quantity) for i in items] == [
        ("Computer Kit 8GB", Decimal("2")),
        ("USB-C Hub 7-in-1", Decimal("1")),
    ]
    # Till receipts print an item on two lines: its name, and the figures under it or over it.
    under = ["SHOP", "Item Qty Rate Amount", "Masala Dosa", "8901234567 2 x 80.00 160.00", "Filter Coffee"]
    over = ["SHOP", "Item Qty Rate Amount", "2 x 80.00 160.00", "Masala Dosa", "1 x 45.00 45.00T", "Filter Coffee"]
    for lines in ([*under, "1 x 45.00 45.00T", "Total 205.00"], [*over, "Total 205.00"]):
        items = parse_lines(lines).line_items
        assert [(i.description, i.quantity, i.amount) for i in items] == [
            ("Masala Dosa", Decimal("2"), Decimal("160.00")),
            ("Filter Coffee", Decimal("1"), Decimal("45.00")),
        ]
