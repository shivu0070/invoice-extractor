"""Check extracted values against each PDF's own embedded text. Needs no truth tables.

    python scripts/score_text.py --pdfs path/to/pdfs --json out/

A digital PDF stores the characters it prints, so a value the pipeline copied correctly can be
found in that text. This measures PRECISION ONLY: a row the pipeline missed is not counted, and
a correct value in the wrong column still passes. Use `score.py` with truth tables for those.

    exact    the value appears as printed (short values must stand alone, not inside a number)
    pieces   every word of it is on the page but not together, as when a cell wraps
    missing  not on the page: a misread, or something the model made up

Pages with almost no embedded text are scans; they are listed as skipped, never scored.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path

MIN_PAGE_CHARS = 40
SHORT = 4


def words(s: str) -> list[str]:
    return re.findall(r"\w+", unicodedata.normalize("NFKC", str(s)).upper())


def find(value: str, page: list[str]) -> str:
    """`exact`, `pieces`, `missing`, or `` for a value with nothing to look up."""
    want = words(value)
    if not want:
        return ""
    joined = "".join(want)
    n = len(want)
    if any(page[i:i + n] == want for i in range(len(page) - n + 1)):
        return "exact"
    if len(joined) > SHORT and joined in "".join(page):
        return "exact"
    have = set(page)
    return "pieces" if all(w in have for w in want) else "missing"


def score(result: dict, text: str) -> tuple[dict, list]:
    page = words(text)
    n = {"exact": 0, "pieces": 0, "missing": 0}
    bad = []
    cells = [(k, v) for r in result.get("rows") or [] for k, v in r.items()]
    for name, value in cells + list((result.get("envelope") or {}).items()):
        got = find(value, page)
        if got:
            n[got] += 1
        if got == "missing":
            bad.append((name, value))
    return n, bad


def main(argv=None) -> int:
    import fitz

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pdfs", type=Path, required=True)
    ap.add_argument("--json", type=Path, required=True, help="directory of pipeline output")
    ap.add_argument("--report", type=Path, help="also save the full result as JSON")
    args = ap.parse_args(argv)

    total = {"exact": 0, "pieces": 0, "missing": 0}
    pages, skipped, failed, empty = [], [], [], []
    for pdf in sorted(args.pdfs.glob("*.pdf")):
        with fitz.open(str(pdf)) as doc:
            for i, p in enumerate(doc, 1):
                key = f"{pdf.name}#p{i}"
                f = args.json / f"{pdf.name}_p{i}.json"
                if not f.is_file():
                    failed.append((key, "no output"))
                    continue
                res = json.loads(f.read_text(encoding="utf-8"))
                if res.get("error"):
                    failed.append((key, res["error"]))
                    continue
                text = p.get_text()
                if len("".join(words(text))) < MIN_PAGE_CHARS:
                    skipped.append(key)
                    continue
                if not res.get("rows"):
                    empty.append(key)
                n, bad = score(res, text)
                for k in total:
                    total[k] += n[k]
                pages.append({"page": key, **n, "missing_values": bad})
                print(f"{key[:52]:52s} {n['exact']:4d} exact {n['pieces']:3d} pieces "
                      f"{n['missing']:3d} missing")
                for name, value in bad:
                    print(f"      {name[:24]:24s} {value[:60]!r}")

    count = sum(total.values())
    found = total["exact"] + total["pieces"]
    pct = 100 * found / count if count else 0.0
    print(f"\n=== {found}/{count} values found on the page = {pct:.1f}%  "
          f"({total['pieces']} only in pieces) over {len(pages)} page(s) ===")
    for label, items in (("scanned, skipped", skipped), ("no line items", empty),
                         ("FAILED", [f"{k}: {e}" for k, e in failed])):
        if items:
            print(f"{label}: {len(items)}\n  " + "\n  ".join(items))
    if args.report:
        args.report.write_text(json.dumps(
            {"found_pct": round(pct, 1), "values": count, **total, "pages": pages,
             "skipped": skipped, "no_line_items": empty, "failed": failed},
            indent=2, ensure_ascii=False), encoding="utf-8")
    return 0 if count and not failed else 1


if __name__ == "__main__":
    sys.exit(main())
