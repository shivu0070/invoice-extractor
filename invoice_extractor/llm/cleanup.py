"""Two repairs to the model's table, in code because prompt text is not free on a 3B.

`restore_columns` - a table whose first heading is blank, or whose heading spans two columns, has
more cells per row than the model reported headings. Trimming each row to the headings then cut
off the last cell, which is usually the line amount. The page's own HTML has the full row. Two
more faults are repaired on the way: a text cell the model cut short or left out, items it skipped
(`_restore_rows`), and two columns
the OCR ran together (`_split_cells` when the values are fused too, `_name_extra` when only the
headings are).

`drop_footer` - totals printed inside the table's ruling come back as line items. Only rows at the
end are ever removed, and only from the first one that is unmistakably a total.
"""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser

from ..core.numbers import parse_number

# ------------------------------------------------------------------ columns


class _Tables(HTMLParser):
    """Every `<table>` as `(header_row_count, grid)`, with colspan and rowspan filled in."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[tuple[int, list[list[str]]]] = []
        self.rows = None
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.rows = []
        elif self.rows is None:
            return
        elif tag == "tr":
            self.rows.append([])
        elif tag in ("td", "th") and self.rows:
            a = dict(attrs)
            span = [int(a[k]) if (a.get(k) or "").isdigit() else 1 for k in ("colspan", "rowspan")]
            self.cell = [tag, min(span[0], 50), min(span[1], 200), ""]
            self.rows[-1].append(self.cell)
        elif tag == "br" and self.cell:
            self.cell[3] += " "

    def handle_data(self, data):
        if self.cell:
            self.cell[3] += data

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self.cell = None
        elif tag == "table" and self.rows is not None:
            self.tables.append(self._grid(self.rows))
            self.rows = self.cell = None

    @staticmethod
    def _grid(rows):
        grid, carry, n_head = [], {}, 0
        for i, row in enumerate(rows):
            out, cells = [], iter(row)
            is_head = i == n_head and row and all(c[0] == "th" for c in row)
            if n_head and not is_head and sum(c[1] for c in row) == len(grid[0]):
                # The row has a cell for every heading, so a rowspan from above adds no column;
                # at most it supplies the text of the empty cell written in its place.
                at = 0
                for cell in row:
                    if cell[1] == 1 and not cell[3].strip() and carry.get(at, (0, ""))[0]:
                        cell[2:] = carry[at]
                    at += cell[1]
                carry = {}
            while True:
                if carry.get(len(out), (0, ""))[0]:
                    left, text = carry[len(out)]
                    carry[len(out)] = (left - 1, text)
                    out.append(text)
                    continue
                cell = next(cells, None)
                if cell is None:
                    break
                _, cols, down, text = cell
                text = " ".join(text.split())
                for _ in range(cols):
                    carry[len(out)] = (down - 1, text)
                    out.append(text)
            if is_head:
                n_head += 1
            grid.append(out)
        return n_head, grid


def _key(v: str) -> str:
    return re.sub(r"\W", "", html.unescape(v)).upper()


def _within(row: list[str], source: list[str]) -> bool:
    """Every value of `row` appears in `source`, in the same order."""
    want = [k for k in map(_key, row) if k]
    have = iter(map(_key, source))
    return bool(want) and all(w in have for w in want)


def _heads(head_rows: list[list[str]], width: int) -> list[str]:
    parts = [[h[c] for h in head_rows if c < len(h) and h[c]] for c in range(width)]
    return [" ".join(dict.fromkeys(p)) for p in parts]


def _words(v: str) -> str:
    return " " + " ".join(re.findall(r"[^\W_]+", v.casefold())) + " "


def _complete(columns, rows, tables):
    """Fill in a text cell the model cut short or left out, where the page has a table with these
    same headings and a single row that agrees on every other cell."""
    out = [list(r) for r in rows]
    for n_head, grid in tables:
        if not n_head or [*map(_key, _heads(grid[:n_head], len(grid[0])))] != [*map(_key, columns)]:
            continue
        for r in out:
            found = set()
            for i in range(n_head, len(grid)):
                page = grid[i]
                if len(page) != len(r):
                    continue
                off = [c for c in range(len(r)) if _key(r[c]) != _key(page[c])]
                if not off:
                    found = set()
                    break
                c = off[0]
                if len(off) > 1 or _IS_TOTAL.fullmatch(r[c].strip(" *")) or not any(
                        _key(v) for j, v in enumerate(r) if j != c):
                    continue
                # A blank under the same text is a rowspan printed once, not a lost value.
                cut = _words(r[c]) in _words(page[c]) if _key(r[c]) else (
                    i == n_head or page[c] != (grid[i - 1] + [""] * len(r))[c])
                if cut and re.search(r"[^\W\d_]{2}", r[c] or page[c]):
                    found.add((c, page[c]))
            if len(found) == 1:
                c, text = found.pop()
                r[c] = text
    return out


# Two headings run together are told apart by what each is about - a percentage, a quantity or
# money - and only when the values below, in every row, are of those same two kinds.
_NUM = r"-?\d+(?:[.,'’]\d+)*"
_CUR = (r"(?:[$€£¥₹₽₩₺₫฿₱₦]|(?:EUR|USD|GBP|INR|CHF|JPY|CNY|AUD|CAD|NZD|SGD|HKD|SEK|NOK|DKK|PLN|CZK|"
        r"HUF|RON|TRY|BRL|MXN|ZAR|AED|SAR|KES|TZS|Rs|kr|zł|Kč|Ft|RM|TSh|KSh)\b\.?)")
_KIND = {
    "percent": rf"{_NUM}\s?%",
    "quantity": rf"{_NUM}(?:\s?(?!{_CUR})[^\W\d_]{{1,10}}\b\.?)?(?!\s?[%\w])",
    "money": rf"-?(?:{_CUR}\s?){{0,2}}-?(?:\d{{1,3}}(?:[ \u00a0]\d{{3}})+(?:[.,]\d+)?|{_NUM})"
             rf"(?:\s?{_CUR})?(?!\s?%)",
}
_RATE = re.compile(r".*%.*|rate|satz|taux|tasa|tipo|aliquota|tarief|sats|stawka|税率", re.I)
_PURE = {
    "percent": re.compile(r"%?(?:tax(?:es)?|vat|gst|[isc]gst|hst|tva|btw|iva|ust|mwst|steuer|"
                          r"umsatzsteuer|mehrwertsteuer|moms|mva|dph|kdv|disc|discount|rabatt|"
                          r"remise|korting|descuento|dto|sconto|desconto|税率)?%?", re.I),
    "quantity": re.compile(r"qty|quantity|qté|quantité|menge|anzahl|aantal|hoeveelheid|cantidad|"
                           r"cant|quantità|quantidade|qtd|antal|antall|ilość|množství|adet|数量",
                           re.I),
}
_PRICE = re.compile(r"(?:\w*(?:preis|prijs|pris)|price|prix|precio|prezzo|preço|cena|cost|rate|単価)",
                    re.I)
_AMOUNT = re.compile(r"(?:\w*(?:betrag|bedrag|belopp|beløp)|amount|amt|montant|importe|importo|valor|"
                     r"value|total|totaal|totale|summe|gesamt|kwota|金額)", re.I)
#: A heading never ends on one of these, so "Price incl." + "VAT" is one heading.
_JOINS = re.compile(r"(?:in[ck]l|e[xi][ck]?[ck]l|zzgl|including|excluding|inclusive|exclusive|with|without|"
                    r"before|after|plus|ex|hors|sans|avec|con|sin|senza|com|sem|met|zonder|mit|ohne|"
                    r"med|utan|uten|per|pro|par|por|of|on|for|de|du|von|van|and|or|und|et|y|e|en)?",
                    re.I)


def _pure(words: list[str], kind: str) -> bool:
    return any(_PURE[kind].fullmatch(w) for w in words) and all(
        _PURE[kind].fullmatch(w) or kind == "percent" and _RATE.fullmatch(w) for w in words)


def _cuts(heading: str):
    """Every `(left, right, left kind, right kind)` the heading can be cut into."""
    printed = heading.split()
    words = [re.sub(r"[^\w%]", "", w) for w in printed]

    def kinds(side, other, beside):
        for kind in _PURE:
            if _pure(side, kind) and not _pure(side + [beside], kind):
                yield kind
        # "Tax amount" and "Total quantity" are one heading; "Tax % Amount" and "Tax Amount incl. tax" are two.
        if any(map(_PRICE.fullmatch, side)) or any(map(_AMOUNT.fullmatch, side)) and (
                any(map(_RATE.fullmatch, other))
                or {w.casefold() for w in side} & {w.casefold() for w in other}):
            yield "money"

    for i in range(1, len(words)):
        left, right = words[:i], words[i:]
        if _JOINS.fullmatch(left[-1]) or _JOINS.fullmatch(right[0]):
            continue
        for a in kinds(left, right, right[0]):
            for b in kinds(right, left, left[-1]):
                if a != b:
                    yield " ".join(printed[:i]), " ".join(printed[i:]), a, b


def _name_extra(heads: list[str], rows: list[list[str]]) -> list[str]:
    """Headings for rows one cell wider: the one heading that is really two, by the values under
    it. Without exactly one such reading the last column stays unnamed."""
    items = drop_footer(rows, {})

    def fits(c, kind):
        cells = [r[c] for r in items if r[c]]
        return bool(cells) and all(re.fullmatch(_KIND[kind], v) for v in cells)

    found = [heads[:c] + [left, right] + heads[c + 1:] for c, h in enumerate(heads)
             for left, right, a, b in _cuts(h) if fits(c, a) and fits(c + 1, b)]
    return found[0] if len(found) == 1 else heads + [""]


def _split_cells(columns, rows):
    """Split a column whose heading is two headings and whose every value is two values."""
    n_items = len(drop_footer(rows, {}))
    rows = [r for r in rows if any(c.strip() for c in r)]
    for c in reversed(range(len(columns))):
        found = []
        for left, right, a, b in _cuts(columns[c]):
            pair = re.compile(rf"({_KIND[a]})\s+({_KIND[b]})(?:\s+|$)")
            split = []
            for i, r in enumerate(rows):
                v = r[c].strip()
                # Several printed lines in one cell are several pairs: "5% 10.00 5% 12.00".
                if v and re.fullmatch(rf"(?:{pair.pattern})+", v) and not (
                        re.fullmatch(_KIND["money"], v)):
                    split.append([" ".join(m[k] for m in pair.finditer(v)) for k in (1, 2)])
                elif v and i < n_items:
                    break
                else:                    # blank, or a footer figure, which is money
                    split.append([v, ""] if a == "money" else ["", v])
            if len(split) == len(rows) and any(all(s) for s in split[:n_items]):
                found.append((left, right, split))
        if len(found) == 1:
            left, right, split = found[0]
            columns = columns[:c] + [left, right] + columns[c + 1:]
            rows = [r[:c] + s + r[c + 1:] for r, s in zip(rows, split)]
    return columns, rows


def restore_columns(columns: list[str], rows: list[list[str]], md: str) -> tuple[list, list]:
    """The table with its columns as the page has them; unchanged unless a repair is certain."""
    if not any(any(r) for r in rows):
        return columns, rows
    parser = _Tables()
    parser.feed(md)
    columns, rows = _widen(columns, rows, parser.tables)
    rows = _restore_rows(columns, _complete(columns, rows, parser.tables), parser.tables)
    return _split_cells(columns, rows)


def _restore_rows(columns, rows, tables):
    """Put back items the model skipped, as it does on long tables.

    Only from a table with these same headings in which every row the model did return is found, in
    order; and only rows that fill every column all of those fill, so a section heading or a note
    is not taken for an item.
    """
    filled = [r for r in rows if any(r)]
    items = drop_footer(filled, {})
    always = [c for c in range(len(columns)) if all(r[c].strip() for r in items)]
    if len(items) < 2 or len(always) < 2:
        return rows
    for n_head, grid in tables:
        if not n_head or [*map(_key, _heads(grid[:n_head], len(grid[0])))] != [*map(_key, columns)]:
            continue
        body, used, at = grid[n_head:], {}, 0
        for r in filled:
            at = next((i for i in range(at, len(body))
                       if [*map(_key, body[i])] == [*map(_key, r)]), -1) + 1
            if not at:
                break
            used[at - 1] = r
        if len(used) != len(filled):
            continue
        out, ended = [], False
        for i, page in enumerate(body):
            label = _label(page).strip()
            total = bool(_IS_TOTAL.fullmatch(label) or _BELOW.match(label))
            if i in used:
                out.append(used[i])
            # The same words in neighbouring columns are one cell across them: a section title.
            elif not ended and not total and len(page) == len(columns) and all(
                    page[c].strip() for c in always) and not any(
                    a == b and re.search(r"[^\W\d_]{2}", a) for a, b in zip(page, page[1:])):
                out.append(page)
            ended = ended or total and i > max(used)
        return out
    return rows


def _widen(columns, rows, tables):
    """The full table from the page when the model's version is too narrow, else unchanged."""
    filled = [r for r in rows if any(r)]
    for n_head, grid in tables:
        body = grid[n_head:]
        width = max((len(r) for r in body), default=0)
        if not n_head or width <= len(columns):
            continue
        out, at = [], 0
        for r in filled:
            at = next((i for i in range(at, len(body)) if _within(r, body[i])), -1) + 1
            if not at:
                break
            out.append(body[at - 1])
        if len(out) != len(filled):
            continue
        named = max(map(len, grid[:n_head]))
        heads = _heads(grid[:n_head], width)
        if named == width - 1 and all(len(r) == width for r in out):
            heads = _name_extra(heads[:named], out)
        return heads, [(r + [""] * width)[:width] for r in out]
    return columns, rows


