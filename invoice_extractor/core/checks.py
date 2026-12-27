"""Do the figures on the page agree with each other?

The pipeline copies what is printed and never computes, so it cannot notice a misread digit, a
dropped row, or an invoice that is wrong to begin with. This adds nothing to the extraction: it
compares the figures already extracted and says when a person should look.

Three answers, never two. `not_checked` is a real outcome: guessing which column holds the money
would raise false alarms, and a reviewer who sees those stops reading the true ones.

`_signs` adds what the figures cannot show: traces a misread leaves in the shape of the result.
Every sign carries its reason, so a reviewer knows where to look.
"""
from __future__ import annotations

import html
import re
from collections import Counter
from itertools import combinations

import numpy as np

from .numbers import is_blank, parse_number

#: Rounding on each printed line can move a sum by a cent or so per row.
TOLERANCE = 0.02

_AMOUNT = re.compile(r"amount|total|importe|betrag|gesamt|montant|bedrag|totaal", re.I)
_NOT_AMOUNT = re.compile(r"tax|vat|gst|qty|quantity|discount", re.I)

_DECIMAL = re.compile(r"\D{0,4}\d[\d.,']*[.,]\d{1,3}\D{0,3}")
_CURRENCY = re.compile(r"[$€£¥₹]\s*-?\d|\d\s*[$€£¥₹]")
#: `quantity x price = amount` must hold on this share of rows before the others are doubted.
MOST = 0.6
#: No printed figure is this long. A description can be, and parsing it is slow.
MAX_FIGURE = 100


def _money(text) -> float | None:
    """A figure, or None for a blank or a percentage - a tax cell may print the rate alone."""
    if is_blank(text) or "%" in text or len(text) > MAX_FIGURE:
        return None
    return parse_number(text)


def _amount_column(columns: list[str]) -> str | None:
    """The right-most heading that names a line amount: a net column precedes its gross one."""
    for c in reversed(columns):
        if _AMOUNT.search(c) and not _NOT_AMOUNT.search(c):
            return c
    return None


def line_sum(columns: list[str], rows: list[dict]) -> float:
    """The page's line amounts added up; 0.0 when no column is known to hold them."""
    col = _amount_column(columns)
    return sum(_money(r.get(col, "")) or 0.0 for r in rows) if col else 0.0


def _plain(text: str) -> str:
    return re.sub(r"[\W_]+", "", html.unescape(re.sub(r"<[^<>]*>", " ", str(text)))).upper()


def _printed(value: str, page: str) -> bool:
    """A currency code the model added to a figure does not make the figure wrong."""
    figure = re.sub(r"\b[A-Z]{2,3}\b", "", value)
    return _plain(value) in page or (
        not re.search(r"[^\W\d_]", figure) and bool(_plain(figure)) and _plain(figure) in page)


def _odd_products(columns: list[str], rows: list[dict]) -> list[int]:
    """Rows breaking a `a x b = c` that most rows of the table keep. The columns are found by the
    arithmetic itself, so no heading has to be understood. A row with a figure where the others
    have none, such as a discount or a number of hours, has its own explanation."""
    if len(columns) < 3 or not rows:
        return []
    # A blank becomes nan. Arrays, because a wide table has tens of thousands of column triples.
    grid = np.array([[_money(r.get(c, "")) for c in columns] for r in rows], dtype=float)
    figure = ~np.isnan(grid)
    most, best = 0, None
    with np.errstate(invalid="ignore", over="ignore"):
        for a, b in combinations(range(len(columns)), 2):
            # One column of `full` and `kept` for each candidate c.
            full = (figure[:, a] & figure[:, b])[:, None] & figure & (grid != 0)
            kept = full & (abs((grid[:, a] * grid[:, b])[:, None] - grid) <= TOLERANCE)
            # 1 x price = price holds for the wrong columns too, so it proves nothing.
            telling = kept[(grid[:, a] != 1) & (grid[:, b] != 1)].sum(axis=0)
            n = kept.sum(axis=0)
            for c in np.flatnonzero((telling >= 2) & (n >= MOST * full.sum(axis=0)) & (n > most)):
                if c not in (a, b) and n[c] > most:
                    most, best = n[c], ((a, b, c), full[:, c], kept[:, c])
    if not best:
        return []
    used, full, kept = best
    rest = [name for i, name in enumerate(columns) if i not in used]
    extra = [name for name in rest if not any(
        re.search(r"[1-9]", str(rows[i].get(name, ""))) for i in np.flatnonzero(kept))]
    return [int(i) for i in np.flatnonzero(full & ~kept) if not any(
        re.search(r"[1-9]", str(rows[i].get(name, ""))) for name in extra)]


