"""Pipeline output -> what the page shows: values, their place on the invoice, and the flags."""
from __future__ import annotations

import re
from dataclasses import dataclass

from invoice_extractor.core.checks import check, line_sum

FIELDS = ["invoice_number", "invoice_date", "subtotal", "discount", "tax", "total"]


def _key(text: str) -> str:
    return re.sub(r"[\W_]+", "", text).upper()


@dataclass
class Sheet:
    """What is needed of a PDF page after the PDF is closed. `words` are `(x0, y0, x1, y1, text)`
    in reading order, in points."""
    width: float
    height: float
    words: list

    @classmethod
    def of(cls, page) -> Sheet:
        """From an open page. A Sheet comes back as it is."""
        if isinstance(page, cls):
            return page
        import pymupdf

        # On a page with a rotation flag the text positions ignore it, and the image does not.
        turn = page.rotation_matrix
        words = sorted(page.get_text("words"), key=lambda w: (w[5], w[6], w[7]))
        return cls(page.rect.width, page.rect.height,
                   [(*(pymupdf.Rect(w[:4]) * turn), w[4]) for w in words])


class Locator:
    """Finds where a value is printed, from the PDF's own text. A scan has none: every box is None."""

    def __init__(self, sheet: Sheet) -> None:
        self.w, self.h = sheet.width, sheet.height
        self.words = [(w[:4], _key(w[4])) for w in sheet.words if _key(w[4])]

    def find(self, value: str) -> list[tuple]:
        """Every place, as `(x0, y0, x1, y1)` in points."""
        want = _key(value)
        out = []
        for i in range(len(self.words) if want else 0):
            got, j = "", i
            while j < len(self.words) and len(got) < len(want) and want.startswith(got + self.words[j][1]):
                got += self.words[j][1]
                j += 1
            if got == want:
                b = [w[0] for w in self.words[i:j]]
                out.append((min(x[0] for x in b), min(x[1] for x in b),
                            max(x[2] for x in b), max(x[3] for x in b)))
        return out

    def scale(self, b) -> list[float] | None:
        """`[x, y, width, height]` as shares of the page."""
        return b and [round(b[0] / self.w, 4), round(b[1] / self.h, 4),
                      round((b[2] - b[0]) / self.w, 4), round((b[3] - b[1]) / self.h, 4)]


def locate(page, rows: list[list[str]], fields: dict) -> dict:
    """`{fields: {name: box}, cells: [[box]]}`. A row's cells are looked for beside each other, below
    the row before; the totals are looked for from the bottom up, the number and date from the top."""
    loc = Locator(Sheet.of(page))
    cells, floor = [], 0.0
    for row in rows:
        found = [loc.find(v) for v in row]
        # The row sits where its rarest value is.
        rare = sorted((f for f in found if f), key=len)
        anchor = next((b for f in rare for b in f if b[1] >= floor - 2), None)
        # Left to right, and no place twice: "1.00 L" and a price of "1.00" are different figures.
        line: list = []
        for places in found:
            free = [b for b in places if anchor and abs(b[1] - anchor[1]) <= 14
                    and not any(u and b[0] < u[2] and u[0] < b[2] and b[1] < u[3] and u[1] < b[3]
                                for u in line)]
            line.append(min(free, key=lambda b: (round(abs(b[1] - anchor[1]) / 4), b[0]))
                        if free else None)
        floor = anchor[3] if anchor else floor
        cells.append([loc.scale(b) for b in line])
    out = {}
    for name in FIELDS:
        places = sorted(loc.find(fields.get(name, "")), key=lambda b: b[1])
        out[name] = loc.scale(places[0 if name.startswith("invoice") else -1]) if places else None
    return {"fields": out, "cells": cells}


def review(columns: list[str], rows: list[list[str]], fields: dict, text: str = "",
           carried: float = 0.0, original: dict | None = None) -> dict:
    """The checks, with `line_sum` for the page to carry forward. `original` holds the fields as
    first read: with a figure deleted there is nothing left to disagree, so that is said instead."""
    items = [dict(zip(columns, r)) for r in rows]
    out = check(columns, items, fields, text, carried)
    for name in ("subtotal", "tax", "total"):
        if str((original or {}).get(name, "")).strip() and not str(fields.get(name, "")).strip():
            out["messages"].append(f"The {name} was read and is now blank.")
    return {**out, "needs_review": bool(out["messages"]),
            "line_sum": round(line_sum(columns, items), 4)}


def page_result(number: int, pdf_page, columns, rows: list[dict], envelope: dict, text: str,
                image: str, carried: float = 0.0) -> dict:
    """`pdf_page` is an open page or its `Sheet`."""
    sheet = Sheet.of(pdf_page)
    cells = [[str(r.get(c, "")) for c in columns] for r in rows]
    fields = {f: envelope.get(f, "") for f in FIELDS}
    full = review(columns, cells, fields, text, carried)
    plain = review(columns, cells, fields, "", carried)
    return {"number": number, "image": image, "width": round(sheet.width),
            "height": round(sheet.height), "columns": columns, "rows": cells,
            "fields": fields, "checks": plain, "carried": carried,
            # About the reading itself, so editing a value cannot clear them.
            "reading_notes": [m for m in full["messages"] if m not in plain["messages"]],
            "boxes": locate(sheet, cells, fields)}


__all__ = ["FIELDS", "Sheet", "line_sum", "locate", "page_result", "review"]
