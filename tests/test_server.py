"""The demo server, with a stand-in extractor. No model, no network."""
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pymupdf
import pytest
from fastapi.testclient import TestClient

from invoice_extractor.core.pipeline import PageResult
from webapp import extractor, server
from webapp.server import Settings, create_app

COLS = ["Item", "Amount"]
CHECK = {"columns": COLS, "rows": [["Bolt", "60.00"], ["Nut", "40.00"]], "carried": 0,
         "fields": {"invoice_number": "A-1", "subtotal": "100.00", "tax": "18.00", "total": "118.00"}}


@lru_cache
def pdf(pages=1, rotate=0, **save):
    with pymupdf.open() as doc:
        for _ in range(pages):
            page = doc.new_page()
            page.insert_text((100, 100), "INVOICE A-1")
            page.insert_text((100, 200), "Bolt 60.00")
            page.set_rotation(rotate)
        return doc.tobytes(**save)


def hostile():
    """1.5 KB that takes about 20 seconds to draw."""
    with pymupdf.open() as doc:
        page, xref = doc.new_page(), doc.get_new_xref()
        doc.update_object(xref, "<<>>")
        doc.update_stream(xref, b"0 0 m 600 800 l 300 10 l 20 700 l f\n" * 8000, compress=True)
        page.set_contents(xref)
        return doc.tobytes()


def read_invoice(data, extract):
    return extractor.read_invoice(data, extractor.look(data, 5, 20), extract, lambda *a: None)


def read(n, error="", carried=0.0):
    if error:
        return PageResult(key=f"x#p{n}", markdown="", error=error)
    return PageResult(key=f"x#p{n}", markdown="A-1 Bolt 60.00", columns=COLS, carried=carried,
                      rows=[{"Item": "Bolt", "Amount": "60.00"}], envelope={"invoice_number": "A-1"})


def fake(data, on_state):
    on_state("reading", "Page 1: text read.")
    with pymupdf.open(stream=data) as doc:
        return [read(i + 1, carried=60.0 * i) for i in range(len(doc))]


@pytest.fixture(autouse=True)
def look_once(monkeypatch):
    """Each file is really opened, in its own process, but only the first time it is sent."""
    monkeypatch.setattr(extractor, "look", LOOK)


LOOK = lru_cache(extractor.look)


def client(extract=fake, **settings):
    return TestClient(create_app(extract, Settings(**settings)), raise_server_exceptions=False)


def send(c, data=None, name="invoice.pdf", **kw):
    return c.post("/api/extract", files={"file": (name, pdf() if data is None else data)}, **kw)


def wait(c, job, *states):
    for _ in range(500):
        got = c.get(f"/api/jobs/{job}").json()
        if got.get("state") in (states or ("done", "error")):
            return got
        time.sleep(0.01)
    raise AssertionError(got)


def is_error(r, status):
    assert r.status_code == status, r.text
    assert list(r.json()) == ["error"] and r.json()["error"].endswith("."), r.text
    return True


# --------------------------------------------------------------------------- pages and samples

def test_the_real_app_starts_with_uploads_off(monkeypatch):
    for name in ("off", "nonsense"):
        assert extractor.choose(name) is None
    monkeypatch.delenv("EXTRACTOR", raising=False)
    c = client(extractor.choose())
    assert c.get("/api/config").json() == {"uploads": "off", "max_mb": 10, "max_pages": 5,
                                           "per_hour": 5, "notice": ""}
    assert is_error(send(c), 503) and "samples" in send(c).json()["error"]


def fake_modal(monkeypatch, used, calls):
    """Stands in for the `modal` package: the counter and the GPU call."""
    answer = {"pages": [{"page": "invoice.pdf#p1", "markdown": "m", "columns": COLS,
                         "rows": [{"Item": "Bolt", "Amount": "60.00"}], "envelope": {}, "carried": 5.0}]}

    class Call:
        def get(self, timeout):
            return answer

    class Extract:
        def spawn(self, name, data):
            calls.append(data)
            return Call()

    class Remote:
        extract = Extract()

    fake = types.SimpleNamespace(
        Dict=types.SimpleNamespace(from_name=lambda *a, **k: used),
        Cls=types.SimpleNamespace(from_name=lambda *a: Remote))
    monkeypatch.setitem(sys.modules, "modal", fake)


