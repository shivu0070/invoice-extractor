"""Run the pipeline on a Modal GPU. Uploads the PDFs to Modal.

    modal run modal_app.py --pdfs path/to/pdfs --out out

Ollama and both models are baked into the image, so a cold start loads them from disk instead of
downloading them. There is no public URL here: only the account that owns the app can call it.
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
    })
    .add_local_python_source("invoice_extractor")
)

app = modal.App("invoice-extractor", image=image)


# One container at most, stopped a minute after the last request: this is the spending limit.
@app.cls(gpu="T4", max_containers=1, scaledown_window=60, timeout=900)
class Extractor:
    @modal.enter()
    def start(self) -> None:
        self.server = subprocess.Popen(["ollama", "serve"])
        for _ in range(60):
            try:
                with urllib.request.urlopen("http://127.0.0.1:11434/api/version", timeout=2) as r:
                    print("ollama", json.load(r)["version"])
                return
            except OSError:
                time.sleep(1)
        raise RuntimeError("Ollama did not start within 60 seconds")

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
            pages = [{**r.to_dict(), "markdown": r.markdown} for r in process_pdf(path)]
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
            (dst / f"{stem}.md").write_text(page.pop("markdown"), encoding="utf-8")
            (dst / f"{stem}.json").write_text(
                json.dumps(page, indent=2, ensure_ascii=False), encoding="utf-8")
            checks = page.get("checks", {})
            note = page.get("error") or f"{len(page['rows'])} row(s)" + (
                "  REVIEW: " + " ".join(checks["messages"]) if checks["needs_review"] else "")
            print(f"{page['page'][:48]:48s} {note}")
    print(f"\n{n_pages} page(s), {n_bad} failed, {seconds:.0f}s of GPU work "
          f"({seconds / max(n_pages, 1):.1f}s/page) -> {dst}")
