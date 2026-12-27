"""Markdown document -> JSON, in one model call.

The prompt is deliberately **model-agnostic**. The previous pipeline's three-pass sequence was
written against `qwen2.5:3b-instruct` and every one of its prompts opened "You will be shown a
markdown table", with pass 2 and 3 instructing the model to "skip the ... --- separator row".
That assumes a single, already-isolated, pipe-syntax table - true only because a parser had
built one first. Benchmarking any other model on those prompts measures how well it imitates
the incumbent, not how well it reads an invoice.

This prompt assumes instead what a vision model actually emits: a whole page, prose included,
possibly several tables, pipes or HTML. Finding the line-item table is the model's job.
`columns` is whatever the document prints, so the shape adapts per invoice with nothing
hardcoded - no required `qty`, no required `description`.

Two things are deliberately NOT in the prompt:

* **Money stays a string.** A schema that typed amounts as numbers would turn "$1,500.00" into
  1500.0 and destroy the verbatim property the whole design rests on.
* **HTML stripping.** It was tried, as an explicit instruction, and it did not work: llama3.2
  returned the markup anyway, because the absolute "copy every value exactly as printed" rule
  above it wins the conflict. Worse, adding the clause cost 23 correct cells and introduced 9
  blanks (395/29/0 -> 372/43/9). Prompt text is not free on a 3B - a new rule competes with the
  existing ones rather than stacking on them. `_detag` does the job in code instead.
"""
from __future__ import annotations

import html
import json
import re
import urllib.request

from ..core.config import LLM_MODEL, LLM_NUM_CTX, LLM_NUM_PREDICT, LLM_TIMEOUT, OLLAMA_URL
from .cleanup import drop_footer, restore_columns
from .totals import repair_envelope

ENVELOPE_FIELDS = ["invoice_number", "invoice_date", "subtotal", "discount",
                   "tax", "total"]

SYSTEM = (
    "You are given one invoice, as markdown. It may contain headings, addresses, notes and "
    "more than one table, and a table may be written with markdown pipes or as HTML.\n"
    "Find the LINE-ITEM table - the one listing the goods or services being billed, one row "
    "per item - and ignore every other table on the page, such as delivery addresses, "
    "summary boxes or payment slips.\n"
    "Return these keys:\n"
    "  columns - that table's column headings, exactly as printed, left to right. Use the "
    "headings the document itself uses; never rename, translate or standardise them, and "
    "never add a column the table does not have.\n"
    "  rows - one array per line-item row, holding that row's cells in the same left-to-right "
    "order as columns. Each array must have exactly as many items as columns.\n"
    "  invoice_number, invoice_date, subtotal, discount, tax, total - taken from anywhere "
    "in the document, or an empty string where the document does not print one.\n"
    "Copy every value exactly as printed: keep currency symbols, thousands separators, "
    "decimal points, dashes and letter case. Do not compute, round, reformat or infer any "
    "value. Use an empty string for a cell that is blank. Never merge, deduplicate, reorder "
    "or drop a row, even when two rows are identical."
)

#: `rows` is an array of arrays rather than an array of objects because Ollama compiles the
#: schema to a GBNF grammar and cannot express per-row dynamic keys (`prefixItems` is
#: rejected). Positional cells are the only way to keep the column names free.
SCHEMA = {
    "type": "object",
    "properties": {
        **{f: {"type": "string"} for f in ENVELOPE_FIELDS},
        "columns": {"type": "array", "items": {"type": "string"}},
        "rows": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
    },
    "required": ["columns", "rows"] + ENVELOPE_FIELDS,
}

#: This many blank rows at the end of a cut-off reply is a loop, not an invoice.
LOOP_ROWS = 20

_HTML_TAG = re.compile(r"<[^<>]{0,120}>")
_HTML_BR = re.compile(r"<br\s*/?>", re.I)


def _detag(v: str) -> str:
    """Strip a cell's HTML formatting down to the text a reader would see.

    The vision model emits real HTML tables and inline formatting rides along inside the
    cells: `<td>Services<br><em>Cost of various services.</em></td>`. This is a regex's job -
    deterministic, free, and identical on every layout - where the prompt rule that tried to do
    it was none of those (see the module docstring).

    `<br>` becomes a space rather than vanishing, because it separates two real words that
    would otherwise fuse into "ServicesCost". The tag pattern requires a closing `>` with no
    angle bracket inside, so an ordinary cell reading "5 < 10 pcs" survives untouched.
    """
    v = _HTML_BR.sub(" ", v)
    v = _HTML_TAG.sub("", v)
    v = html.unescape(v)
    return " ".join(v.split())


