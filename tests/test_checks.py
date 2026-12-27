"""A flag must name its reason, and a sound invoice must raise none."""
import time

import pytest

from invoice_extractor.core.checks import check

COLS = ["Item", "Qty", "Price", "Amount"]
ROWS = [["Bolt", "2", "5.00", "10.00"], ["Nut", "3", "4.00", "12.00"], ["Cam", "4", "2.50", "10.00"],
        ["Pin", "1", "8.00", "8.00"]]
ENV = {"invoice_number": "A-17", "invoice_date": "1 May 2026", "subtotal": "40.00", "discount": "",
       "tax": "8.00", "total": "48.00"}


def run(rows=ROWS, cols=COLS, md="", carried=0.0, **env):
    return check(cols, [dict(zip(cols, r)) for r in rows], {**ENV, **env}, md, carried)


def page(rows=ROWS, end="</table>"):
    return "A-17 1 May 2026 40.00 8.00 48.00 <table>" + "".join(
        "<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows) + end


def test_a_sound_invoice_is_not_flagged():
    assert run(md=page())["messages"] == []


@pytest.mark.parametrize("reason,change", [
    ("single value", dict(rows=ROWS + [["Labour", "", "", ""]])),
    ("two figures in one cell", dict(rows=ROWS + [["Lid", "", "", "0.00 0.00"]])),
    ("two figures in one cell", dict(rows=ROWS + [["Lid", "", "$1.00 $2.00", "0.00"]])),
    ("wrong table", dict(cols=["Item", "Qty", "Price", "$4.11"])),
    ("times price", dict(rows=ROWS[:2] + [["Cam", "4", "2.60", "10.00"]] + ROWS[3:])),
    ("does not look like one", dict(invoice_number="Commercial Invoice")),
    ("does not look like one", dict(invoice_number="Order no: 55")),
    ("rate was read", dict(tax="20%")),
    ("reads as zero", dict(total="0", subtotal="")),
    ("before the end of the page", dict(md=page(end=""))),
    ("not in the text", dict(md=page(), invoice_number="A-77")),
])
def test_each_sign_gives_its_reason(reason, change):
    got = run(**change)
    assert got["needs_review"] and any(reason in m for m in got["messages"]), got["messages"]


@pytest.mark.parametrize("change", [
    dict(rows=[["Bolt", "", "", "40.00"]]),                                # short but alone
    dict(cols=["Item", "Amount"], rows=[["Bolt", "40.00"], ["Gift", ""]]),  # a narrow table
    dict(rows=ROWS[:3] + [["Pin", "1", "1 200,00", ""]]),                  # grouped thousands
    dict(md=page().replace("48.00", "48.00 due"), total="48.00 EUR"),      # added currency code
])
def test_ordinary_variation_raises_no_sign(change):
    signs = ("single", "two figures", "times price", "not in the text")
    assert not [m for m in run(**change)["messages"] if any(s in m for s in signs)]


def test_a_discount_or_hours_explains_the_amount():
    cols = COLS[:3] + ["Disc.", "Amount"]
    rows = [r[:3] + ["", r[3]] for r in ROWS[:3]] + [["Pin", "2", "5.00", "20%", "8.00"]]
    assert run(rows=rows, cols=cols)["messages"] == []


def test_the_total_on_the_last_page_covers_earlier_pages():
    assert run(rows=ROWS[2:])["line_items"] == "mismatch"
    assert run(rows=ROWS[2:], carried=22.0)["line_items"] == "ok"


def test_a_mismatch_names_the_sum_with_earlier_pages():
    assert run(rows=ROWS[2:], carried=21.0)["messages"] == [
        "Line items add up to 39.00 with earlier pages included, but the subtotal is 40.00."]
    assert run(rows=ROWS[2:])["messages"] == [
        "Line items add up to 18.00, but the subtotal is 40.00."]


def test_a_large_table_is_checked_quickly():
    cols = [f"Amount {i}" for i in range(40)]
    long = " ".join(str(i) for i in range(1000))          # a description full of numbers
    start = time.perf_counter()
    assert run(rows=[["2"] * 40] * 999 + [[long] * 40], cols=cols)["needs_review"]
    assert time.perf_counter() - start < 3
