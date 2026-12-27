"""Everything that opens a visitor's PDF, run as its own process by `extractor.py`.

    python -m webapp.pdf_worker look <pdf> <seconds> <max pages>
    python -m webapp.pdf_worker read <pdf> <seconds>

PyMuPDF holds Python's lock while it draws, so one hostile page would stop the whole web server,
and a thread cannot be killed. A process can. Answers are JSON lines on stdout; the last one is
the result. This never imports the web server.
"""
from __future__ import annotations

import base64
import faulthandler
import json
import os
import sys
from dataclasses import asdict

#: The long edge of the page image shown to the visitor, the same as the samples.
IMAGE_LONG_EDGE = 1755
#: Far beyond any real page; it bounds the search for each value's place.
MAX_WORDS, MAX_WORD = 5_000, 200

BROKEN = "This PDF is damaged and cannot be opened. Export it again and upload the new file."


def look(path: str, max_pages: int) -> dict:
    """`{"pages": [{width, height, words, image}]}`, or `{"rejected": sentence}`."""
    import pymupdf

    from .results import Sheet

    with pymupdf.open(path, filetype="pdf") as doc:
        if doc.needs_pass:
            return {"rejected": "This PDF is locked with a password. Remove the password and "
                                "upload it again."}
        n = len(doc)
        if n > max_pages:
            return {"rejected": f"This PDF has {n} pages and the limit is {max_pages}. "
                                "Upload only the invoice pages."}
        pages = []
        for page in doc:
            if page.rect.is_empty or page.rect.is_infinite:
                return {"rejected": BROKEN}
            sheet = Sheet.of(page)
            sheet.words = [(*w[:4], w[4][:MAX_WORD]) for w in sheet.words[:MAX_WORDS]]
            zoom = IMAGE_LONG_EDGE / max(page.rect.width, page.rect.height)
            # JPEG: a scanned page as PNG is several MB, and results wait in memory.
            jpg = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).tobytes("jpeg", jpg_quality=85)
            pages.append({**asdict(sheet),
                          "image": "data:image/jpeg;base64," + base64.b64encode(jpg).decode()})
    return {"pages": pages} if pages else {"rejected": BROKEN}


def read(path: str, say) -> dict:
    """The local pipeline. It draws the pages again itself, which is why it runs here too."""
    from invoice_extractor.core.pipeline import process_pdf

    done = {"read": 0, "found": 0}

    def step(kind, text):
        done[kind] += 1
        say({"state": "reading", "message": f"Page {done[kind]}: {text}."})

    results = process_pdf(path, on_ocr=lambda key, md: step("read", "text read"),
                          on_page=lambda res: step("found", "items and totals picked out"))
    return {"pages": [asdict(r) for r in results]}


def main() -> None:
    mode, path, seconds = sys.argv[1], sys.argv[2], float(sys.argv[3])
    # The server kills this process when time is up. If the server itself is gone, this does: it
    # runs outside Python's lock, so it works while a page is being drawn.
    faulthandler.dump_traceback_later(seconds + 2, exit=True)
    # Libraries print warnings to stdout, which would break the JSON.
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)

    def say(message: dict) -> None:
        print(json.dumps(message), file=out, flush=True)

    if mode == "look":
        say(look(path, int(sys.argv[4])))
    else:
        from pathlib import Path
        say(read(Path(path), say))


if __name__ == "__main__":
    main()