# ------------------------------------------------------------------ footer

#: Opens a totals line: ordinary accounting words, not only those on the samples.
_TOTAL = (r"(?:sub|sous|grand|net|gross|invoice|order)?[\s-]*tota(?:le|al|l)|subtotaa?l|subtotale|"
          r"(?:zwischen|gesamt|end|netto|brutto)?summe|gesamt\w*|(?:rechnungs|netto|brutto|end)betrag|"
          r"nettobedrag|factuurbedrag|te betalen|zu zahlen\w*|zahlbetrag|amount (?:due|payable)|"
          r"net [àa] payer|montant (?:total|net)|base imponible|imponibile|importe (?:total|neto)|"
          r"valor total|totaal\w*|balance|合計|小計")
_TAX = (r"(?:sales |incl\w*\.? |zzgl\.? |plus )?(?:tax|vat|[isc]?gst|hst|pst|qst|tva|btw|iva|ust|mwst|"
        r"umsatzsteuer|mehrwertsteuer|impuestos?|imposta|imposto)")
_FILLER = (r"due|amount|invoice|this|for|before|after|excl|incl|excluding|including|tax|vat|"
           r"eur|usd|inr|gbp|chf|ht|ttc|tva|btw|iva|facture|factura|fattura|factuur|gesamt|lieferungen|"
           r"imponibile|imponible|ust|mwst|netto|brutto|neto|hors|taxes|toutes|comprises|inkl|exkl|zzgl|btw|payable|"
           r"if|any|total")
