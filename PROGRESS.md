# Progress

Last updated: 1 January 2027

## The goal

A public page where anyone can open a sample invoice, or upload their own PDF, and see the data taken
from it beside the original. It is a portfolio project for Forward Deployed Engineer roles, so it has
to show the whole job: a working model pipeline, honest measurement, a tool a person can use, and a
way to run it on a client's own machine.

## How it works

1. The PDF page becomes an image.
2. An OCR model (LightOnOCR-2, 1B) turns the image into text.
3. A small language model (llama3.2, 3B) turns the text into JSON.
4. Plain code repairs known kinds of mistakes and checks the figures.
5. A person reviews, corrects and exports the result.

Both models are open and fit a 4 GB graphics card. No paid AI API is used.

## Where it stands

| Step | Status |
|---|---|
| 1. Measure accuracy on unseen invoices and fix what matters | Done |
| 2. Server and demo page | Done; redesigned as a start page and a review screen |
| 3. Docker, so a client can run it themselves | Done; the GPU file has not been run |
| 4. GitHub Actions: test every push, deploy from main | Tests pass on GitHub; deploy waits for the Modal token |
| 5. Deploy, test as a visitor, case study, portfolio link | [Live](https://shivu0070--invoice-extractor-web.us-east.modal.run); portfolio link not published |

## What we did, and why

### Measured the final result
**Why:** the older 98.6% figure had no saved proof. A check that a value appears somewhere on the page
also cannot notice a missing row or a value under the wrong heading.

**What:** every value in the final JSON is now compared with an answer key. For a fair test, the code
was frozen before it was run on 15 public invoices it had never seen.

| Final JSON against the answer key | Correct |
|---|---|
| **15 new invoices, blind test** | **82.4%** |
| The same 15 after one more repair, no longer blind | 92.6% |
| 22 public invoices used while writing the repairs | 95.9% |
| 16 tuning pages, line items only, replayed from saved output | 95.3% |

82.4% is the figure to quote. The others are on invoices whose errors had already been studied.

### Repaired mistakes in code, not in the prompt
**Why:** earlier tests showed that adding even one sentence to the prompt can make a 3B model worse.
Code repairs can also be tested again on saved output, without a GPU.

**What:** the code puts back rows and columns the language model dropped, removes totals that were read
as items, and checks subtotal, tax, discount and total against the labels printed on the page. None of
it names a supplier or a particular invoice.

### Made wrong results easier to notice
**Why:** the reading will never be perfect, so a person needs to know where to look.

**What:** each flag gives its reason, such as totals that do not add up. Flags now catch 17 of 22 pages
with an error, up from 7. Correct pages flagged by mistake stayed at 5 of 40. The checks were written
after seeing those pages, so this is not a blind result.

### Built the demo page
**Why:** people judge a tool by using it. The page is built around the work of an accounts clerk:
check, correct, export.

**What:**
- The invoice sits beside an editable form. Selecting a value shows where it is printed.
- Flags update as values are corrected, and every edit can be undone.
- Export to CSV or JSON, or send to a webhook.
- 5 published samples open from saved results, so they cost nothing to show.
- The first sample contains a real mistake by its supplier: the printed total is out by 100.

### Made the server safe to put in public
**Why:** strangers will be able to send it files and web addresses.

**What:**
- Limits on file size (10 MB), pages (5) and uploads (5 an hour per visitor).
- Uploaded files are deleted after processing, and results are dropped after 10 minutes.
- PDFs are opened in a separate process with a time limit, because one tiny hostile file could
  otherwise freeze the site.
- The webhook refuses private and internal addresses.

A separate review of the page and server found 12 problems. All 12 were fixed.

## What is left

**Step 2, to finish**
- [x] Owner's review of the design, then a redesign to the owner's mockups
- [x] Try real uploads with the real models (three, through the server's API on Linux)
- [x] Connect public uploads to Modal, at most 8 a day

**Step 3, Docker**
- [x] Dockerfile and compose file, with a memory limit
- [x] Run the tests on Linux: all 270 passed inside the image
- [x] Run `docker compose up`: passed on GitHub Actions, CPU only
- [ ] Run it with the GPU file on a machine with Docker

**Step 4, GitHub Actions**
- [x] Workflows written: tests on every push, deploy from main, a compose check
- [x] Push them and see them pass (1 January 2027)
- [ ] The owner adds the Modal token as the secrets `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`

**Step 5, go live**
- [x] Deploy and test as a visitor: samples, an upload, an edit, a phone-sized window
- [ ] Test Safari, Firefox and a real phone
- [ ] Send a webhook to a real address
- [x] One-page [case study](CASE_STUDY.md)
- [ ] Publish the portfolio link
- [ ] Set a spend budget in Modal's settings, as a second limit

**Worth doing for accuracy**
- [ ] A second blind test on new invoices: the biggest repair came after the first one
- [ ] A person checks the answer keys; AI assistants wrote them
- [ ] Extract shipping charges

## Known limits

- "No problems found" does not prove a reading is right. A misread letter in a description usually
  goes unnoticed.
- Spanish, Italian and Portuguese are untested on real invoices.
- Refreshing the page loses edits and uploads.
- Jobs and limits are held in memory, so the server must run as a single process.

## Rules we keep

- Real business invoices stay out of this repo, the demo and the cloud. Only published samples are used.
- Cloud GPU work stays inside a small budget, one GPU at a time. Testing had cost about $0.61 by
  1 January 2027.
- Every accuracy figure says what it was measured on.

## Try it

```
pip install -r requirements-web.txt
python -m uvicorn webapp.server:app --port 8000 --no-proxy-headers
```

Then open `http://localhost:8000`. Method and detailed results are in the [README](README.md).
