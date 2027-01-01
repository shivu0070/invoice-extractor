"""The demo's web server.

    python -m uvicorn webapp.server:app --port 8000 --no-proxy-headers

Samples are saved results and never reach a model. An upload is opened only in a separate process
that is killed if it takes too long. It stays in memory while it waits, its file is deleted when
that process ends, and its result is dropped a few minutes later.

Only `static/` and the sample images are served as files. `--no-proxy-headers` matters because
uvicorn otherwise believes X-Forwarded-For from any program on the same machine.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, FiniteFloat
from starlette.datastructures import MutableHeaders, UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import ClientDisconnect

from . import extractor
from .results import FIELDS, line_sum, review

HERE = Path(__file__).resolve().parent
STATIC, SAMPLES = HERE / "static", HERE / "samples"

MB = 1024 * 1024
#: The largest JSON body, for an edited page and for a webhook.
JSON_BYTES = MB
#: Form boundaries and headers around the file.
FORM_BYTES = 64 * 1024
#: A slow sender must not hold a connection for ever.
UPLOAD_SECONDS = 60
WEBHOOK_SECONDS = 10

HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
        "img-src 'self' data:; connect-src 'self'; manifest-src 'self'; form-action 'self'; "
        "base-uri 'none'; frame-ancestors 'none'"),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}

#: For errors raised by the framework, whose own words are not sentences.
SENTENCES = {
    400: "The request could not be understood. Reload the page and try again.",
    404: "There is nothing at this address. Go back to the start page.",
    405: "This address does not accept that kind of request. Go back to the start page.",
}

log = logging.getLogger("uvicorn.error")


@dataclass
class Settings:
    """Each one is set by the environment variable of the same name in capitals."""
    max_mb: int = 10
    max_pages: int = 5
    uploads_per_hour: int = 5
    webhooks_per_hour: int = 10
    checks_per_minute: int = 120
    max_queue: int = 5             #: uploads waiting or being read, for all visitors together
    job_minutes: int = 10          #: how long a finished result is kept
    pdf_seconds: int = 20          #: for opening and drawing one PDF
    trusted_proxies: int = 0       #: proxies in front that add to X-Forwarded-For

    @classmethod
    def from_env(cls) -> Settings:
        return cls(**{f.name: int(os.environ[f.name.upper()]) for f in fields(cls)
                      if os.environ.get(f.name.upper())})


class Limiter:
    """At most `count` uses per visitor in any `seconds`."""

    def __init__(self, count: int, seconds: float) -> None:
        self.count, self.seconds = count, seconds
        self.used: dict[str, deque] = {}
        self.lock = threading.Lock()

    def _recent(self, visitor: str) -> deque:
        old = time.monotonic() - self.seconds
        if len(self.used) > 1000:
            self.used = {v: q for v, q in self.used.items() if q and q[-1] > old}
        q = self.used.setdefault(visitor, deque())
        while q and q[0] <= old:
            q.popleft()
        return q

    def full(self, visitor: str) -> bool:
        with self.lock:
            return len(self._recent(visitor)) >= self.count

    def take(self, visitor: str) -> bool:
        with self.lock:
            q = self._recent(visitor)
            if len(q) >= self.count:
                return False
            q.append(time.monotonic())
            return True


@dataclass
class Job:
    id: str
    filename: str
    state: str = "queued"
    message: str = "Waiting for the invoice ahead to finish."
    created: float = field(default_factory=time.monotonic)
    finished: float = 0.0
    result: dict | None = None

    def set(self, state: str, message: str) -> None:
        self.message, self.state = message, state

    def view(self) -> dict:
        out = {"state": self.state, "message": self.message,
               "elapsed": round((self.finished or time.monotonic()) - self.created, 1)}
        return {**out, "result": self.result} if out["state"] == "done" else out


class Jobs:
    """One worker, so one invoice is read at a time. Nothing here is written to disk."""

    def __init__(self, extract, limit: int, keep_seconds: float) -> None:
        self.extract, self.limit, self.keep_seconds = extract, limit, keep_seconds
        self.jobs: dict[str, Job] = {}
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="invoice")

    def full(self, extra: int = 0) -> bool:
        return sum(not j.finished for j in list(self.jobs.values())) + extra >= self.limit

    def close(self) -> None:
        self.worker.shutdown(wait=False, cancel_futures=True)

    def add(self, filename: str, data: bytes, looked: list[dict]) -> Job:
        job = Job(secrets.token_urlsafe(24), filename)
        self.jobs[job.id] = job
        self.worker.submit(self._run, job, data, looked)
        return job

    def _run(self, job: Job, data: bytes, looked: list[dict]) -> None:
        job.set("starting", "Starting the reader. The first page takes the longest.")
        try:
            pages = extractor.read_invoice(data, looked, self.extract, job.set)
            job.result = {"id": job.id, "kind": "upload", "title": Path(job.filename).stem,
                          "filename": job.filename, "pages": pages}
            end = "done", "Done."
        except extractor.Rejected as e:
            end = "error", str(e)
        except Exception as e:                                    # noqa: BLE001
            log.error("upload failed: %s: %s", type(e).__name__, e)
            end = "error", "This invoice could not be read. Try again, or open one of the samples."
        job.finished = time.monotonic()
        job.set(*end)
        # A timer, not a sweep on the next request: the data goes even if nobody comes back.
        timer = threading.Timer(self.keep_seconds, self.jobs.pop, (job.id, None))
        timer.daemon = True
        timer.start()


# --------------------------------------------------------------------------- webhook

NOT_PUBLIC = ("That address was not found on the public internet. Check it, and use a public "
              "https address.")

#: Not covered by `is_global` on every Python version. 168.63.129.16 is a public address that
#: Azure machines use for their own metadata.
_BLOCKED = [ipaddress.ip_network(n) for n in (
    "100.64.0.0/10", "168.63.129.16/32", "192.0.0.0/24", "192.88.99.0/24", "198.18.0.0/15",
    # IPv6 ranges that carry an IPv4 address inside (Teredo, 6to4), or are for documentation.
    "2001::/23", "2001:db8::/32", "2002::/16", "3fff::/20")]
_PUBLIC_V6 = ipaddress.ip_network("2000::/3")


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if ip.version == 6 and ip not in _PUBLIC_V6:
        return False
    return (ip.is_global and not ip.is_multicast and not ip.is_reserved
            and not any(ip in n for n in _BLOCKED if n.version == ip.version))


async def resolve(host: str) -> list[str]:
    found = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(a[4][0] for a in found))


async def post_webhook(url: str, body: bytes, transport=None) -> int:
    """The receiver's status code. The body of its answer is never read."""
    try:
        target = httpx.URL(url.strip())
    except (httpx.InvalidURL, ValueError):
        raise HTTPException(400, "That is not a web address. It should start with https://.") from None
    if target.scheme != "https" or not target.host:
        raise HTTPException(400, "The webhook address must start with https://.")
    if target.userinfo or target.port not in (None, 443):
        raise HTTPException(400, "Use a plain https address, without a user name or port number.")
    try:
        addresses = await resolve(target.host)
    except (OSError, UnicodeError):
        addresses = []
    if not addresses or not all(map(is_public, addresses)):
        raise HTTPException(400, NOT_PUBLIC)

    # Connect to the address that was checked: a second lookup could give a different one. TLS
    # still verifies the name. IPv4 first, since not every host has IPv6.
    address = min(addresses, key=lambda a: ":" in a)
    # trust_env=False: a proxy named in the environment would do its own lookup.
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, transport=transport,
                                 timeout=WEBHOOK_SECONDS) as client:
        request = client.build_request(
            "POST", target.copy_with(host=address, fragment=None), content=body,
            headers={"Host": target.netloc.decode(), "Content-Type": "application/json",
                     "User-Agent": "invoice-extractor-demo"},
            extensions={"sni_hostname": target.raw_host.decode()})
        response = await client.send(request, stream=True)
        await response.aclose()
        return response.status_code


