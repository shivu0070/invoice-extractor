# The demo page and the pipeline code. The models are not in here: they run in Ollama, which
# compose.yaml starts beside it. On its own this image serves the samples:
#
#     docker build -t invoice-extractor .
#     docker run --rm -p 127.0.0.1:8000:8000 invoice-extractor
#
# `docker build --target test .` also runs the tests.
FROM python:3.11-slim-bookworm AS app

# Tesseract is used only to turn a page the right way up.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-osd \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt requirements-web.txt constraints.txt ./
# A container has no screen, so OpenCV without the window libraries.
RUN sed -i 's/^opencv-python$/opencv-python-headless/' requirements.txt \
    && pip install --no-cache-dir -r requirements-web.txt -c constraints.txt

COPY invoice_extractor ./invoice_extractor
COPY webapp ./webapp

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN useradd --system --uid 10001 --no-create-home app
USER app

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/config', timeout=4)"]
CMD ["python", "-m", "uvicorn", "webapp.server:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]


FROM app AS test
USER root
RUN pip install --no-cache-dir pytest==8.4.2
COPY scripts ./scripts
COPY tests ./tests
COPY examples ./examples
USER app
RUN python -m pytest -q -p no:cacheprovider


# Last, so that a plain `docker build` gives the app and skips the tests.
FROM app
