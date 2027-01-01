"""The pipeline on a Modal GPU, and the public demo page in front of it. PDFs go to Modal.

    modal deploy modal_app.py                                 # the demo page
    modal run modal_app.py --pdfs path/to/pdfs --out out      # a folder of invoices

Ollama and both models are baked into the image, so a cold start loads them from disk instead of
downloading them. The page is public and runs without a GPU. Only it can call the GPU, and it limits
how many uploads it passes on each day.
"""
from __future__ import annotations

import json
import subprocess
import time
import urllib.request
from pathlib import Path

import modal

OCR_MODEL = "maternion/LightOnOCR-2:1b"
LLM_MODEL = "llama3.2:3b-instruct-q4_K_M"
MAX_PAGES = 20

def warm_up() -> None:
    """Run once while the image is built, on the same kind of GPU. The driver compiles code the
    first time a model runs and keeps it in `CUDA_CACHE_PATH`, which then ships with the image."""
    import base64
    import io

    from PIL import Image, ImageDraw

    page = Image.new("RGB", (1090, 1540), "white")
    draw = ImageDraw.Draw(page)
    for i, line in enumerate(["INVOICE A-1", "Item  Qty  Amount", "Bolt  6  60.00", "Total  60.00"]):
        draw.text((80, 100 + 40 * i), line, fill="black")
    png = io.BytesIO()
    page.save(png, format="PNG")

    server = subprocess.Popen(["ollama", "serve"])
    try:
        wait_for_ollama()
        ask(OCR_MODEL, prompt="Read this page.", images=[base64.b64encode(png.getvalue()).decode()],
            options={"num_predict": 64})
        ask(LLM_MODEL, prompt="Reply with the word ready.",
            options={"num_ctx": 8192, "num_predict": 8})
    finally:
        server.terminate()
        server.wait()


def wait_for_ollama() -> None:
    for _ in range(60):
        try:
            with urllib.request.urlopen("http://127.0.0.1:11434/api/version", timeout=2) as r:
                print("ollama", json.load(r)["version"])
            return
        except OSError:
            time.sleep(1)
    raise RuntimeError("Ollama did not start within 60 seconds")


