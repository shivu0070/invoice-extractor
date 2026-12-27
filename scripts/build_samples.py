"""Build `webapp/samples/` from saved model output, so the demo's samples need no GPU.

    python scripts/build_samples.py

Reads PDFs from `test_data/` and saved runs from `out/`; both are git-ignored, the result is not.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from invoice_extractor.llm.markdown_to_json import tidy               # noqa: E402
from webapp.results import page_result                                # noqa: E402

SAMPLES = [
    ("acme", "holdout", "konik_acme_42", "holdout_raw", "Acme GmbH", "German", "EUR"),
    ("azure-interior", "unseen", "invoice2data_AzureInterior", "unseen", "Azure Interior", "English", "USD"),
    ("moulin", "holdout", "fnfe_facture_ue", "holdout_raw", "Au bon moulin", "French company", "EUR"),
    ("gearloose", "holdout", "invoicemaker_de", "holdout_raw", "Gyro Gearloose", "German", "EUR"),
    ("logo-name", "unseen", "aws_textract_random_invoice2", "unseen", "Logo Name Company", "English", "USD"),
]
WIDTH = 1240

out = ROOT / "webapp" / "samples"
out.mkdir(parents=True, exist_ok=True)
index = []
for sid, folder, name, run, title, language, currency in SAMPLES:
    source = {m["filename"]: m["source_url"] for m in json.loads(
        (ROOT / "test_data" / folder / "manifest.json").read_text(encoding="utf-8"))}[f"{name}.pdf"]
    pages = []
    with pymupdf.open(ROOT / "test_data" / folder / f"{name}.pdf") as doc:
        for n, page in enumerate(doc, 1):
            raw = ROOT / "out" / run / f"{name}.pdf_p{n}"
            d = json.loads(raw.with_name(raw.name + ".json").read_text(encoding="utf-8"))
            text = raw.with_name(raw.name + ".md").read_text(encoding="utf-8")
            cols, rows, env = tidy(d["columns"], [list(r.values()) for r in d["rows"]],
                                   d["envelope"], text)
            zoom = WIDTH / page.rect.width
            page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).save(out / f"{sid}-{n}.png")
            if n == 1:
                z = 240 / page.rect.width
                page.get_pixmap(matrix=pymupdf.Matrix(z, z)).save(out / f"{sid}-thumb.png")
            pages.append(page_result(n, page, cols, rows, env, text, f"/samples/{sid}-{n}.png"))
    meta = {"id": sid, "title": title, "language": language, "currency": currency,
            "items": sum(len(p["rows"]) for p in pages), "thumb": f"/samples/{sid}-thumb.png",
            "needs_review": any(p["checks"]["needs_review"] or p["reading_notes"] for p in pages)}
    index.append(meta)
    (out / f"{sid}.json").write_text(json.dumps(
        {**meta, "kind": "sample", "filename": f"{name}.pdf", "source_url": source, "pages": pages},
        ensure_ascii=False, indent=1), encoding="utf-8")
    missing = [v for p in pages for r, b in zip(p["rows"], p["boxes"]["cells"]) for v, x in zip(r, b) if v and not x]
    missing += [k for p in pages for k, v in p["fields"].items() if v and not p["boxes"]["fields"][k]]
    print(sid, meta["items"], "items", "review" if meta["needs_review"] else "clean", "not located:", missing)
(out / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