def test_cloud_reads_through_modal_until_the_day_is_used_up(monkeypatch):
    used, calls = {}, []
    fake_modal(monkeypatch, used, calls)
    monkeypatch.setenv("UPLOADS_PER_DAY", "2")
    extract = extractor.choose("modal")
    for _ in range(2):
        pages = extract(b"pdf", lambda *a: None)
    assert pages[0].rows == [{"Item": "Bolt", "Amount": "60.00"}] and pages[0].carried == 5.0
    with pytest.raises(extractor.Rejected, match="tomorrow"):
        extract(b"pdf", lambda *a: None)
    assert len(calls) == 2 and list(used.values()) == [2]
    assert client(extract).get("/api/config").json()["notice"] == extract.notice


def test_home_with_and_without_the_page(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "STATIC", tmp_path / "static")
    assert is_error(client().get("/"), 404)
    (tmp_path / "static").mkdir()
    (tmp_path / "static" / "index.html").write_text("<p>hello")
    (tmp_path / "secret.txt").write_text("no")
    c = client()
    assert "hello" in c.get("/").text and "hello" in c.get("/static/index.html").text
    for path in ("/static/../secret.txt", "/static/%2e%2e/secret.txt", "/static/..%5csecret.txt"):
        assert is_error(c.get(path), 404)


def test_samples():
    c = client()
    listed = c.get("/api/samples").json()
    assert len(listed) == 5
    for item in listed:
        assert set(item) == {"id", "title", "language", "currency", "items", "thumb", "needs_review"}
        got = c.get(f"/api/samples/{item['id']}").json()
        assert got["kind"] == "sample" and got["pages"][0]["rows"]
        for image in (item["thumb"], got["pages"][0]["image"]):
            assert c.get(image).headers["content-type"] == "image/png"
    assert is_error(c.get("/api/samples/nope"), 404)


@pytest.mark.parametrize("path", [
    "/samples/nope.png", "/samples/index.json", "/samples/..%5c..%5cmodal_app.png", "/test_data/",
    "/samples/../server.py", "/out/unseen", "/webapp/server.py", "/docs", "/openapi.json"])
def test_nothing_else_is_reachable(path):
    assert is_error(client().get(path), 404)


def test_headers_are_on_every_answer(monkeypatch):
    monkeypatch.setattr(server, "review", lambda *a, **k: 1 / 0)
    c = client()
    answers = [c.get("/api/config"), c.get("/nope"), c.get("/samples/acme-1.png"),
               c.post("/api/check", json=CHECK)]
    assert is_error(answers[-1], 500)
    for r in answers:
        assert "default-src 'none'" in r.headers["content-security-policy"]
        assert r.headers["x-content-type-options"] == "nosniff"


# --------------------------------------------------------------------------- check

def test_check():
    c = client()
    assert c.post("/api/check", json=CHECK).json() == {
        "needs_review": False, "line_items": "ok", "total": "ok", "messages": [], "line_sum": 100.0}
    wrong = {**CHECK, "rows": [["Bolt", "61.00"], ["Nut", "40.00"]]}
    assert c.post("/api/check", json=wrong).json()["line_items"] == "mismatch"
    last = {**CHECK, "rows": CHECK["rows"][1:], "carried": 60.0}
    assert c.post("/api/check", json=last).json()["line_items"] == "ok"
    got = c.post("/api/check", json={**last, "carried": 59.0}).json()
    assert got["line_sum"] == 40.0 and "99.00 with earlier pages included" in got["messages"][0]


