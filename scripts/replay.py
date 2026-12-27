"""Re-apply the code-side repairs to saved model output and score it. No model, no GPU.

    python scripts/replay.py --raw out/unseen --truth test_data/unseen_truth [--verbose]

`--raw` holds the `.json` and `.md` of an earlier run. Exact for anything `tidy` does; it cannot
show the effect of a prompt, model or limit change.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

import score                                                          # noqa: E402
from invoice_extractor.core.checks import check                       # noqa: E402
from invoice_extractor.llm.markdown_to_json import tidy               # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--raw", type=Path, required=True)
    ap.add_argument("--truth", type=Path, required=True)
    ap.add_argument("--verbose", action="store_true", help="print every wrong value")
    args = ap.parse_args(argv)

    got = {}
    for f in sorted(args.raw.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        if "page" not in d:
            continue
        if not d.get("error"):
            md = f.with_suffix(".md").read_text(encoding="utf-8")
            c, r, e = tidy(d["columns"], [list(x.values()) for x in d["rows"]], d["envelope"], md)
            d.update(columns=c, rows=r, envelope=e, checks=check(c, r, e))
        got[d["page"]] = d

    right = wrong = blank = extra = 0
    for f in sorted(args.truth.glob("*.md")):
        head, rows = score.parse_md_table(f)
        d = got.get(f.stem) or {"columns": [], "rows": []}
        r, w, b, detail = score.score_page(head, rows, d.get("columns") or [], d.get("rows") or [])
        more = max(0, len(d.get("rows") or []) - len(rows))
        right, wrong, blank, extra = right + r, wrong + w, blank + b, extra + more
        if args.verbose and (w or b or more):
            print(f"{f.stem}: {r} right, {w} wrong, {b} blank, {more} extra row(s)  "
                  f"columns={d.get('columns')}")
            for i, col, want, g in detail:
                print(f"    row{i} [{col}] want={want!r} got={g!r}")
    cells = right + wrong + blank
    print(f"line items : {right}/{cells} = {100 * right / max(cells, 1):.1f}%  "
          f"wrong={wrong} blank={blank} extra rows={extra}")

    env = args.truth / "envelope.json"
    if env.is_file():
        n = score.score_envelope(json.loads(env.read_text(encoding="utf-8")), got, args.verbose)
        asked = n["right"] + n["wrong"] + n["blank"]
        print(f"fields     : {n['right']}/{asked} = {100 * n['right'] / max(asked, 1):.1f}%  "
              f"wrong={n['wrong']} blank={n['blank']} invented={n['invented']}")
        print(f"everything : {right + n['right']}/{cells + asked} = "
              f"{100 * (right + n['right']) / max(cells + asked, 1):.1f}%")
    print("review flags:", sum(bool(d.get("checks", {}).get("needs_review")) for d in got.values()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
