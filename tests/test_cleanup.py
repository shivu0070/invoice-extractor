"""Each case is a layout that went wrong on a published sample invoice."""
import pytest

from invoice_extractor.llm.cleanup import drop_footer, restore_columns

ITEMS = [["Bolt", "1", "60.00"], ["Nut", "2", "40.00"]]


@pytest.mark.parametrize("footer", [
    [["Sub Total", "", "100.00"], ["Credit", "", "0.00"], ["Total", "", "100.00"]],
    [["Total HT :", "", "100,00 €"], ["TVA 20% :", "", "20,00 €"], ["Total TTC :", "", "120,00 €"]],
    [["Summe Lieferungen Ust 19 %", "", "100,00"], ["Umsatzsteuer 19 %", "", "19,00"],
     ["Rechnungsbetrag gesamt", "", "119,00"]],
    [["", "", ""], ["TOTAL", "", "100.00"], ["", "", ""]],
    [["Zwischensumme", "", "100,00"], ["Versandkosten", "", "5,00"], ["MwSt. 19%", "", "19,95"],
     ["Endbetrag", "", "124,95"]],
    [["Sous-total HT", "", "100,00"], ["Frais de port", "", "5,00"], ["Net à payer", "", "126,00"]],
    [["Base imponible", "", "100,00"], ["IVA 21%", "", "21,00"], ["Total factura", "", "121,00"]],
    [["Totale imponibile", "", "100,00"], ["IVA 22%", "", "22,00"], ["Totale", "", "122,00"]],
    [["", "3", "100.00"]],                                    # the label itself was lost
    [["SUB TOTAL", "", "100.00"], ["WHOLE ORDER EXPENSES", "", "100.00"]],
])
def test_totals_are_not_line_items(footer):
    assert drop_footer(ITEMS + footer, {"subtotal": "100.00"}) == ITEMS


@pytest.mark.parametrize("rows", [
    ITEMS + [["Total station rental", "1", "75.00"]],
    ITEMS + [["Tax consulting", "1", "75.00"]],
    ITEMS + [["Shipping", "1", "5.00"]],
    ITEMS + [["", "1", "75.00"]],                             # unlabelled, matches no total
    ITEMS + [["Subtotal", "", "100.00"], ["Washer", "1", "3.00"]],   # a section subtotal
    [["Total care plan", "1", "100.00"]],
    [["", "", "100.00"]],
])
def test_real_rows_are_kept(rows):
    assert drop_footer(rows, {"total": "100.00"}) == rows


def test_blank_heading_does_not_cut_off_the_amount():
    md = ("<table><tr><th></th><th>Net</th><th>Gross</th></tr>"
          "<tr><td>Plan &amp; line</td><td>24.99</td><td>29.99</td></tr></table>")
    assert restore_columns(["Net", "Gross"], [["Plan & line", "24.99"]], md) == (
        ["", "Net", "Gross"], [["Plan & line", "24.99", "29.99"]])


def page(rows, head=("Item", "Qty", "Amount")):
    cells = lambda tag, r: "<tr>" + "".join(f"<{tag}>{v}</{tag}>" for v in r) + "</tr>"
    return "<table>" + cells("th", head) + "".join(cells("td", r) for r in rows) + "</table>"


LONG = [[f"Part {i}", str(i), f"{i}.00"] for i in range(1, 9)]


@pytest.mark.parametrize("kept", [LONG[:5], LONG[3:], LONG[::2]])
def test_items_the_model_skipped_come_back(kept):
    footer = [["Total", "", "36.00"], ["Bank", "1", "5555"]]
    assert restore_columns(["Item", "Qty", "Amount"], kept, page(LONG + footer))[1] == LONG


def test_repeated_items_are_all_restored():
    rows = LONG[:3] * 3
    assert restore_columns(["Item", "Qty", "Amount"], rows[:4], page(rows))[1] == rows


@pytest.mark.parametrize("skipped", [
    ["Hardware", "", ""], ["Subtotal", "2", "3.00"], ["Includes fitting", "", "0.00"], ["", "", ""]])
def test_a_skipped_row_that_is_not_an_item_stays_out(skipped):
    got = restore_columns(["Item", "Qty", "Amount"], LONG[:4], page(LONG[:2] + [skipped] + LONG[2:4]))
    assert got[1] == LONG[:4]


def test_a_section_title_across_the_table_stays_out():
    md = page(LONG[:4]).replace("<tr><td>Part 3", '<tr><td colspan="3">Labour</td></tr><tr><td>Part 3')
    assert restore_columns(["Item", "Qty", "Amount"], LONG[:4], md)[1] == LONG[:4]