#: The whole label is about a total: "Total HT :", "Summe Lieferungen Ust 19 %". A product whose
#: name merely starts with the word, such as "Total station rental", does not match.
_IS_TOTAL = re.compile(rf"(?:{_TOTAL})(?:[\W\d_]|\b(?:{_FILLER})\b)*", re.I)
#: Enough for a row that already sits below a total.
_BELOW = re.compile(rf"(?:{_TOTAL}|{_TAX}|previous balance|credit|discount|payment|paid|"
                    r"shipping|freight|postage|delivery|rounding|versand\w*|verzend\w*|"
                    r"frais de port|port|env[ií]o|spedizione|rabatt|remise|korting|descuento|"
                    r"sconto|acompte|anzahlung|deposit)\b", re.I)


def _label(row: list[str]) -> str:
    return next((c.strip(" *") for c in row if re.search(r"[^\W\d_]{2}", c)
                 and not re.fullmatch(r"\W*(?:[A-Za-z]{1,3}\W*)?[\d.,' ]+[^\w%]*(?:[A-Za-z]{1,3})?", c)),
                "")


def _figure(row: list[str]) -> float | None:
    values = [parse_number(c) for c in row if c and "%" not in c]
    return next((v for v in reversed(values) if v is not None), None)


def drop_footer(rows: list[list[str]], envelope: dict) -> list[list[str]]:
    rows = [r for r in rows if any(c.strip() for c in r)]
    known = {parse_number(envelope.get(k, "")) for k in ("subtotal", "total")} - {None}
    for i in range(1, len(rows)):
        label, fig = _label(rows[i]), _figure(rows[i])
        if label:
            opens = bool(_IS_TOTAL.fullmatch(label))
        else:                            # the label was lost, so the figure must prove it
            opens = bool(_label(rows[0])) and fig is not None and fig in known
        if not opens:
            continue
        seen = {_figure(r) for r in rows[i:i + 1]} | known | {0.0}
        # A section subtotal is followed by more items; the footer is not.
        if all(_BELOW.match(_label(r)) or _figure(r) in seen for r in rows[i + 1:]):
            return rows[:i]
    return rows