def ask(model: str, **request) -> None:
    body = json.dumps({"model": model, "stream": False, **request}).encode()
    call = urllib.request.Request("http://127.0.0.1:11434/api/generate", data=body,
                                  headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(call, timeout=600) as r:
        r.read()


image = (
    # A named base, not `debian_slim`: that follows the workspace's image-builder setting, and the
    # oldest one still points at a Debian release whose packages have been taken down.
    modal.Image.from_registry("python:3.11-slim-bookworm")
    .apt_install("curl", "ca-certificates", "zstd", "tesseract-ocr")
    .pip_install("pymupdf", "pillow", "opencv-python-headless", "numpy")
    .run_commands(
        "curl -fsSL https://ollama.com/install.sh | sh",
        "ollama serve & for i in $(seq 30); do ollama list && break; sleep 1; done; "
        f"ollama pull {OCR_MODEL} && ollama pull {LLM_MODEL}",
    )
    .env({
        "OCR_MODEL": OCR_MODEL,
        "LLM_MODEL": LLM_MODEL,
        "LLM_NUM_CTX": "8192",
        # A T4 has room for both models, so neither is evicted between the two stages.
        "OLLAMA_MAX_LOADED_MODELS": "2",
        "OLLAMA_KEEP_ALIVE": "-1",
        "CUDA_CACHE_PATH": "/root/.cuda-cache",
        "CUDA_CACHE_MAXSIZE": "2147483648",
    })
    .run_function(warm_up, gpu="T4", timeout=900)
    .add_local_python_source("invoice_extractor")
)

app = modal.App("invoice-extractor", image=image)

web_image = (
    modal.Image.from_registry("python:3.11-slim-bookworm")
    .pip_install("fastapi==0.162.5", "uvicorn==0.54.0", "python-multipart==0.0.32",
                 "httpx==0.29.0", "pymupdf==1.28.2", "pillow==12.3.0", "numpy==2.2.6",
                 "opencv-python-headless==5.1.0.95")
    .env({"EXTRACTOR": "modal", "UPLOADS_PER_DAY": "8", "JOB_SECONDS": "900"})
    .add_local_dir(Path(__file__).parent / "webapp", "/root/webapp", ignore=["**/__pycache__"])
    .add_local_python_source("invoice_extractor")
)


# One container: jobs and limits are held in its memory. Small, because anyone can keep it awake.
@app.function(image=web_image, cpu=0.25, memory=512, max_containers=1, scaledown_window=120,
              timeout=120)
@modal.concurrent(max_inputs=100)
@modal.asgi_app()
def web():
    from webapp.server import app as page

    return page


# One container at most, stopped a minute after the last request: this is the spending limit.
@app.cls(gpu="T4", max_containers=1, scaledown_window=60, timeout=900)
class Extractor:
    @modal.enter()
    def start(self) -> None:
        self.server = subprocess.Popen(["ollama", "serve"])
        wait_for_ollama()
        self.load_models()

    def load_models(self) -> None:
        """Both models on the GPU before the first page. Reading the files through first is far
        quicker than letting Ollama fetch them from the image piece by piece."""
        t0 = time.time()
        subprocess.run("cat /root/.ollama/models/blobs/* /root/.cuda-cache/*/*/* "
                       "/usr/local/lib/ollama/cuda_v13/* > /dev/null 2>&1", shell=True)
        print(f"model files read in {time.time() - t0:.0f}s")
        for model, options in ((OCR_MODEL, {}), (LLM_MODEL, {"num_ctx": 8192})):
            ask(model, options=options)
            print(f"{model} loaded at {time.time() - t0:.0f}s")

    @modal.exit()
    def stop(self) -> None:
        self.server.terminate()

    @modal.method()
    def extract(self, name: str, data: bytes) -> dict:
        """One PDF -> `{seconds, pages: [{..., markdown}]}`. The file is deleted afterwards."""
        import tempfile

        import fitz

        from invoice_extractor.core.pipeline import process_pdf

        with fitz.open(stream=data, filetype="pdf") as doc:
            if len(doc) > MAX_PAGES:
                raise ValueError(f"{len(doc)} pages; the limit is {MAX_PAGES}")

        t0 = time.time()
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / Path(name).name
            path.write_bytes(data)
            pages = [{**r.to_dict(), "markdown": r.markdown, "carried": r.carried}
                     for r in process_pdf(path)]
        return {"seconds": round(time.time() - t0, 1), "pages": pages}


@app.local_entrypoint()
def main(pdfs: str, out: str = "out") -> None:
    src, dst = Path(pdfs), Path(out)
    files = [src] if src.is_file() else sorted(src.glob("*.pdf"))
    if not files:
        raise SystemExit(f"no PDFs in {src}")
    dst.mkdir(parents=True, exist_ok=True)

    n_pages = n_bad = 0
    seconds = 0.0
    worker = Extractor()
    for f in files:
        try:
            got = worker.extract.remote(f.name, f.read_bytes())
        except Exception as e:                                    # noqa: BLE001
            n_bad += 1
            print(f"FAIL {f.name}: {e}")
            continue
        seconds += got["seconds"]
        for page in got["pages"]:
            n_pages += 1
            n_bad += "error" in page
            stem = page["page"].replace("#", "_")
            page.pop("carried")
            (dst / f"{stem}.md").write_text(page.pop("markdown"), encoding="utf-8")
            (dst / f"{stem}.json").write_text(
                json.dumps(page, indent=2, ensure_ascii=False), encoding="utf-8")
            checks = page.get("checks", {})
            note = page.get("error") or f"{len(page['rows'])} row(s)" + (
                "  REVIEW: " + " ".join(checks["messages"]) if checks["needs_review"] else "")
            print(f"{page['page'][:48]:48s} {note}")
    print(f"\n{n_pages} page(s), {n_bad} failed, {seconds:.0f}s of GPU work "
          f"({seconds / max(n_pages, 1):.1f}s/page) -> {dst}")