def test_a_figure_that_was_read_and_deleted_keeps_the_flag():
    c = client()
    first = {**CHECK["fields"], "discount": "1.00"}
    now = {"invoice_number": "A-1", "subtotal": " ", "tax": "", "total": "", "discount": ""}
    got = c.post("/api/check", json={**CHECK, "fields": now, "original": first}).json()
    assert got["needs_review"] and got["messages"] == [
        f"The {name} was read and is now blank." for name in ("subtotal", "tax", "total")]
    # Never read, or no original sent: nothing to say.
    for original in ({**first, "subtotal": "", "tax": "", "total": ""}, None):
        got = c.post("/api/check", json={**CHECK, "fields": now, "original": original}).json()
        assert not got["needs_review"]


def test_check_accepts_a_large_table():
    big = {**CHECK, "columns": [f"c{i}" for i in range(39)] + ["Amount"],
           "rows": [["a" * 4000] + ["1"] * 39] + [["1"] * 40] * 999}
    assert client().post("/api/check", json=big).json()["line_sum"] == 1000.0


@pytest.mark.parametrize("change,status", [
    ({"rows": [["a", "1"]] * 1001}, 422), ({"columns": ["a"] * 41}, 422),
    ({"rows": [["a" * 4001]]}, 422), ({"rows": [["1"] * 41]}, 422), ({"fields": None}, 422),
    ({"original": {"total": 5}}, 422), ({"rows": [["a" * 3000]] * 400}, 413)])
def test_check_input_is_bounded(change, status):
    assert is_error(client().post("/api/check", json={**CHECK, **change}), status)


def test_check_bad_json_and_rate():
    c = client(checks_per_minute=1)
    assert is_error(c.post("/api/check", content="{", headers={"Content-Type": "application/json"}), 422)
    assert is_error(c.get("/api/check"), 405)
    assert c.post("/api/check", json=CHECK).status_code == 200
    assert is_error(c.post("/api/check", json=CHECK), 429)


# --------------------------------------------------------------------------- uploads

def test_upload():
    c = client()
    r = send(c, pdf(2), name="C:\\my files\\March <b>.pdf")
    assert r.status_code == 202 and len(r.json()["job"]) >= 32
    got = wait(c, r.json()["job"])
    assert set(got) == {"state", "message", "elapsed", "result"} and got["state"] == "done"
    result = got["result"]
    assert (result["kind"], result["filename"], result["title"]) == (
        "upload", "March <b>.pdf", "March <b>")
    one, two = result["pages"]
    assert one["image"].startswith("data:image/jpeg;base64,") and one["rows"] == [["Bolt", "60.00"]]
    assert one["boxes"]["fields"]["invoice_number"] and (one["carried"], two["carried"]) == (0, 60)


def test_boxes_follow_a_rotated_page():
    page = read_invoice(pdf(rotate=90), fake)[0]
    x, y, w, h = page["boxes"]["fields"]["invoice_number"]
    assert page["width"] > page["height"] and x > 0.8 and h > w


def test_states_and_the_queue():
    go, entered = threading.Event(), threading.Event()

    def slow(data, on_state):
        entered.set()
        assert go.wait(5)
        return fake(data, on_state)

    c = client(slow, max_queue=2)
    a, b = send(c).json()["job"], send(c).json()["job"]
    assert entered.wait(5)
    first = c.get(f"/api/jobs/{a}").json()
    assert first["state"] == "starting" and "result" not in first
    assert c.get(f"/api/jobs/{b}").json()["state"] == "queued"
    assert is_error(send(c), 503)
    go.set()
    assert wait(c, a)["state"] == wait(c, b)["state"] == "done"
    assert send(c).status_code == 202


def test_failures_are_plain_and_a_result_expires():
    def broken(data, on_state):
        raise RuntimeError("secret path C:/x")

    c = client(broken)
    job = send(c).json()["job"]
    got = wait(c, job)
    assert got["state"] == "error" and "secret" not in got["message"] and "result" not in got
    c = client(job_minutes=0)
    job = send(c).json()["job"]
    for _ in range(300):
        if c.get(f"/api/jobs/{job}").status_code == 404:
            break
        time.sleep(0.01)
    assert is_error(c.get(f"/api/jobs/{job}"), 404) and not c.app.state.jobs.jobs