def test_nothing_is_added_when_a_row_is_not_on_the_page():
    rows = LONG[:3] + [["Part 9", "9", "9.99"]]
    assert restore_columns(["Item", "Qty", "Amount"], rows, page(LONG))[1] == rows


def test_heading_over_two_columns():
    md = ('<table><thead><tr><th>Item</th><th colspan="2">IGST</th><th>Amount</th></tr>'
          "<tr><th></th><th>%</th><th>Amt</th><th></th></tr></thead>"
          "<tr><td>Fee</td><td>18%</td><td>18.00</td><td>100.00</td></tr></table>")
    assert restore_columns(["Item", "IGST", "Amount"], [["Fee", "18%", "18.00"]], md) == (
        ["Item", "IGST %", "IGST Amt", "Amount"], [["Fee", "18%", "18.00", "100.00"]])


def test_a_table_that_already_fits_or_is_not_found_is_untouched():
    md = "<table><tr><th>A</th><th>B</th><th>C</th></tr><tr><td>1</td><td>2</td><td>3</td></tr></table>"
    for cols, rows in ((["A", "B", "C"], [["1", "2", "3"]]), (["A", "B"], [["9", "8"]])):
        assert restore_columns(cols, rows, md) == (cols, rows)
    assert restore_columns(["A"], [["1"]], "| A |\n|---|\n| 1 |") == (["A"], [["1"]])


def table(heads, rows):
    line = lambda tag, cells: "<tr>" + "".join(f"<{tag}>{c}</{tag}>" for c in cells) + "</tr>"
    return "<table>" + line("th", heads) + "".join(line("td", r) for r in rows) + "</table>"


@pytest.mark.parametrize("heading, cells, heads, split", [
    ("VAT Unit price", ["20% £5.00", "", "0% £1,200.00"], ["VAT", "Unit price"],
     [["20%", "£5.00"], ["", ""], ["0%", "£1,200.00"]]),
    ("MwSt. Preis inkl. MwSt.", ["19 % 1.250,00 EUR", "7 % 3,50 EUR"],
     ["MwSt.", "Preis inkl. MwSt."], [["19 %", "1.250,00 EUR"], ["7 %", "3,50 EUR"]]),
    ("Taux TVA Montant", ["20 % 1 335,00 €", "5,5 % 12,00 €"], ["Taux TVA", "Montant"],
     [["20 %", "1 335,00 €"], ["5,5 %", "12,00 €"]]),
    ("Cantidad Precio", ["3 $4.00", "12 cajas $150.00"], ["Cantidad", "Precio"],
     [["3", "$4.00"], ["12 cajas", "$150.00"]]),
    ("Unit price Discount", ["80.00 5%", "9.50 10%"], ["Unit price", "Discount"],
     [["80.00", "5%"], ["9.50", "10%"]]),
    ("Tax % Amount", ["5% 10.00 5% 12.00", "8% 3.00"], ["Tax %", "Amount"],
     [["5% 5%", "10.00 12.00"], ["8%", "3.00"]]),
])
def test_two_columns_fused_into_one(heading, cells, heads, split):
    rows = [[f"Item {c}", v] for c, v in zip("ABC", cells)]
    assert restore_columns(["Item", heading], rows, "") == (
        ["Item"] + heads, [[r[0]] + s for r, s in zip(rows, split)])


def test_a_footer_does_not_stop_the_split():
    rows = [["Bolt", "20% 5.00"], ["Total", "5.00"]]
    assert restore_columns(["Item", "VAT Unit price"], rows, "") == (
        ["Item", "VAT", "Unit price"], [["Bolt", "20%", "5.00"], ["Total", "", "5.00"]])


@pytest.mark.parametrize("heading, cells", [
    ("VAT Unit price", ["20% 5.00", "7.00"]),                 # one row holds a single value
    ("VAT Unit price", ["20% 5.00", "20% on request"]),
    ("Tax amount", ["9% 5.00", "9% 7.00"]),                   # one heading: rate and tax charged
    ("Montant TVA", ["5,00 20%", "7,00 20%"]),
    ("Price incl. VAT", ["5.00 20%", "7.00 20%"]),
    ("Preis pro Menge", ["5,00 2", "7,00 3"]),
    ("Tax rate", ["9% 5.00", "9% 7.00"]),
    ("支払金額 （税抜き）", ["8% 2,000", "10% 600"]),
    ("Qty Price", ["1 335,00", "2 150,00"]),                  # a space may group thousands
    ("Notes", ["5% 10.00", "5% 12.00"]),
    ("VAT Unit price", ["", ""]),
])
def test_one_column_stays_one(heading, cells):
    columns, rows = ["Item", heading], [[f"Item {c}", v] for c, v in zip("AB", cells)]
    assert restore_columns(columns, rows, "") == (columns, rows)


