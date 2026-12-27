"""Subtotal, discount, tax and total, checked against the labels printed on the page.

A 3B model puts a rate where the tax amount belongs, a line amount where the subtotal belongs, or
fills a field the page never prints. The page says which figure is which twice over: by its label,
and by subtotal + tax - discount + charges = total. A field changes only on that evidence, and only
to a figure copied from the page; nothing here computes a value for output.
"""
from __future__ import annotations

import re
import unicodedata
from html.parser import HTMLParser
from itertools import product

from ..core.checks import TOLERANCE
from ..core.numbers import parse_number

# ------------------------------------------------------------------ labels


def _words(text: str) -> frozenset:
    return frozenset(text.split())


_SUB = _words("subtotal subtotals subtotaal subtotale zwischensumme nettosumme nettobetrag "
              "warenwert grondslag imponibile bemessungsgrundlage taxable imponible tributavel")
_SUM = _words("total totals totaal totale totaux summe gesamt gesamtsumme gesamtbetrag endbetrag "
              "endsumme rechnungsbetrag rechnungssumme factuurbedrag factuurtotaal bruttobetrag "
              "bruttosumme eindtotaal")
_TAX = _words("tax taxes vat gst hst pst qst cgst sgst igst utgst tva tps tvq btw mwst ust "
              "umsatzsteuer mehrwertsteuer steuer steuern steuerbetrag iva igic imposta imposte "
              "impuesto impuestos imposto impostos ht ttc htva")
_EXCL = _words("excl excluding exclusive exclusief excluded exkl ohne before without hors ht htva "
               "sin sem senza esclusa escluso zonder avant vor voor antes excluido")
_INCL = _words("incl including inclusive inclusief included inkl inklusive mit with after compris "
               "comprise comprises ttc avec con com compresa incluido incluidos inclusa")
_NET = _words("net netto nett neto liquido")
_GROSS = _words("gross brutto bruto brut lordo")
_DISCOUNT = _words("discount discounts rabatt nachlass remise reduction korting descuento "
                   "descuentos sconto sconti desconto descontos rebate")
_CHARGE = _words("shipping freight handling delivery postage insurance versand versandkosten fracht "
                 "lieferkosten porto livraison port transport verzendkosten bezorgkosten envio "
                 "gastos flete spedizione trasporto frete surcharge")
_PAID = _words("credit credits payment payments paid prepaid deposit advance anzahlung bezahlt "
               "gezahlt acompte paye voldaan betaald pagado anticipo pagato acconto pago")
_DUE = _words("due balance payable pay payer zahlen zahlbar zahlbetrag betalen pagar pagare saldo "
              "outstanding owing")
_AMOUNT = _words("amount amounts montant betrag bedrag importe importo valor value")
_INVOICE = _words("invoice facture rechnung factuur factura fattura fatura")
#: Words that do not change what a label means. Any word outside these lists leaves the label
#: unclassified, so a product called "Total station rental" is never read as a total.
_FILLER = _words("a the of for on in to this your all if any and or plus made grand final general sales "
                 "order state federal provincial central local zu te da de des du der die das den di do "
                 "del la le les el il l et und en e y toutes zzgl zuzuglich frais charge charges "
                 "cost costs base eur euro euros usd gbp chf cad aud inr nzd")
_GOODS = _words("goods merchandise waren lieferungen leistungen marchandises goederen mercancias "
                "merce merci mercadorias")
_KNOWN = frozenset().union(_SUB, _SUM, _TAX, _EXCL, _INCL, _NET, _GROSS, _DISCOUNT, _CHARGE, _PAID,
                           _DUE, _AMOUNT, _INVOICE, _FILLER, _GOODS)
_RATE = re.compile(r"\d+(?:[.,]\d+)?\s*%")


