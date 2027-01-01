# Case study: invoice PDF to checked data

[Live demo](https://shivu0070--invoice-extractor-web.us-east.modal.run) ·
[Code](https://github.com/shivu0070/invoice-extractor) · [Method and results](README.md)

## The problem

Typing invoices into a system is slow, and every supplier lays theirs out differently. The usual
answer is parsing rules for each layout. An earlier version of this project did that with 51
functions of layout repair, and each new layout needed more code.

## The approach

A 1B vision model (LightOnOCR-2) reads the page as text. A 3B language model (llama3.2) turns the
text into JSON. Plain code then repairs known mistakes and checks the figures. Both models are open
and fit a 4 GB graphics card, so a client can run everything on their own machine and no invoice has
to leave it.

A person stays in charge. The page shows the invoice beside an editable form, says why something
needs review, and exports CSV, JSON or a webhook.

## What was measured

Every value in the final JSON was compared with an answer key.

| Invoices | Values correct |
|---|---|
| **15 public invoices, run after the code was frozen** | **82.4%** |
| The same 15 after one more repair | 92.6% |
| 22 public invoices used while writing the repairs | 95.9% |

Only the first figure is a fair test. Most of its loss was one long invoice where the model skipped
rows. The repair for that raised the score on the same invoices, and did nothing for the other 14.

Review flags catch 17 of 22 pages with an error, and flag 5 of 40 correct pages. They were written
after seeing those pages. The answer keys were written by AI assistants and no person has checked them.

## Decisions

- **Repair in code, not in the prompt.** One extra sentence in the prompt cost 23 correct cells.
- **Bigger was not better.** A 7B model scored below the 3B one in a five-model comparison.
- **Treat every upload as hostile.** PDFs are opened in a separate process with a time limit, and the
  webhook refuses private addresses.
- **Cap the bill, not only the visitor.** One GPU at a time, off a minute after the last request, and
  a daily limit on uploads for all visitors together.

## Shipping it

Docker Compose runs the page and both models on one machine. GitHub Actions runs the tests on every
push and starts the whole Compose setup when it changes. The public demo runs on Modal: a small web
server that stays off until visited, and a GPU that starts only for an upload.

## Limits

- The first upload after a quiet spell waits about a minute while the GPU starts.
- A misread letter in a description usually goes unflagged.
- Shipping charges are not extracted. Spanish, Italian and Portuguese are untested.
- It is a portfolio demo, with no login and no stored history.

## Next, for a real client

A second blind test on the client's own invoices, answer keys checked by their staff, and a review
queue that remembers corrections.