def test_one_failed_page_does_not_lose_the_others():
    pages = read_invoice(pdf(2), lambda d, s: [read(1), read(2, "ocr: x")])
    assert pages[0]["rows"] and not pages[1]["rows"]
    assert "could not be read" in pages[1]["reading_notes"][-1] and pages[1]["checks"]["needs_review"]
    with pytest.raises(RuntimeError):
        read_invoice(pdf(), lambda d, s: [read(1, "ocr: x")])


LOCKED = dict(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="a", owner_pw="b")


@pytest.mark.parametrize("data,says", [
    (b"\x89PNG not a pdf", "not a PDF"), (b"", "not a PDF"), (b"%PDF-1.7 nonsense", "damaged"),
    (pdf(**LOCKED), "password"), (pdf(6), "6 pages")])
def test_only_a_usable_pdf_is_accepted(data, says):
    c = client(uploads_per_hour=1)
    r = send(c, data)
    assert is_error(r, 400) and says in r.json()["error"]
    assert send(c).status_code == 202                         # a refused file is not counted


def test_upload_without_a_file():
    c = client()
    assert is_error(c.post("/api/extract"), 400)
    assert is_error(c.post("/api/extract", data={"file": "text"}), 400)
    assert is_error(c.post("/api/extract", content=b"x", headers={
        "Content-Type": "multipart/form-data"}), 400)


def test_size_is_counted_not_taken_from_the_header():
    c = client(max_mb=1)
    assert is_error(send(c, pdf() + b" " * server.MB), 413)
    sent = 0

    def body():
        nonlocal sent
        yield b'--x\r\nContent-Disposition: form-data; name="file"; filename="a.pdf"\r\n\r\n'
        for _ in range(50):
            sent += 1
            yield b" " * (server.MB // 10)

    r = c.post("/api/extract", content=body(), headers={
        "Content-Type": "multipart/form-data; boundary=x"})          # chunked: no length given
    assert is_error(r, 413) and "1 MB" in r.json()["error"]


def test_uploads_per_visitor():
    c = client(uploads_per_hour=2)
    for i in range(2):
        assert send(c, headers={"X-Forwarded-For": f"9.9.9.{i}"}).status_code == 202
    assert is_error(send(c, headers={"X-Forwarded-For": "9.9.9.9"}), 429)

    c = client(uploads_per_hour=1, trusted_proxies=1)
    assert send(c, headers={"X-Forwarded-For": "1.1.1.1, 9.9.9.1"}).status_code == 202
    assert is_error(send(c, headers={"X-Forwarded-For": "2.2.2.2, 9.9.9.1"}), 429)
    assert send(c, headers={"X-Forwarded-For": "1.1.1.1, 9.9.9.2"}).status_code == 202
    assert send(c, headers={"X-Forwarded-For": "2a00:1:2:3::1"}).status_code == 202
    assert is_error(send(c, headers={"X-Forwarded-For": "2a00:1:2:3::2"}), 429)


def test_bad_files_are_limited_too():
    c = client(uploads_per_hour=1)
    assert [send(c, b"x").status_code for _ in range(6)] == [400] * 5 + [429]


def test_a_hostile_file_is_stopped_and_the_server_keeps_answering():
    c = client(pdf_seconds=3)
    answers = []
    sender = threading.Thread(target=lambda: answers.append(send(c, hostile())))
    sender.start()
    slowest = polls = 0
    while sender.is_alive():
        start = time.perf_counter()
        assert c.get("/api/config").status_code == 200
        slowest, polls = max(slowest, time.perf_counter() - start), polls + 1
        time.sleep(0.02)
    assert polls > 20 and slowest < 1
    assert is_error(answers[0], 400) and "too complex" in answers[0].json()["error"]
    assert not extractor._running
    assert send(c).status_code == 202


def test_opening_files_counts_towards_the_queue(monkeypatch):
    go, entered = threading.Event(), threading.Event()
    real = extractor.look

    def slow(*args):
        entered.set()
        assert go.wait(5)
        return real(*args)

    monkeypatch.setattr(extractor, "look", slow)
    c, answers = client(max_queue=1), []
    first = threading.Thread(target=lambda: answers.append(send(c)))
    first.start()
    assert entered.wait(5)
    assert is_error(send(c), 503)
    go.set()
    first.join()
    assert answers[0].status_code == 202


def test_the_child_does_not_import_the_web_server():
    code = ("import sys, webapp.pdf_worker, webapp.results; "
            "print([m for m in ('fastapi', 'uvicorn', 'webapp.server') if m in sys.modules])")
    out = subprocess.run([sys.executable, "-c", code], cwd=extractor.ROOT, capture_output=True, text=True)
    assert out.stdout.strip().endswith("[]"), out.stdout + out.stderr


@pytest.fixture
def model(monkeypatch):
    """A stand-in for Ollama. The pipeline runs for real, in its own process."""
    class Handler(BaseHTTPRequestHandler):
        hang = threading.Event()
        hang.set()

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            Handler.hang.wait(20)
            found = {"columns": COLS, "rows": [["Bolt", "60.00"]], "invoice_number": "A-1",
                     "invoice_date": "", "subtotal": "", "discount": "", "tax": "", "total": "60.00"}
            body = ({"response": "INVOICE A-1 |Item|Amount| Bolt 60.00"} if "generate" in self.path
                    else {"message": {"content": json.dumps(found)}, "done_reason": "stop"})
            try:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())
            except OSError:
                pass

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("OLLAMA_URL", f"http://127.0.0.1:{srv.server_address[1]}")
    yield Handler.hang
    Handler.hang.set()
    srv.shutdown()
    srv.server_close()


