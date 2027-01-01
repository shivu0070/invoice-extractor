"""Who reads an uploaded invoice, and what the page gets back.

An extractor is a function `(pdf bytes, on_state) -> [PageResult]`; `on_state(state, message)`
reports progress. `EXTRACTOR` chooses one:

    off      no uploads, samples only (default)
    ollama   the pipeline on this machine
    modal    the pipeline on a Modal GPU, through the app in modal_app.py

A visitor's PDF is never opened in this process: see `pdf_worker.py`.
"""
from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from .pdf_worker import BROKEN
from .results import Sheet, page_result

ROOT = Path(__file__).resolve().parents[1]

log = logging.getLogger("uvicorn.error")

_running: set[subprocess.Popen] = set()


class Rejected(ValueError):
    """The file cannot be used. The message is shown to the visitor."""


class TooSlow(Exception):
    pass


def _kill(p: subprocess.Popen) -> None:
    if p.poll() is not None:
        return
    if os.name == "posix":
        os.killpg(p.pid, signal.SIGKILL)       # with anything it started, such as Tesseract
    else:
        p.kill()                               # the venv's launcher takes its Python with it


def stop_all() -> None:
    """At shutdown, so no child outlives the server."""
    for p in list(_running):
        _kill(p)


def _worker(mode: str, data: bytes, seconds: float, *args, on_state=None) -> dict:
    """Runs `pdf_worker` on `data` and returns its last line. The file is gone afterwards, however
    it ended. Raises TooSlow after `seconds`, RuntimeError if the process failed."""
    with tempfile.TemporaryDirectory(prefix="invoice-") as d:
        path = Path(d) / "invoice.pdf"
        path.write_bytes(data)
        # Temporary files of the child go in the same folder: a killed process cleans up nothing.
        env = {**os.environ, "TEMP": d, "TMP": d, "TMPDIR": d}
        p = subprocess.Popen(
            [sys.executable, "-m", "webapp.pdf_worker", mode, str(path), str(seconds),
             *map(str, args)], cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
        _running.add(p)
        late = threading.Event()

        def overrun():
            late.set()
            _kill(p)

        timer = threading.Timer(seconds, overrun)
        timer.daemon = True
        timer.start()
        last: dict = {}
        try:
            # Ends when the last process holding the pipe is gone, so the file can be deleted.
            for line in p.stdout:
                last = json.loads(line)
                if "state" in last and on_state:
                    on_state(last["state"], last["message"])
            code = p.wait()
        finally:
            timer.cancel()
            _kill(p)
            p.stdout.close()
            p.wait()
            _running.discard(p)
    if late.is_set():
        raise TooSlow(f"{mode} took over {seconds:g}s")
    if code or not ("pages" in last or "rejected" in last):
        raise RuntimeError(f"{mode} failed with exit code {code}")
    return last


def look(data: bytes, max_pages: int, seconds: float) -> list[dict]:
    """Each page's size, words and image. Raises `Rejected` unless `data` is a PDF that opens, is
    not locked, is short enough and can be drawn in time."""
    if b"%PDF-" not in data[:1024]:
        raise Rejected("This file is not a PDF. Save the invoice as a PDF and upload that.")
    try:
        got = _worker("look", data, seconds, max_pages)
    except TooSlow:
        raise Rejected("This PDF is too complex to open here. Print it to a new PDF and upload "
                       "that one.") from None
    except RuntimeError as e:
        raise Rejected(BROKEN) from e
    if "rejected" in got:
        raise Rejected(got["rejected"])
    return got["pages"]


def ollama(data: bytes, on_state) -> list:
    """The pipeline on this machine, in its own process."""
    from invoice_extractor.core.pipeline import PageResult

    try:
        got = _worker("read", data, float(os.environ.get("JOB_SECONDS") or 900), on_state=on_state)
    except TooSlow:
        raise Rejected("Reading this invoice took too long, so it was stopped. Try again, or open "
                       "one of the samples.") from None
    return [PageResult(**p) for p in got["pages"]]


def _count_today() -> None:
    """One more upload against today's limit for all visitors together, which is what bounds the
    GPU bill. Kept in Modal, so a restart of the web server does not reset it."""
    import modal

    limit = int(os.environ.get("UPLOADS_PER_DAY") or 8)
    used = modal.Dict.from_name("invoice-extractor-usage", create_if_missing=True)
    day = time.strftime("%Y-%m-%d", time.gmtime())
    n = used.get(day, 0)
    if n >= limit:
        raise Rejected("The demo has read as many uploads as it can pay for today. Try again "
                       "tomorrow, or open one of the samples.")
    used[day] = n + 1


def cloud(data: bytes, on_state) -> list:
    """The pipeline on a Modal GPU."""
    import modal

    from invoice_extractor.core.pipeline import PageResult

    _count_today()
    on_state("starting", "Reading on a cloud GPU.")
    remote = modal.Cls.from_name("invoice-extractor", "Extractor")()
    call = remote.extract.spawn("invoice.pdf", data)
    try:
        got = call.get(timeout=float(os.environ.get("JOB_SECONDS") or 900))
    except TimeoutError:
        call.cancel()
        raise Rejected("Reading this invoice took too long, so it was stopped. Try again, or open "
                       "one of the samples.") from None
    return [PageResult(key=p["page"], markdown=p["markdown"], columns=p["columns"],
                       rows=p["rows"], envelope=p["envelope"], error=p.get("error", ""),
                       carried=p.get("carried", 0.0)) for p in got["pages"]]


#: Shown beside the upload button: the visitor should know where the file goes.
cloud.notice = "Your file is sent to Modal, a cloud GPU service, to be read."


def choose(name: str | None = None):
    """The extractor named by `EXTRACTOR`, or None when uploads are off."""
    name = (name if name is not None else os.environ.get("EXTRACTOR", "off")).strip().lower()
    if name == "ollama":
        return ollama
    if name == "modal":
        return cloud
    if name not in ("", "off"):
        log.warning("EXTRACTOR=%s is unknown, so uploads are off.", name)
    return None


def read_invoice(data: bytes, looked: list[dict], extract, on_state) -> list[dict]:
    """One PDF -> the pages of a result. `looked` is what `look` returned for it."""
    results = extract(data, on_state)
    if all(r.error for r in results):
        raise RuntimeError(results[0].error if results else "no pages came back")
    pages = []
    for n, (seen, res) in enumerate(zip(looked, results), 1):
        sheet = Sheet(seen["width"], seen["height"], seen["words"])
        got = page_result(n, sheet, res.columns, res.rows, res.envelope, res.markdown,
                          seen["image"], res.carried)
        if res.error:
            log.warning("page %d failed: %s", n, res.error)
            got["reading_notes"].append("This page could not be read, so its values are missing.")
        pages.append(got)
    return pages
