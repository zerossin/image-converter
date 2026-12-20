FROM scratch AS conversion-check
COPY --chmod=0444 test_conversion.py /test_conversion.py

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8

WORKDIR /app

# Render one bounded page per Poppler process.
RUN apt-get update \
    && apt-get install -y --no-install-recommends poppler-utils \
    && command -v pdfinfo \
    && command -v pdftoppm \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY --chmod=0444 app.py pdf_pages.py ./
COPY static/ ./static/
COPY templates/ ./templates/
RUN mkdir -p uploads && chown 65534:65534 uploads && chmod -R a+rX static templates
USER 65534:65534

# Smoke-test the actual runtime packages with synthetic files before publication.
RUN --network=none --mount=type=bind,from=conversion-check,source=/test_conversion.py,target=/app/test_conversion.py \
    python -B /app/test_conversion.py

EXPOSE 5000

CMD ["gunicorn", "--no-control-socket", "--bind", "0.0.0.0:5000", "app:app"]