@pytest.mark.parametrize("how", ["works", "fails", "hangs"])
def test_the_file_is_deleted(monkeypatch, tmp_path, model, how):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    if how == "fails":
        monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:9")
    if how == "hangs":
        model.clear()
        monkeypatch.setenv("JOB_SECONDS", "3")
    c = client(extractor.choose("ollama"))
    job = send(c, pdf() + b" " * 2 * server.MB).json()["job"]                # over 1 MB: spooled
    got = {"state": "queued"}
    until = time.monotonic() + 20
    seen = False
    while got["state"] not in ("done", "error") and time.monotonic() < until:
        got = c.get(f"/api/jobs/{job}").json()
        seen = seen or bool(list(tmp_path.glob("invoice-*/invoice.pdf")))
        time.sleep(0.01)
    assert got["state"] == ("done" if how == "works" else "error"), got
    if how == "works":
        assert got["result"]["pages"][0]["rows"] == [["Bolt", "60.00"]]
    if how == "hangs":
        assert "too long" in got["message"]
    assert seen and list(tmp_path.iterdir()) == [] and not extractor._running


def test_stopping_the_server_stops_the_child(model):
    model.clear()
    with client(extractor.choose("ollama")) as c:
        assert send(c).status_code == 202
        for _ in range(500):
            if extractor._running:
                break
            time.sleep(0.01)
        child, = extractor._running
    assert child.wait(5) is not None


def test_settings_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("MAX_PAGES", "3")
    assert Settings.from_env() == Settings(max_pages=3)


# --------------------------------------------------------------------------- webhook

@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.100.100.200",
    "168.63.129.16", "0.0.0.0", "224.0.0.1", "240.0.0.1", "255.255.255.255", "192.0.0.192",
    "198.18.0.1", "::", "::1", "fe80::1%3", "fc00::1", "fd00:ec2::254", "ff02::1", "fec0::1",
    "::ffff:127.0.0.1", "::ffff:169.254.169.254", "::127.0.0.1", "64:ff9b::a9fe:a9fe",
    "2002:7f00:1::", "2001:0:1::1", "2001:db8::1"])