@pytest.mark.parametrize("heads, rows, want", [
    (["Artikel", "Preis", "Rabatt Menge", "Summe"],
     [["Rohr", "4,00", "10 %", "2 Stk", "7,20"], ["Ventil", "9,00", "", "1 Stk", "9,00"]],
     ["Artikel", "Preis", "Rabatt", "Menge", "Summe"]),
    (["Item", "Qty Unit price", "Total"], [["Pipe", "2", "5.00", "10.00"]],
     ["Item", "Qty", "Unit price", "Total"]),
    # Nothing says which heading is missing, so no heading is guessed.
    (["Item", "Order quantity", "Total"], [["Pipe", "2", "5.00", "10.00"]],
     ["Item", "Order quantity", "Total", ""]),
    (["Item", "Total quantity", "Total"], [["Pipe", "2", "5.00", "10.00"]],
     ["Item", "Total quantity", "Total", ""]),
    (["Item", "VAT Quantity", "Total"], [["Pipe", "2", "20%", "10.00"]],
     ["Item", "VAT Quantity", "Total", ""]),
])
def test_two_headings_over_separate_cells(heads, rows, want):
    got = restore_columns(heads, [r[:len(heads)] for r in rows], table(heads, rows))
    assert got == (want, rows)


@pytest.mark.parametrize("first, want", [("", "Hosting, May"), ("Backup", "Backup")])
def test_heading_whose_rowspan_runs_into_a_full_row(first, want):
    md = ('<table><tr><th rowspan="2">Hosting, May</th><th>Net</th><th>Gross</th></tr>'
          f"<tr><td>{first}</td><td>10.00</td><td>12.00</td></tr>"
          "<tr><td></td><td>3.00</td><td>4.00</td></tr></table>")
    heads = ["Hosting, May", "Net", "Gross"]
    assert restore_columns(heads, [[first, "10.00", "12.00"], ["", "3.00", "4.00"]], md) == (
        heads, [[want, "10.00", "12.00"], ["", "3.00", "4.00"]])


HEADS = ["Ref", "Description", "Price"]


def test_text_the_model_cut_short_is_completed():
    page = [["1", "[K-7] Lamp<br>warm white", "5.00"], ["2", "Cable", "3.00"]]
    assert restore_columns(HEADS, [["1", "Lamp", "5.00"], ["2", "", "3.00"]],
                           table(HEADS, page)) == (
        HEADS, [["1", "[K-7] Lamp warm white", "5.00"], ["2", "Cable", "3.00"]])


@pytest.mark.parametrize("row, page", [
    (["1", "Lamp", "5.00"], [["1", "Lampshade", "5.00"]]),                 # another word
    (["1", "Lamp", "5.00"], [["1", "Lamp red", "6.00"]]),                  # another figure
    (["", "Lamp", "5.00"], [["", "Lamp red", "5.00"], ["", "Lamp blue", "5.00"]]),
    (["", "Lamp", "5.00"], [["", "Lamp red", "5.00"], ["", "Lamp", "5.00"]]),
    (["1", "Lamp", "5.00"], [["1", "Lamp", "5.00 6.00"]]),                 # not a text cell
    (["1", "", "5.00"], [["1", "12", "5.00"]]),
    (["", "Total", "5.00"], [["", "Total payable within a week", "5.00"]]),
])
def test_text_is_not_completed_without_one_sure_match(row, page):
    assert restore_columns(HEADS, [row], table(HEADS, page)) == (HEADS, [row])


def test_a_rowspan_printed_once_is_not_repeated():
    md = ('<table><tr><th>Order</th><th>Item</th><th>Price</th></tr><tr><td rowspan="2">Spring</td>'
          "<td>Bolt</td><td>1.00</td></tr><tr><td>Nut</td><td>2.00</td></tr></table>")
    rows = [["Spring", "Bolt", "1.00"], ["", "Nut", "2.00"]]
    assert restore_columns(["Order", "Item", "Price"], rows, md) == (["Order", "Item", "Price"], rows)