def _chat(system: str, user: str, schema: dict, host: str, model: str, timeout: int) -> str:
    options: dict = {"temperature": 0, "num_predict": LLM_NUM_PREDICT}
    if LLM_NUM_CTX:
        options["num_ctx"] = LLM_NUM_CTX
    body = {"model": model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "stream": False, "options": options, "format": schema}
    req = urllib.request.Request(host.rstrip("/") + "/api/chat",
                                 data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        reply = json.loads(resp.read().decode("utf-8"))
    text = reply.get("message", {}).get("content", "")
    if reply.get("done_reason") == "length":
        text = _without_loop(text)
        if not text:
            raise ValueError("model reply was cut off before the JSON was complete")
    return text


def _without_loop(raw: str) -> str:
    """A cut-off reply up to where it began writing blank rows, closed as valid JSON; else "".

    With no line items to copy the model can write blank rows until it is stopped. Everything
    before them is sound. A reply cut off among rows that hold anything must stay an error:
    returning part of a real table would lose rows silently.
    """
    start = re.search(r'"rows"\s*:\s*\[', raw)
    if not start:
        return ""
    rows, at, dec = [], start.end(), json.JSONDecoder()
    while True:
        at += len(raw[at:]) - len(raw[at:].lstrip(" \t\r\n,"))
        try:
            row, at = dec.raw_decode(raw, at)
        except ValueError:
            break
        rows.append(row)
    n = len(rows)
    while n and not any(rows[n - 1]):
        n -= 1
    if len(rows) - n < LOOP_ROWS:
        return ""
    return raw[:start.end()] + json.dumps(rows[:n])[1:-1] + "]}"


def _parse(raw: str) -> dict:
    """The reply as a dict. Raises on anything else: an unreadable reply returned as an empty
    result looks exactly like an invoice with nothing on it."""
    m = re.search(r"\{.*\}", raw, re.S)
    for text in (raw, m.group(0) if m else ""):
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    raise ValueError("model reply was not valid JSON")


def _unique(columns: list[str]) -> list[str]:
    """Number repeated headings: `Amount, Amount` -> `Amount, Amount (2)`. Rows are keyed by
    heading, so without this the second column silently overwrites the first."""
    out: list[str] = []
    for c in columns:
        name, n = c, 2
        while name in out:
            name, n = f"{c} ({n})", n + 1
        out.append(name)
    return out


def tidy(columns: list[str], rows: list[list[str]], envelope: dict, md_text: str) -> tuple:
    """The code-side repairs: `(columns, rows keyed by heading, envelope)`."""
    columns, rows = restore_columns(columns, rows, md_text)
    columns = _unique(columns)
    rows = [dict(zip(columns, r)) for r in drop_footer(rows, envelope)]
    return columns, rows, repair_envelope(envelope, columns, rows, md_text)


def extract(md_text: str, host: str = OLLAMA_URL, model: str = LLM_MODEL,
            timeout: int = LLM_TIMEOUT) -> dict:
    """`{columns: [...], rows: [{col: value}, ...], envelope: {...}}` from one call."""
    raw = _chat(SYSTEM,
                f"INVOICE DOCUMENT:\n{md_text}\n\n"
                "Extract the line-item table and the invoice details.",
                SCHEMA, host, model, timeout)
    obj = _parse(raw)
    columns = [_detag(str(c)) for c in (obj.get("columns") or [])]
    envelope = {f: _detag(str(obj.get(f, "") or "")) for f in ENVELOPE_FIELDS}
    rows = []
    for r in obj.get("rows") or []:
        if not isinstance(r, list):
            continue
        cells = [("" if v is None else _detag(str(v))) for v in r]
        # Pad or trim to the column count so a short row never silently shifts its cells left.
        rows.append((cells + [""] * len(columns))[:len(columns)])
    columns, rows, envelope = tidy(columns, rows, envelope, md_text)
    return {"columns": columns, "rows": rows, "envelope": envelope}