def test_addresses_that_are_not_public(address):
    assert not server.is_public(address)


@pytest.mark.parametrize("address", ["8.8.8.8", "::ffff:8.8.8.8", "2606:4700::1111"])
def test_public_addresses(address):
    assert server.is_public(address)


@pytest.fixture
def hook(monkeypatch):
    """`hook.sent` holds what would go out; `hook.addresses` is what the name resolves to."""
    class Hook:
        addresses, answer, sent, lookups = ["2606:4700::1111", "93.184.215.14"], 200, [], 0

        def __call__(self, url="https://hook.example/in?a=1", **kw):
            return self.client.post("/api/webhook", json={"url": url, "payload": {"n": 1}, **kw})

    h = Hook()
    h.sent, h.client = [], client(webhooks_per_hour=50)

    def getaddrinfo(host, port, *a, **k):
        h.lookups += 1
        if not h.addresses:
            raise socket.gaierror("no such name")
        return [(0, 0, 0, "", (a, port)) for a in h.addresses]

    def answer(request):
        if isinstance(h.answer, Exception):
            raise h.answer
        h.sent.append(request)
        return httpx.Response(h.answer, headers={"Location": "https://127.0.0.1/"}, text="private")

    real = server.post_webhook
    monkeypatch.setattr(server, "post_webhook", lambda url, body: real(
        url, body, httpx.MockTransport(answer)))
    # Patched on the module `resolve` uses, not on the event loop, which TestClient needs.
    async def resolve(host):
        return [a[4][0] for a in getaddrinfo(host, 443)]
    monkeypatch.setattr(server, "resolve", resolve)
    return h


def test_webhook_connects_to_the_checked_address(hook):
    r = hook()
    assert r.json() == {"ok": True, "status": 200} and hook.lookups == 1
    sent, = hook.sent
    assert str(sent.url) == "https://93.184.215.14/in?a=1" and sent.content == b'{"n": 1}'
    assert sent.headers["host"] == sent.extensions["sni_hostname"] == "hook.example"


def test_webhook_does_not_follow_a_redirect_or_show_the_answer(hook):
    hook.answer = 302
    r = hook()
    assert r.json() == {"ok": False, "status": 302} and len(hook.sent) == 1
    hook.answer = 500
    assert hook().json() == {"ok": False, "status": 500}


@pytest.mark.parametrize("url", [
    "http://hook.example/", "ftp://hook.example/", "hook.example", "", "https://", "https://a\nb/",
    "https://user:pw@hook.example/", "https://hook.example:8443/", "file:///etc/passwd"])
def test_webhook_refuses_other_urls(hook, url):
    assert is_error(hook(url), 400) and not hook.sent and not hook.lookups


@pytest.mark.parametrize("addresses", [
    [], ["127.0.0.1"], ["93.184.215.14", "10.0.0.1"], ["93.184.215.14", "::ffff:169.254.169.254"]])
def test_webhook_refuses_a_name_with_any_private_address(hook, addresses):
    hook.addresses = addresses
    assert is_error(hook(), 400) and not hook.sent


def test_webhook_failure_size_and_rate(hook):
    hook.answer = httpx.ConnectError("refused by 10.0.0.1")
    assert is_error(hook(), 502) and "10.0" not in hook().text
    assert is_error(hook(payload={"a": "x" * 1_100_000}), 413)
    assert is_error(hook(payload=[1]), 422)
    hook.client, hook.answer = client(webhooks_per_hour=1), 200
    assert hook().status_code == 200
    assert is_error(hook(), 429)


def test_webhook_has_one_time_limit_for_everything(hook, monkeypatch):
    async def stuck(host):
        await server.asyncio.sleep(5)

    monkeypatch.setattr(server, "resolve", stuck)
    monkeypatch.setattr(server, "WEBHOOK_SECONDS", 0.05)
    assert is_error(hook(), 502)
