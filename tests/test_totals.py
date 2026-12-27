"""Envelope repairs, on invented invoices in varied layouts and languages."""
import pytest

from invoice_extractor.llm.totals import _date, _number, _role, repair_envelope

ITEMS = ["Item", "Amount"]


def env(sub="", disc="", tax="", total="", number="A-1", date="1 May 2030"):
    return {"invoice_number": number, "invoice_date": date, "subtotal": sub, "discount": disc,
            "tax": tax, "total": total}


def html(*rows):
    return "<table>" + "".join(
        "<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows) + "</table>"


def fix(e, md, items=(("Desk", "60.00"), ("Lamp", "40.00")), columns=ITEMS):
    out = repair_envelope(e, columns, [dict(zip(columns, i)) for i in items], md)
    return tuple(out[k] for k in ("subtotal", "discount", "tax", "total"))


@pytest.mark.parametrize("label, role", [
    ("Sub-Total:", "subtotal"), ("Total excl. VAT", "subtotal"), ("Sous-total HT", "subtotal"),
    ("Nettobetrag", "subtotal"), ("Base imponible", "subtotal"), ("Totale imponibile", "subtotal"),
    ("Totaal exclusief btw", "subtotal"), ("Total sem IVA", "subtotal"),
    ("Total T.T.C.", "total"), ("Gesamtbetrag inkl. MwSt.", "total"), ("Importe total", "total"),
    ("Totale fattura", "total"), ("Valor total", "total"), ("Invoice amount", "total"),
    ("zzgl. 19 % MwSt.", "tax"), ("Total tax", "tax"), ("T.V.A. 20 %", "tax"), ("IVA 21%", "tax"),
    ("Remise", "discount"), ("Korting", "discount"), ("Versandkosten", "charge"),
    ("Balance due", "due"), ("Net à payer", "due"), ("Amount paid", "paid"),
    ("Total station rental", ""), ("Tax ID", ""), ("Tax rate", ""), ("Tax %", ""), ("Total Qty", ""),
    ("Subtotal less discount", ""), ("Tax consulting", ""), ("Delivery van", ""), ("", "")])
def test_role(label, role):
    assert _role(label) == role


def test_rate_and_line_amount_are_replaced_by_the_labelled_amounts():
    md = html(["Item", "Amount"], ["Desk", "60.00"], ["Lamp", "40.00"],
              ["Subtotal", "$100.00"], ["VAT (20%)", "$20.00"], ["Total", "$120.00"])
    assert fix(env("60.00", "", "20%", "$120.00"), md) == ("$100.00", "", "$20.00", "$120.00")


def test_plain_lines_and_pipe_table():
    want = ("1.000,00 €", "", "190,00 €", "1.190,00 €")
    items = [("Tisch", "600,00 €"), ("Lampe", "400,00 €")]
    lines = "**Zwischensumme:** 1.000,00 €\nzzgl. 19 % MwSt. 190,00 €\n**Gesamtbetrag** 1.190,00 €"
    pipes = "| | |\n|---|---|\n| Nettobetrag | 1.000,00 € |\n| MwSt. 19 % | 190,00 € |\n| Endbetrag | 1.190,00 € |"
    for md in (lines, pipes):
        assert fix(env("1.190,00 €", "", "19 %", ""), md, items) == want


def test_tax_summary_table_names_figures_by_column():
    md = html(["TVA %", "Montant HT", "Montant TVA", "Montant TTC"], ["20 %", "50,00", "10,00", "60,00"],
              ["10 %", "20,00", "2,00", "22,00"], ["", "70,00", "12,00", "82,00"])
    assert fix(env("82,00", "", "", "82,00"), md, [("Livre", "82,00")]) == ("70,00", "", "12,00", "82,00")


def test_section_subtotals_give_way_to_the_one_that_adds_up():
    md = html(["Subtotal", "60.00"], ["Subtotal", "40.00"], ["Subtotal", "100.00"], ["Tax", "5.00"],
              ["Total", "105.00"])
    assert fix(env("60.00", "", "5.00", "105.00"), md)[0] == "100.00"


def test_discount_and_shipping_take_part_in_the_sum():
    md = html(["Subtotal", "100.00"], ["Discount", "-10.00"], ["Shipping", "7.50"], ["Tax", "9.00"],
              ["Total", "106.50"])
    assert fix(env("106.50", "", "9%", "106.50"), md) == ("100.00", "-10.00", "9.00", "106.50")


def test_total_before_tax_and_grand_total():
    md = html(["Total", "100.00"], ["Tax", "8.00"], ["Grand Total", "108.00"])
    assert fix(env("", "", "8%", "108.00"), md) == ("100.00", "", "8.00", "108.00")
    kept = ("100.00", "", "8.00", "108.00")
    assert fix(env(*kept), md) == kept


def test_figures_the_page_never_prints_are_cleared():
    md = html(["Item", "Amount"], ["Desk", "60.00"], ["Lamp", "40.00"], ["Total", "100.00"])
    assert fix(env("100.00", "", "", "100.00"), md) == ("", "", "", "100.00")
    assert fix(env("60.00", "", "", "100.00"), md) == ("", "", "", "100.00")
    # A continued page: no totals at all, so a line amount is neither figure.
    page = html(["Item", "Amount"], ["Desk", "60.00"], ["Lamp", "40.00"])
    assert fix(env("60.00", "", "", "60.00"), page) == ("", "", "", "")


def test_a_credit_is_not_a_tax():
    md = html(["Subtotal", "$50.00"], ["Credit", "$0.00"], ["Total", "$50.00"])
    assert fix(env("$50.00", "", "$0.00", "$50.00"), md) == ("$50.00", "", "", "$50.00")


def test_discount_mentioned_only_in_a_description():
    items = [("Kettle, price includes discount of 5.00", "45.00"), ("Mug", "4.00")]
    md = html(*items, ["Total", "49.00"])
    assert fix(env("", "5.00", "", "49.00"), md, items)[1] == ""


@pytest.mark.parametrize("md, values", [
    # everything already right, tax-inclusive subtotal included
    ("Subtotaal € 121,00\nBTW 21% € 21,00\nTotaal € 121,00", ("€ 121,00", "", "€ 21,00", "€ 121,00")),
    # an earlier balance is part of what is due, not of this invoice
    ("Subtotal $90.00\nTax $9.00\nTotal $99.00\nPrevious balance $50.00\nTotal due $149.00",
     ("$90.00", "", "$9.00", "$99.00")),
    # several tax lines have no single printed figure
    ("Subtotal $90.00\nState tax $5.00\nCity tax $4.00\nTotal $99.00", ("$90.00", "", "$5.00 + $4.00", "$99.00")),
    # a misread subtotal that disagrees with the rest
    ("Subtotal 987654.00\nTax 9.00\nTotal 99.00", ("90.00", "", "9.00", "99.00")),
    # labels in a language the lists do not cover
    ("Suma częściowa 90,00\nPodatek 9,00\nRazem 99,00", ("90,00", "", "9,00", "99,00")),
    # an unfamiliar label on the final figure
    ("Total 100.00\nAmount chargeable 118.00", ("", "", "", "118.00")),
    # an unlisted charge between two totals
    ("Total 100.00\nEngraving 10.00\nGrand total 110.00", ("", "", "", "110.00")),
    # a local tax name next to a credit of the same size
    ("Subtotal 50.00\nLakeside tax 0.00\nCredit 0.00\nTotal 50.00", ("50.00", "", "0.00", "50.00")),
    # a registration number is not a tax amount
    ("VAT 123456789\nTotal 100.00", ("", "", "", "100.00")),
])
def test_nothing_changes(md, values):
    assert fix(env(*values), md) == values


def test_single_line_invoice_without_labels_is_left_alone():
    values = ("75.00", "", "", "75.00")
    assert fix(env(*values), html(["Survey", "75.00"]), [("Survey", "75.00")]) == values


def test_output_is_always_printed_text_and_input_is_not_modified():
    e = env("", "", "", "")
    md = "Subtotal: USD 1 200,00\nTax: USD 120,00\nTotal: USD 1 320,00"
    assert fix(e, md) == ("USD 1 200,00", "", "USD 120,00", "USD 1 320,00")
    assert e == env("", "", "", "")


@pytest.mark.parametrize("given, want", [
    ("Invoice No: 2030/17", "2030/17"), ("Rechnungsnummer 5512", "5512"), ("Facture n° F-88", "F-88"),
    ("# 104", "104"), ("INVOICE-2030-5", "INVOICE-2030-5"), ("PO 77", "PO 77"), ("INV 20 31", "INV 20 31"),
    ("No12", "No12"), ("€ 45,00", ""), ("Terms for all small orders under 100", "")])
def test_invoice_number(given, want):
    assert _number(given) == want


@pytest.mark.parametrize("given, want", [
    ("Date: 3 May 2030", "3 May 2030"), ("Rechnungsdatum 03.05.2030", "03.05.2030"),
    ("Factuurdatum: 3 mei 2030", "3 mei 2030"), ("May 3, 2030", "May 3, 2030"),
    ("3 de mayo de 2030", "3 de mayo de 2030"), ("Lunes 3 de mayo", "Lunes 3 de mayo")])
def test_invoice_date(given, want):
    assert _date(given) == want


def test_empty_page_and_missing_keys():
    assert repair_envelope({}, [], [], "") == {}
    assert repair_envelope(env(), [], [], "") == env()


def test_a_runaway_line_is_ignored_quickly():
    md = "word 12.5 " * 2000 + "\n" + "a " * 10000 + "\nTotal 100.00"
    assert fix(env(), md)[3] == "100.00"