def _role(label: str) -> str:
    """Which figure a label announces, or "" when any word of it is unfamiliar."""
    text = unicodedata.normalize("NFKD", _RATE.sub(" ", label).lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    if "%" in text:                                     # "Tax %" announces a rate
        return ""
    text = re.sub(r"\b(sub|sous)[\s-]*(?=tota)", "sub", text)
    text = re.sub(r"\b([^\W\d_])\.(?=[^\W\d_]\b)", r"\1", text)         # "T.V.A." -> "tva."
    w = set(re.findall(r"[^\W\d_]+", text))
    if not w or w - _KNOWN:
        return ""
    money = w & (_SUM | _AMOUNT)
    if w & _SUB:
        return "" if w & (_DISCOUNT | _INCL) else "subtotal"
    if w & _DISCOUNT:
        return "" if w & (_TAX | _DUE) else "discount"
    if w & _EXCL:
        return "subtotal" if w & _TAX else ""
    if w & _PAID:
        return "paid"
    if w & _DUE:
        return "due"
    if w & _CHARGE:
        return "" if w & _TAX else "charge"
    if money and w & (_NET | _GOODS):
        return "subtotal"
    if w & (_INCL | _GROSS):
        return "total" if money else ""
    if w & _TAX:
        return "tax"
    return "total" if w & _SUM or (w & _AMOUNT and w & _INVOICE) else ""


# ------------------------------------------------------------------ the page's figures

_FIG = r"(?:\d{1,3}(?:[ \u00a0'’]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d+)*)(?!\d)"
_CODE = r"(?:[A-Z][A-Za-z]{0,2}\.?|kr\.?|zł)"
_NOT_CODE = rf"(?!(?i:{'|'.join(sorted(_TAX | _DUE | _SUM | _INCL | _NET))})\b)"      # "VAT 5.00"
_MONEY = rf"(?:{_NOT_CODE}{_CODE}\s?)?[^\w%\s:]{{0,3}}\s?[^\w%\s:]{{0,3}}{_FIG}(?:\s?[^\w%\s,;:]{{1,2}}|円|元)?(?:\s?{_CODE})?"
_LONGEST = 200
_IS_MONEY = re.compile(rf"\s*{_MONEY}\s*")
_ENDS_IN_MONEY = re.compile(rf"(?P<label>.*?[^\W\d_].*?)[\s:]+(?P<value>{_MONEY})\s*")
_CURRENCY = re.compile(r"[$€£¥₹円]|[.,]\d{2}(?!\d)")


class _Reader(HTMLParser):
    """The page as tables of cells, each a list of rows, and the text lines around them."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables, self.text, self.cell, self.depth = [], [], None, 0

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.depth, self.cell = self.depth + 1, None
            self.tables.append([])
        elif self.depth and tag == "tr":
            self.tables[-1].append([])
        elif self.depth and tag in ("td", "th") and self.tables[-1]:
            span = dict(attrs).get("colspan") or ""
            self.cell = [""]
            row = self.tables[-1][-1]
            row.append(self.cell)
            row.extend([""] for _ in range(min(int(span) if span.isdigit() else 1, 50) - 1))
        elif tag in ("br", "p", "div", "li", "h1", "h2", "h3"):
            self.handle_data(" " if self.cell else "\n")

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self.cell = None
        elif tag == "table":
            self.depth, self.cell = max(0, self.depth - 1), None
        elif tag in ("p", "div", "li", "h1", "h2", "h3") and not self.depth:
            self.text.append("\n")

    def handle_data(self, data):
        if self.cell:
            self.cell[0] += data
        elif not self.depth or data.strip():
            self.text.append(data)


def _clean(text: str) -> str:
    return " ".join(re.sub(r"\*+|__|`", "", text).split())


def _read(md: str) -> tuple[list, list]:
    reader = _Reader()
    reader.feed(md)
    reader.close()
    tables = [[[_clean(c[0]) for c in r] for r in t] for t in reader.tables]
    lines, pipes = [], []
    for line in "".join(reader.text).splitlines() + [""]:
        if line.count("|") >= 2 or (pipes and "|" in line):
            cells = [_clean(c) for c in line.strip().strip("|").split("|")]
            if not all(re.fullmatch(r":?-+:?", c) for c in cells):
                pipes.append(cells)
            continue
        if pipes:
            tables.append(pipes)
            pipes = []
        if line.strip():
            lines.append(_clean(line.strip().lstrip("#>-")))
    return tables, lines


def _num(text: str) -> float | None:
    """The size of a money figure. Signs are dropped: a discount is printed with or without one."""
    if len(text) > _LONGEST or "%" in text or not _IS_MONEY.fullmatch(text):
        return None
    value = parse_number(re.sub(r"[^\d.,' ]", " ", text).strip(" .,"))
    return None if value is None else abs(value)


def _split(text: str):
    """`Label: figure` in one piece. A label is short; an OCR loop can run to thousands of characters."""
    return _ENDS_IN_MONEY.fullmatch(text) if len(text) <= _LONGEST else None


def _same(a: float, b: float) -> bool:
    return abs(a - b) <= TOLERANCE


def _one(cells: list[str]) -> str:
    """The single figure among `cells`, or "": a total row may also print a total quantity."""
    figures = [c for c in cells if _num(c) is not None]
    if len(figures) > 1:
        figures = [c for c in figures if _CURRENCY.search(c)]
    return figures[-1] if len({_num(c) for c in figures}) == 1 else ""


def _by_heading(table: list[list[str]]) -> list[tuple[str, str, str]]:
    """Figures named by their column: a net | tax | gross table, read at its totals row."""
    for at, head in enumerate(table[:3]):
        roles = {i: r for i, r in enumerate(map(_role, head)) if r in ("subtotal", "tax", "total")}
        named = list(roles.values())
        if named.count("subtotal") == 1 and named.count("total") <= 1 and len(set(named)) > 1:
            break
    else:
        return []
    body = [r for r in table[at + 1:] if len(r) == len(head)]
    picked = [r for r in body if _role(next((c for c in r if c), "")) == "total"]
    if not picked:                      # rows named by a rate alone: one rate, or rates then a sum
        if any(re.search(r"[^\W\d_]{4}", c) for r in body for c in r):
            return []
        net = next(i for i, r in roles.items() if r == "subtotal")
        values = [_num(r[net]) for r in body]
        if not values or None in values or (
                len(values) > 1 and not _same(sum(values[:-1]), values[-1])):
            return []
        picked = body
    return [(role, head[i], picked[-1][i]) for i, role in roles.items()
            if _num(picked[-1][i]) is not None]


def _labelled(tables: list, lines: list) -> dict[str, list[tuple[str, str]]]:
    """`{role: [(label, printed figure)]}` for every figure on the page with a known label."""
    found = []
    for table in tables:
        named = _by_heading(table)
        found += named
        for row in table:
            starts = [i for i, c in enumerate(row) if c and _num(c) is None and "%" not in _RATE.sub("", c)
                      and re.search(r"[^\W\d_]{2}", c)]
            for i, end in zip(starts, starts[1:] + [len(row)]):
                m = _split(row[i])
                if m and end == i + 1 and _role(m["label"]):              # "Total: 5.00" in a cell
                    found.append((_role(m["label"]), m["label"], m["value"]))
                elif not (named and _role(row[i]) == "total"):
                    found.append((_role(row[i]), row[i], _one(row[i + 1:end])))
    for line, after in zip(lines, lines[1:] + [""]):
        m = _split(line)
        if m and _role(m["label"]):
            found.append((_role(m["label"]), m["label"], m["value"]))
        elif _num(after) is not None:                                     # label above its figure
            found.append((_role(line), line, after))
    out: dict[str, list] = {}
    for role, label, value in found:
        if role and value:
            out.setdefault(role, []).append((" ".join(label.lower().split()), value.strip()))
    return out


# ------------------------------------------------------------------ repairs

_BILL = r"(?:tax\s|vat\s)?(?:invoice|rechnung|facture|factuur|factura|fattura|fatura)"
_NO = r"(?:s?nummer|number|num(?:ero|éro|ber)?|número|s?nr|no|nº|n°|n)"
_NUMBER_LABEL = re.compile(rf"(?:{_BILL}(?:\s*{_NO})?|{_NO})?(?:\s*[.:#°]+\s*|\s+)(?=\S*\d)(\S.*)", re.I)
_DATE_LABEL = re.compile(r"[^\d]*?\b(?:\w*dat(?:e|um|a)|fecha|dated|vom|du)\b[^\w]*"
                         r"(?=.*(?:\d|X{2}))(\S.*)", re.I)


def _number(value: str) -> str:
    m = _NUMBER_LABEL.fullmatch(value)
    if m:
        return m[1]
    # A heading or an amount of money is not an identifier.
    if len(re.findall(r"[^\W\d_]{2,}", value)) >= 4 or (
            re.search(r"[$€£¥₹円]", value) and _num(value) is not None):
        return ""
    return value


def _date(value: str) -> str:
    m = _DATE_LABEL.fullmatch(value)
    return m[1] if m else value


def _pick(options: list[str], test) -> str:
    """The printed figure passing `test`, when every one that passes is the same amount."""
    good = [v for v in options if test(_num(v))]
    return good[0] if len({_num(v) for v in good}) == 1 else ""


def repair_envelope(envelope: dict, columns: list[str], rows: list[dict], md: str) -> dict:
    env = dict(envelope)
    for field, fix in (("invoice_number", _number), ("invoice_date", _date)):
        if env.get(field) and len(env[field]) <= _LONGEST:
            env[field] = fix(env[field])

    tables, lines = _read(md)
    page = _labelled(tables, lines)
    # "Total", then tax, then "Grand Total": the first is the subtotal, and the sum shows it.
    if not page.get("subtotal") and page.get("tax"):
        added = {_num(v) for _, v in page["tax"]} | {sum(_num(v) for _, v in set(page["tax"]))}
        found = page.get("total", [])
        top = max((_num(v) for _, v in found), default=0)
        page["subtotal"] = [f for f in found if _num(f[1]) < top
                            and any(_same(_num(f[1]) + x, top) for x in added)]
        page["total"] = [f for f in found if f not in page["subtotal"]]
    figures = {role: [v for _, v in found] for role, found in page.items()}
    subs, totals = figures.get("subtotal", []), figures.get("total", [])
    if not totals and not figures.get("paid"):      # what is due is the total if nothing was paid
        totals = [v for v in figures.get("due", []) if _num(v)]
    now = {f: _num(env.get(f) or "") for f in ("subtotal", "discount", "tax", "total")}
    top = max([_num(v) for v in totals] + [now["total"] or 0])
    taxes = [(lab, v) for lab, v in page.get("tax", [])       # "VAT 123456789" is a registration
             if (_num(v) <= top if top else _CURRENCY.search(v))]
    tax_values = [v for _, v in taxes]

    def line_sum(value) -> bool:
        cells = [[_num(r.get(c) or "") for r in rows] for c in columns]
        return any(_same(sum(v or 0 for v in col), value) for col in cells if any(col))

    def count(value, texts) -> int:
        # Digits running into letters belong to a reference such as "ch_4T0x", not to an amount.
        return sum(_num(m) == value for text in texts
                   for m in re.findall(_FIG + "(?![A-Za-z])", str(text)))

    printed = [c for t in tables for r in t for c in r] + lines
    in_rows = [v for r in rows for v in r.values()]

    def only_in_rows(value) -> bool:
        """Every place the page prints this figure is a line item."""
        return 0 < count(value, printed) <= count(value, in_rows)

    # Every amount the printed tax, discount and charge lines can add to a subtotal.
    each = {_num(v) for v in tax_values}
    tax_sums = each | {sum(_num(v) for _, v in set(taxes))} if each else {0.0}
    offs = {0.0} | {_num(v) for v in figures.get("discount", [])}
    adds = {0.0, sum(_num(v) for _, v in set(page.get("charge", [])))}

    def fits(sub, total, tax_options=tax_sums) -> bool:
        return None not in (sub, total) and any(
            _same(sub + x - d + c, total) for x, d, c in product(tax_options, offs, adds))

    def put(field, value) -> None:
        if field in env:
            env[field], now[field] = value, _num(value)

    def labelled(value, options) -> bool:
        return value is not None and any(_same(value, _num(v)) for v in options)

    # total
    known = labelled(now["total"], totals)
    if not any(fits(_num(s), now["total"]) for s in subs):
        best = _pick(totals, lambda t: any(fits(_num(s), t) for s in subs))
        # An unlabelled total gives way when it is a line amount, a smaller subtotal or not printed.
        weak = (now["total"] is None or only_in_rows(now["total"]) or not count(now["total"], printed)
                or labelled(now["total"], subs))
        if not best and not known and weak:
            best = _pick(totals, lambda t: True)
            if labelled(now["total"], subs) and best and _num(best) < now["total"]:
                best = ""
        if best:
            put("total", best)
    if not totals and now["total"] is not None and len(rows) > 1 \
            and only_in_rows(now["total"]) and not line_sum(now["total"]):
        put("total", "")
    total = now["total"]

    # subtotal
    if now["subtotal"] is None or not (fits(now["subtotal"], total) or (
            labelled(now["subtotal"], subs) and fits(now["subtotal"], total, {0.0}))):
        best = _pick(subs, lambda s: fits(s, total))
        if not best and not labelled(now["subtotal"], subs):
            # Unproven by the sum, so only where the page offers nothing that contradicts it.
            best = _pick(subs, lambda s: total is None or (
                not taxes and s - max(offs) <= total + TOLERANCE))
        if best:
            put("subtotal", best)
    sub = now["subtotal"]
    if sub is not None and not subs:
        explained = any(figures.get(r) for r in ("tax", "discount", "charge")) and fits(sub, total)
        copied = total is not None and _same(sub, total) and labelled(sub, totals)
        a_line = len(rows) > 1 and only_in_rows(sub) and not line_sum(sub)
        if not explained and (copied or a_line):
            put("subtotal", "")

    # tax
    raw = env.get("tax") or ""
    other = [v for r in ("subtotal", "total", "due", "paid", "charge") for v in figures.get(r, [])]
    if now["tax"] is None or not labelled(now["tax"], tax_values):
        one = _pick(tax_values, lambda x: fits(now["subtotal"], total, {x}))
        if not one and None in (now["subtotal"], total) and len({lab for lab, _ in taxes}) == 1 \
                and (not raw or "%" in raw or labelled(now["tax"], other)):
            one = _pick(tax_values, lambda x: True)
        if one:
            put("tax", one)
        elif not taxes and ("%" in raw and not re.search(r"\d", _RATE.sub("", raw))
                            or 0 < count(now["tax"], printed) <= count(now["tax"], other)):
            put("tax", "")

    # discount
    off = figures.get("discount", [])
    if not env.get("discount"):
        put("discount", _pick(off, lambda d: True))
    elif not off and now["discount"] is not None and only_in_rows(now["discount"]):
        # Zero from a per-line column, or a sum mentioned inside an item's description.
        alone = any(_num(str(v)) == now["discount"] for v in in_rows)
        used = None not in (sub, total) and any(_same(sub + x - now["discount"], total) for x in tax_sums)
        if not now["discount"] or not (alone or used):
            put("discount", "")

    # The same amount the model reformatted: give back what is printed.
    flat = _clean(re.sub(r"<[^<>]*>", " ", md))
    for field, options in (("subtotal", subs), ("discount", off), ("tax", tax_values), ("total", totals)):
        if now[field] is not None and env[field] not in flat:
            put(field, _pick(options, lambda v: _same(v, now[field])) or env[field])
    return env