# --------------------------------------------------------------------------- app

Cell = Annotated[str, Field(max_length=4000)]


class CheckIn(BaseModel):
    columns: list[Cell] = Field(max_length=40)
    rows: list[Annotated[list[Cell], Field(max_length=40)]] = Field(max_length=1000)
    fields: dict[Cell, Cell] = Field(max_length=20)
    original: dict[Cell, Cell] | None = Field(None, max_length=20)      #: `fields` as first read
    carried: FiniteFloat = 0.0


class WebhookIn(BaseModel):
    url: str = Field(max_length=2000)
    payload: dict


class Guard:
    """Adds the headers to every answer, and stops reading a body that is over its limit. The
    size is counted as it arrives: the Content-Length header can be wrong or missing."""

    def __init__(self, app, max_mb: int) -> None:
        self.app, self.max_mb = app, max_mb

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path, seen = scope["path"], 0
        upload = path == "/api/extract"
        limit = self.max_mb * MB + FORM_BYTES if upload else JSON_BYTES

        async def counted():
            nonlocal seen
            message = await receive()
            seen += len(message.get("body", b""))
            if seen > limit:
                raise HTTPException(413, too_big(self.max_mb) if upload else
                                    "That is too much data to send at once. Remove some rows.")
            return message

        async def with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.update(HEADERS)
                headers["Cache-Control"] = (
                    "no-store" if path.startswith("/api/") else
                    "public, max-age=3600" if path.startswith("/samples/") else "no-cache")
            await send(message)

        await self.app(scope, counted, with_headers)