def _signs(columns: list[str], rows: list[dict], envelope: dict, md: str) -> list[str]:
    out = []
    filled = [[c for c in columns if str(r.get(c, "")).strip()] for r in rows]
    usual = max(map(len, filled), default=0)
    lone = [i + 1 for i, f in enumerate(filled) if len(f) <= 1]
    if usual >= 3 and lone:
        out.append(f"Row(s) {', '.join(map(str, lone))}: a single value, so maybe not an item.")
    double = [i + 1 for i, r in enumerate(rows) if any(
        len(t := str(v).split()) > 1 and all(map(_DECIMAL.fullmatch, t)) for v in r.values())
        or any(len(_CURRENCY.findall(str(r.get(c, "")))) > 1 and not re.search(
            r"[^\W\d_]{4}", str(r.get(c, ""))) for c in columns)]
    if double:
        out.append(f"Row(s) {', '.join(map(str, double))}: two figures in one cell.")
    if any(_CURRENCY.search(c) for c in columns):
        out.append("A column heading is an amount, so the wrong table may have been read.")
    odd = _odd_products(columns, rows)
    if odd:
        out.append(f"Row(s) {', '.join(str(i + 1) for i in odd)}: quantity times price is not the amount.")

    number = str(envelope.get("invoice_number", "") or "")
    if number and (not re.search(r"\d", number) or ":" in number):
        out.append(f"The invoice number reads “{number[:40]}”, which does not look like one.")
    if any("%" in str(envelope.get(k, "") or "") for k in ("tax", "discount")):
        out.append("A rate was read where an amount belongs.")
    if _money(str(envelope.get("total", "") or "")) == 0 and line_sum(columns, rows):
        out.append("The total reads as zero, but the line items do not.")

    if md:
        if len(re.findall(r"<table", md, re.I)) > len(re.findall(r"</table", md, re.I)):
            out.append("Reading stopped before the end of the page, so figures may be missing.")
        page = _plain(md)
        values = [v for r in rows for v in r.values()] + list(envelope.values())
        lost = Counter(str(v) for v in values if _plain(v) and not _printed(str(v), page))
        if lost:
            some = ", ".join(f"“{v[:30]}”" for v in list(lost)[:3])
            out.append(f"{sum(lost.values())} value(s) are not in the text read from the page: {some}.")
    return out


def check(columns: list[str], rows: list[dict], envelope: dict, md: str = "",
          carried: float = 0.0) -> dict:
    """`{needs_review, line_items, total, messages}`. `carried` is the sum of the line amounts on
    earlier pages of the same invoice, whose total is printed only once, at the end."""
    messages = []
    sub, tax, disc, total = (_money(envelope.get(k, ""))
                             for k in ("subtotal", "tax", "discount", "total"))

    lines = "not_checked"
    col = _amount_column(columns)
    cells = [_money(r.get(col, "")) for r in rows] if col else []
    if not rows:
        messages.append("No line items were found.")
    elif any(v is not None for v in cells) and (sub is not None or total is not None):
        got = sum(v for v in cells if v is not None)
        slack = TOLERANCE * max(1, len(rows))
        # Line amounts may be printed before or after tax, so either figure is a valid match.
        targets = [v for v in (sub, total) if v is not None]
        if sub is None and total is not None:
            targets.append(total - (tax or 0) + abs(disc or 0))
        lines = "ok" if any(abs(g - t) <= slack for t in targets
                            for g in (got, got + carried)) else "mismatch"
        if lines == "mismatch":
            name = "subtotal" if sub is not None else "total"
            before = " with earlier pages included" if carried else ""
            messages.append(f"Line items add up to {got + carried:,.2f}{before}, but the {name} "
                            f"is {targets[0]:,.2f}.")

    tot = "not_checked"
    if sub is not None and total is not None:
        # The subtotal may be printed before or after the discount, and a till receipt prints
        # prices with the tax already in them, so its subtotal IS the total.
        want = [sub + (tax or 0) - abs(disc or 0), sub + (tax or 0), sub]
        tot = "ok" if any(abs(w - total) <= TOLERANCE for w in want) else "mismatch"
        if tot == "mismatch":
            messages.append(f"Subtotal, tax and discount give {want[0]:,.2f}, but the total is "
                            f"{total:,.2f}. A figure may be misread, or a charge or discount "
                            "missing.")

    messages += _signs(columns, rows, envelope, md)
    return {"needs_review": bool(messages), "line_items": lines, "total": tot,
            "messages": messages}
