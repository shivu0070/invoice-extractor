# invoice_extractor

PDF invoice → JSON line items. **Layout-independent**: no table detection, no column geometry,
no per-document repair code.

**[Live demo](https://shivu0070--invoice-extractor-web.us-east.modal.run)** · [Case study](CASE_STUDY.md)

What has been done, why, and what is left: [PROGRESS.md](PROGRESS.md).

```
PDF ─▶ render ─▶ upright ─▶ unsharp ─▶ LightOnOCR-2 ─▶ markdown ─▶ llama3.2 ─▶ JSON
                 (OSD +                 (vision, 1B)                (text, 3B)
                  deskew)
```

```
invoice_extractor/
  core/
    config.py            every tunable, each with the measurement that fixed it
    numbers.py           printed figure -> float (heavily edge-cased)
    pipeline.py           the four steps, batched by stage
    checks.py             do the printed totals agree? flags pages for review
  preprocessing/
    page_render.py        PDF -> page images (PyMuPDF)
    orient.py              upright via Tesseract OSD, then deskew - both load-bearing
    preprocess.py          resize to 1540 + unsharp 1.6/140/3, nothing else
  ocr/
    lightonocr.py          LightOnOCR-2 -> markdown, passed downstream verbatim
  llm/
    markdown_to_json.py    llama3.2 -> JSON, one call, model-agnostic prompt
    cleanup.py             restores cut-off columns and skipped rows, drops totals rows
    totals.py              checks subtotal, tax, discount and total against printed labels
  app/
    cli.py                 python -m invoice_extractor
    frontend.py            python -m invoice_extractor.app.frontend - the GUI
webapp/                  the demo page and its server
scripts/
  build_samples.py  builds the demo samples from saved output
  replay.py       re-applies the code repairs to saved output and scores it, no GPU
  score_text.py   checks extracted values against a PDF's own embedded text
  score.py        same cell_eq + row alignment as the old src2 tree, so numbers compare
```

## Why this shape

The predecessor (an older, since-removed pipeline) reaches a higher score by finding the table
in code: PP-OCR for text, TATR + CV for structure, then a layout module — **51 functions** of
repair for fused columns, polluted headers, split markers, wrapped rows. It works, and its
development record names individual PDFs **303 times**. Every new layout that breaks it needs
new code, and a vocabulary ablation drops it from 96.7% to 42.3%, which is the measure of how
much of that score is tuning rather than method.

Here, finding the table is the language model's job. A new layout needs no code at all. That
costs a few points of cell accuracy and buys an extraction surface small enough to read in one
sitting.

## Install

```
pip install pymupdf pillow opencv-python numpy
```

Optionally [Tesseract](https://github.com/tesseract-ocr/tesseract), used **only** for page
orientation — never to read text. Without it the pipeline still runs and simply leaves pages as
rendered, which is fine unless your PDFs carry a wrong `/Rotate`. It is not optional in spirit:
one page in this corpus scores **5/55 without it and 54/55 with it**.

Plus [Ollama](https://ollama.com), with both models:

```
ollama pull maternion/LightOnOCR-2:1b
ollama pull llama3.2:3b-instruct-q4_K_M
```

Both fit a 4 GB GPU. That is not a compromise — a 7B was measured and **lost** (see below).

## Use

```
python -m invoice_extractor invoice.pdf --out out/
python -m invoice_extractor data/*.pdf --out out/ --keep-markdown
```

One JSON per page: `columns`, `rows` (keyed by the document's own column names), and an
`envelope` of `invoice_number`, `invoice_date`, `subtotal`, `discount`, `tax`, `total`, and
`checks`: whether the line items, subtotal and total agree, with `needs_review` when they do not.

`--keep-markdown` also writes what the vision model returned. **That is the first thing to look
at when a page comes out wrong** — it tells you immediately whether the OCR misread the page or
the LLM mis-structured it, which are different problems with different fixes.

## Demo page

A web page with the invoice beside an editable form, review flags and export. The samples need no GPU
or models.

```
pip install -r requirements-web.txt
python -m uvicorn webapp.server:app --port 8000 --no-proxy-headers
```

Uploads are off by default. `EXTRACTOR=ollama` reads them with the models on this machine.

## Run it with Docker

The whole thing on one machine, so invoices never leave it:

```
docker compose up --build
```

With an NVIDIA GPU:

```
docker compose -f compose.yaml -f compose.gpu.yaml up --build
```

Then open `http://localhost:8000`. The first start downloads both models (a few GB). The page has no
login, so it is reachable from that computer only. Only the samples, without any model:

```
docker build -t invoice-extractor .
docker run --rm -p 127.0.0.1:8000:8000 invoice-extractor
```

`docker build --target test .` runs the tests inside the image. The image has been built and tested
on Linux on Modal, with three uploads read by the real models on a T4. `docker compose up` runs on
GitHub Actions, where one made-up invoice is read on the CPU. The GPU file has not been run.

## Run it on Modal

`modal_app.py` runs both models on a cloud GPU that shuts down when idle, with the demo page in front
of it. **It uploads the PDFs to Modal**, so use it only for documents you are allowed to send there.

`modal deploy modal_app.py` publishes the page. To bound the bill it uses one GPU at a time and reads
at most 8 uploads a day for all visitors together (`UPLOADS_PER_DAY`). The first upload after a quiet
spell took 64 seconds and the next 31, on a 2-page invoice.

To run a folder of invoices without the page:

```
pip install modal
modal setup
modal run modal_app.py --pdfs path/to/pdfs --out out
```

## Tests

```
pip install -r requirements-web.txt pytest
pytest
```

The tests use a stand-in model server, so they need neither Ollama nor a GPU.

## GitHub Actions

- Every push and pull request: the tests run inside the Docker image.
- A push to `main` whose tests pass deploys `modal_app.py`. It needs the repository secrets
  `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`; without them the deploy is skipped with a warning.
  This updates the live demo.
- When the Docker files change: `docker compose up` is started and one made-up invoice is read.

## Scoring

```
python scripts/score.py --truth path/to/truth/md --pdfs path/to/pdfs
python scripts/score.py --truth path/to/truth/md --json out/
```

The 16-page tuning corpus and its hand-corrected truth tables are not included in this repo —
some of them are real business invoices, so they stay private.
Point `--truth`/`--pdfs` at your own PDFs and corrected markdown truth tables to reproduce this.

Same `cell_eq` and row alignment as the predecessor, so numbers are directly comparable.
On the same 16 real pages, against truth as corrected 2026-09-10:

| | right/wrong/blank | strict | perfect |
|---|---|---|---|
| geometry pipeline (old predecessor, 51 layout functions) | 414/10/0 | 97.6% | 12/16 |
| LightOnOCR markdown + a table parser | 405/13/6 | **95.5%** | **11/16** |
| **this pipeline** (LightOnOCR -> llama3.2) | 398/25/1 | 93.9% | 11/16 |

**Read the last two rows against each other.** Feeding the same markdown through
`score_local_ocr.response_to_grid` - a ~150-line pipe/HTML table parser that picks the line-item
table by numeric density - still has fewer wrong cells (12 fewer). But the two now tie on
perfect pages (11/16 each), and the parser leaves six cells blank against this pipeline's one.
The model re-types every value it copies, and each retype is a chance to err, where a parser
transcribes.

Do not read an earlier version of this file that claimed the LLM added 1.7 points. That
compared against a number from a LENIENT scorer (`score_grid`, which has a `near` bucket that
does not break a PERFECT page). Measured with the same strict scorer as this table, it is
negative.

What the LLM buys is not accuracy on these 16 pages - it is that nothing in the path is written
for a layout. The parser row still contains code that hunts for a table; a document it cannot
find one in returns nothing, and the fix is more parser. That trade is the open question of
this pipeline, not a settled result.

## Results

Measured on 2026-12-25. Every value in the final JSON (line items, invoice number, date, subtotal,
discount, tax, total) is compared with an answer key.

| | model output alone | with the code repairs |
|---|---|---|
| **Blind set**: 15 new public invoices, code frozen before the run | 81.6% | **82.4%** |
| Same 15 invoices, after one more repair prompted by them | | 92.6% |
| Development set: 22 public invoices the repairs were written on | 84.7% | 95.9% |
| Tuning set: 16 pages, line items only, replayed from saved output | 93.9% | 95.3% |

**82.4% is the only blind figure.** The rest are on invoices whose errors had been read. The gap
between 95.9% and 82.4% is how much the repairs were fitted to the development set.

The later repair (`_restore_rows`) puts back items the text model skipped: it had returned 15 of 25
rows on one page, which was 50 of the 74 line-item values lost. It has not had a blind test.

- The answer keys were written by AI assistants before any output was seen. No person has checked
  them. The blind set has 488 values, 150 of them on one invoice; averaged per invoice the blind
  score is 90.1%.
- 5 of the 15 blind invoices came out with no error at all.
- Review flags: see below. No flag does not mean correct.
- Languages in the blind set: English, German, French, Dutch. Spanish, Italian and Portuguese
  vocabulary is in the code but untested on real invoices.

Known gaps: dense tables with stacked headings; totals the model reads as items when their labels
are lost; a page with no line items can fail instead of returning an empty table; shipping charges
are not extracted.

### Review flags

`needs_review` always comes with its reasons: totals that do not add up, a row holding one value,
two figures in one cell, quantity times price not giving the amount, a rate where an amount belongs,
a page the OCR did not finish, a value that is not in the text read from the page.

| 62 pages from all three sets | before | now |
|---|---|---|
| pages with an error that are flagged | 7 of 22 | **17 of 22** |
| correct pages flagged anyway | 5 of 40 | 5 of 40 |

These checks were written after reading the errors on the same pages, so this is not a blind result.
What they miss most: a misread letter in a description, which no arithmetic can show.

## Demo

Sample output for `examples/Commercial-Invoice-Template.pdf_p1.json` (included in this repo):

```json
{
  "page": "Commercial-Invoice-Template.pdf#p1",
  "columns": ["PRODUCT", "HS CODE", "UNITS", "UNIT PRICE", "TOTAL"],
  "rows": [
    {
      "PRODUCT": "Conveyor Belt 25\" Country of origin: US",
      "HS CODE": "88565.2252",
      "UNITS": "2",
      "UNIT PRICE": "$200.00",
      "TOTAL": "$400.00"
    }
  ],
  "envelope": {
    "invoice_number": "F1000876/23",
    "invoice_date": "14/08/2023",
    "subtotal": "$485.00",
    "discount": "",
    "tax": "$117.00",
    "total": "$702.00"
  }
}
```

## Decisions already measured — do not re-litigate without new numbers

**Preprocessing is closed.** ~20 modes across three sweeps; `sharpen` (unsharp 1.6/140/3) won
every time. Binarisation, the standard advice for classical OCR, costs 16 points — these are
clean digital renders read by a ViT, so there is no shadow to remove and nothing to threshold.
Six blends all scored below sharpen alone. A per-page oracle free to pick the best of 14 modes
gained **one cell and zero pages**.

**Bigger LLMs do not help.** Five-model bake-off on a T4: llama3.2:3b **93.2%**, qwen2.5-coder:3b
92.9%, qwen2.5:3b 92.0%, gemma3:4b 87.0%, qwen2.5:**7b** 84.7%. Parameters never won. llama3.2
is also the only model that left **zero blank cells**.

**Model choice is path-specific.** llama3.2 wins here but *loses* on the predecessor's clean
pre-parsed tables (402/19/3 vs qwen2.5:3b's 411/12/1). llama3.2 is good at reading a messy
document; qwen2.5:3b is good at transcribing an already-clean table. Do not port this choice.

**Prompt text is not free on a 3B.** Adding one clause to the system prompt cost 23 correct
cells and introduced 9 blanks — and the instruction did not even take effect, because the
absolute "copy exactly as printed" rule above it won the conflict. Deterministic work belongs
in code: see `markdown_to_json._detag` and `llm/cleanup.py`.

A second attempt - asking the OCR prompt to be careful transcribing codes/serials/IDs - fixed
zero cells, broke one, and made an already-fragile page hallucinate its own prompt text back
into the output. Reverted. The model's character-level misreads are a visual-encoding limit,
not an attention gap, and no prompt wording has yet moved that number.

## Known limitations

- **Structural OCR failures are unpatchable here.** On one page the vision model invents column
  headers and promotes real data into a second header row; on another it pulls a prose line in
  as a data row and shifts everything after it. No prompt recovers either. This is the honest
  cost of not having layout code — the failures do not disappear, they stop being patchable.
- **Not reproducible across llama.cpp builds.** `temperature=0` is greedy, not deterministic
  across Ollama versions; the same page can move by a cell or two between hosts.
- **Truth tables are fallible.** Six were wrong on 2026-09-10 — all cases of a transcriber
  silently "correcting" the invoice's own misspellings and dropped characters. Fixing them was
  worth 2 perfect pages on each pipeline, for no engineering. When an engine disagrees with
  truth on an identifier, crop the page at 3× and read it before assuming the engine is wrong.