def too_big(max_mb: int) -> str:
    return f"This file is over {max_mb} MB. Upload a smaller PDF."


def clean_name(name: str | None) -> str:
    """Only ever shown, never used as a path."""
    base = re.split(r"[\\/]", name or "")[-1]
    return "".join(c for c in base if c.isprintable()).strip()[-120:] or "invoice.pdf"


def create_app(extract=None, settings: Settings | None = None) -> FastAPI:
    s = settings or Settings.from_env()
    index = json.loads((SAMPLES / "index.json").read_text(encoding="utf-8"))
    samples = {i["id"]: json.loads((SAMPLES / f"{i['id']}.json").read_text(encoding="utf-8"))
               for i in index}
    for page in (p for s_ in samples.values() for p in s_["pages"]):
        rows = [dict(zip(page["columns"], r)) for r in page["rows"]]
        page["checks"].setdefault("line_sum", round(line_sum(page["columns"], rows), 4))
    jobs = Jobs(extract, s.max_queue, s.job_minutes * 60)
    uploads = Limiter(s.uploads_per_hour, 3600)
    # A refused file does not use up an upload, but opening files is work, so tries are limited too.
    tries = Limiter(s.uploads_per_hour * 5, 3600)
    webhooks = Limiter(s.webhooks_per_hour, 3600)
    checks = Limiter(s.checks_per_minute, 60)

    # Opening a hostile file can keep a processor busy until it is stopped, so two at a time.
    lookers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="look")
    looking = 0

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        jobs.close()
        lookers.shutdown(wait=False, cancel_futures=True)
        extractor.stop_all()

    # No API docs page: it loads scripts from another site, which the headers forbid.
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.jobs = jobs
    app.add_middleware(Guard, max_mb=s.max_mb)

    def visitor(request: Request) -> str:
        host = request.client.host if request.client else ""
        if s.trusted_proxies:
            # Each proxy adds the address it saw at the end; anything before that is a claim.
            seen = [p.strip() for h in request.headers.getlist("x-forwarded-for")
                    for p in h.split(",")]
            if len(seen) >= s.trusted_proxies:
                host = seen[-s.trusted_proxies]
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            return host[:64]
        ip = getattr(ip, "ipv4_mapped", None) or ip
        # One IPv6 customer holds a whole /64, so single addresses would be no limit at all.
        return str(ip if ip.version == 4 else ipaddress.ip_network((ip, 64), strict=False))

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, e: StarletteHTTPException):
        ours = isinstance(e.detail, str) and e.detail.endswith((".", "?")) and " " in e.detail
        text = e.detail if ours else SENTENCES.get(e.status_code, SENTENCES[400])
        return JSONResponse({"error": text}, e.status_code, headers=e.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, e: RequestValidationError):
        first = e.errors()[0]
        where = ".".join(str(p) for p in first["loc"] if p != "body")[:80] or "body"
        return JSONResponse({"error": f"The data sent is not in the expected form ({where}: "
                                      f"{first['msg']}). Reload the page and try again."}, 422)

    @app.exception_handler(Exception)
    async def failed(request: Request, e: Exception):
        # This answer is made outside the middleware, so it needs the headers added here.
        return JSONResponse({"error": "Something went wrong on the server. Try again in a minute."},
                            500, headers=HEADERS)

    @app.api_route("/", methods=["GET", "HEAD"])
    def home():
        page = STATIC / "index.html"
        if not page.is_file():
            raise HTTPException(404, "The page is not built yet. The API is running.")
        return FileResponse(page)

    app.mount("/static", StaticFiles(directory=STATIC, check_dir=False))

    @app.get("/samples/{name}.png")
    def sample_image(name: str):
        # Compared with the names on disk, so a request can never spell out a path.
        path = next((p for p in SAMPLES.glob("*.png") if p.stem == name), None)
        if not path:
            raise HTTPException(404, "There is no such sample image. Go back to the start page.")
        return FileResponse(path)

    @app.get("/api/config")
    def config():
        return {"uploads": "on" if extract else "off", "max_mb": s.max_mb,
                "max_pages": s.max_pages, "per_hour": s.uploads_per_hour,
                "notice": getattr(extract, "notice", "")}

    @app.get("/api/samples")
    def sample_list():
        return index

    @app.get("/api/samples/{sid}")
    def sample(sid: str):
        if sid not in samples:
            raise HTTPException(404, "There is no such sample. Pick one from the list.")
        return samples[sid]

    @app.post("/api/check")
    def check(body: CheckIn, request: Request):
        if not checks.take(visitor(request)):
            raise HTTPException(429, "That is a lot of edits at once. Wait a minute and go on.")
        known = {k: body.fields.get(k, "") for k in FIELDS}
        return review(body.columns, body.rows, known, carried=body.carried,
                      original=body.original)

    @app.post("/api/extract", status_code=202)
    async def upload(request: Request):
        nonlocal looking
        if not extract:
            raise HTTPException(503, "Uploads are switched off right now. Open one of the samples "
                                     "to see how it works.")
        who = visitor(request)
        used_up = HTTPException(429, f"You have used your {s.uploads_per_hour} uploads for this "
                                     "hour. Try again later, or open one of the samples.")
        busy = HTTPException(503, "Many invoices are waiting right now. Try again in a few "
                                  "minutes, or open one of the samples.")
        # Before the file is read, so a refusal is cheap.
        if uploads.full(who) or not tries.take(who):
            raise used_up
        if jobs.full(looking):
            raise busy
        try:
            form = await asyncio.wait_for(request.form(max_files=1, max_fields=5), UPLOAD_SECONDS)
        except asyncio.TimeoutError:
            raise HTTPException(408, "The upload took too long. Check your connection and try "
                                     "again.") from None
        except ClientDisconnect:
            raise HTTPException(400, "The upload was interrupted. Try again.") from None
        except StarletteHTTPException as e:
            if e.status_code == 413:
                raise
            raise HTTPException(400, "Choose one PDF file and upload it again.") from None
        try:
            file = form.get("file")
            if not isinstance(file, UploadFile):
                raise HTTPException(400, "No file arrived. Choose a PDF and upload it again.")
            name, data = clean_name(file.filename), await file.read()
        finally:
            await form.close()                 # deletes the copy the form parser made
        if len(data) > s.max_mb * MB:
            raise HTTPException(413, too_big(s.max_mb))
        if jobs.full(looking):
            raise busy
        looking += 1
        try:
            looked = await asyncio.get_running_loop().run_in_executor(
                lookers, extractor.look, data, s.max_pages, s.pdf_seconds)
        except extractor.Rejected as e:
            raise HTTPException(400, str(e)) from None
        finally:
            looking -= 1
        # Again, now that nothing can come in between: other uploads arrived while this one was read.
        if jobs.full():
            raise busy
        if not uploads.take(who):
            raise used_up
        return {"job": jobs.add(name, data, looked).id}

    @app.get("/api/jobs/{job}")
    def job_state(job: str):
        found = jobs.jobs.get(job)
        if not found:
            raise HTTPException(404, "This result is no longer kept. Upload the invoice again.")
        return found.view()

    @app.post("/api/webhook")
    async def webhook(body: WebhookIn, request: Request):
        if not webhooks.take(visitor(request)):
            raise HTTPException(429, f"You have sent {s.webhooks_per_hour} webhooks this hour, "
                                     "which is the limit. Try again later.")
        try:
            data = json.dumps(body.payload, allow_nan=False).encode()
        except ValueError:
            raise HTTPException(400, SENTENCES[400]) from None
        try:
            # One limit for everything: a receiver that drips its answer resets httpx's own.
            status = await asyncio.wait_for(post_webhook(body.url, data), WEBHOOK_SECONDS)
        except (httpx.HTTPError, asyncio.TimeoutError):
            raise HTTPException(502, "The address did not accept a secure connection in time. "
                                     "Check it and try again.") from None
        return {"ok": 200 <= status < 300, "status": status}

    return app


app = create_app(extractor.choose())
