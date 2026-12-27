"""End-to-end tests against a stand-in model server: no Ollama, no GPU."""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import fitz
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

import score_text                                                     # noqa: E402
from invoice_extractor.app import cli                                 # noqa: E402
from invoice_extractor.core.checks import check                       # noqa: E402
from invoice_extractor.core.pipeline import process_pdf               # noqa: E402

GOOD = {"columns": ["Item", "Amount"], "rows": [["Bolt", "$60.00"], ["Nut", "$40.00"]],
        "invoice_number": "A-1", "invoice_date": "", "subtotal": "$100.00", "discount": "",
        "tax": "$18.00", "total": "$118.00"}


@pytest.fixture
def server():
    class Handler(BaseHTTPRequestHandler):
        reply = {"message": {"content": json.dumps(GOOD)}, "done_reason": "stop"}

        page = "INVOICE A-1 |Item|Amount| Bolt $60.00 Nut $40.00 $100.00 $18.00 $118.00"

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            body = {"response": Handler.page} if "generate" in self.path else Handler.reply
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    Handler.url = f"http://127.0.0.1:{srv.server_port}"
    yield Handler
    srv.shutdown()


@pytest.fixture
def pdf(tmp_path):
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "INVOICE A-1  Bolt $60.00  Nut $40.00")
    path = tmp_path / "a.pdf"
    doc.save(path)
    return path


def reply(server, **change):
    server.reply = {"message": {"content": json.dumps({**GOOD, **change})}}


def test_page_to_json(server, pdf):
    [res] = process_pdf(pdf, host=server.url)
    d = res.to_dict()
    assert d["rows"][1] == {"Item": "Nut", "Amount": "$40.00"}
    assert d["envelope"]["total"] == "$118.00"
    assert d["checks"] == {"needs_review": False, "line_items": "ok", "total": "ok",
                           "messages": []}


def test_repeated_headings_keep_both_values(server, pdf):
    reply(server, columns=["Item", "Amount", "Amount"], rows=[["Bolt", "100.00", "118.00"]])
    [res] = process_pdf(pdf, host=server.url)
    assert res.rows == [{"Item": "Bolt", "Amount": "100.00", "Amount (2)": "118.00"}]


@pytest.mark.parametrize("bad", [
    {"message": {"content": '{"columns":["a"],"rows":[["cut off mid'}},
    {"message": {"content": json.dumps(GOOD)}, "done_reason": "length"},
])
def test_unusable_reply_is_an_error_not_an_empty_invoice(server, pdf, bad):
    server.reply = bad
    [res] = process_pdf(pdf, host=server.url)
    assert res.error and "checks" not in res.to_dict()


def cut_off(rows):
    head = json.dumps({**GOOD, "rows": []})
    head = head.replace('"rows": [], ', "")[:-1] + ', "rows": ['
    return {"message": {"content": head + ", ".join(map(json.dumps, rows)) + ', ["'},
            "done_reason": "length"}


def test_a_reply_stuck_on_blank_rows_keeps_what_came_before(server, pdf):
    server.reply = cut_off([["Bolt", "$60.00"]] + [["", ""]] * 50)
    [res] = process_pdf(pdf, host=server.url)
    assert not res.error and res.rows == [{"Item": "Bolt", "Amount": "$60.00"}]
    assert res.envelope["invoice_number"] == "A-1"


@pytest.mark.parametrize("rows", [
    [[f"Part {i}", "$1.00"] for i in range(50)],
    [["Part", "$1.00"]] * 50,                       # identical rows can be real ones
])
def test_a_long_table_that_is_cut_off_is_still_an_error(server, pdf, rows):
    server.reply = cut_off(rows)
    [res] = process_pdf(pdf, host=server.url)
    assert "cut off" in res.error


def test_cli_survives_a_corrupt_pdf(server, pdf, tmp_path):
    bad = tmp_path / "0bad.pdf"
    bad.write_text("not a pdf")
    out = tmp_path / "out"
    assert cli.main([str(bad), str(pdf), "--out", str(out), "--host", server.url]) == 0
    assert [p.name for p in out.iterdir()] == ["a.pdf_p1.json"]


@pytest.mark.parametrize("pattern", ["", "*.pdf"])
def test_cli_takes_a_folder_or_a_wildcard(server, pdf, tmp_path, pattern):
    out = tmp_path / "out"
    assert cli.main([str(tmp_path / pattern), "--out", str(out), "--host", server.url]) == 0
    assert [p.name for p in out.iterdir()] == ["a.pdf_p1.json"]


def env(**k):
    return {"subtotal": "", "tax": "", "discount": "", "total": "", **k}


def test_checks_flag_the_committed_example():
    d = json.loads((ROOT / "examples/Commercial-Invoice-Template.pdf_p1.json").read_text())
    got = check(d["columns"], d["rows"], d["envelope"])
    assert (got["line_items"], got["total"]) == ("mismatch", "mismatch")
    assert "740.00" in got["messages"][0] and "485.00" in got["messages"][0]


@pytest.mark.parametrize("envelope,line_items", [
    (env(total="$118.00", tax="$18.00"), "ok"),        # no subtotal printed
    (env(subtotal="$90.00", total="$100.00"), "ok"),   # line amounts include tax
    (env(tax="18%"), "not_checked"),                   # nothing to compare with
    (env(total="$250.00"), "mismatch"),
])
def test_line_item_check(envelope, line_items):
    rows = [{"Item": "Bolt", "Amount": "$60.00"}, {"Item": "Nut", "Amount": "$40.00"}]
    assert check(["Item", "Amount"], rows, envelope)["line_items"] == line_items


def test_tax_already_included_is_not_a_mismatch():
    got = check(["Item", "Amount"], [{"Item": "Bolt", "Amount": "118.00"}],
                env(subtotal="118.00", tax="18.00", total="118.00"))
    assert not got["needs_review"]


def test_text_scorer():
    page = score_text.words("Total $1,500.00 Blue steel 2024 bolt")
    assert score_text.find("$1,500.00", page) == "exact"
    assert score_text.find("bolt Blue", page) == "pieces"
    assert score_text.find("$1,600.00", page) == "missing"
    assert score_text.find("20", page) == "missing"      # inside 2024, but not a value
    assert score_text.find("-", page) == ""
