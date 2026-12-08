FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/data \
    DATABASE_URL=sqlite:////data/docvault.db \
    STAGING_DIR=/data/staging \
    LOCAL_STORAGE_DIR=/data/archive

# OCR : Tesseract + langues francaise, anglaise et arabe (+ OSD : orientation et ecriture) ;
# OCRmyPDF pour les PDF/A cherchables (facultatif mais recommande)
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-fra tesseract-ocr-eng tesseract-ocr-ara tesseract-ocr-osd ocrmypdf \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
COPY agent.manifest.json .
COPY scripts/demo_scenario.py scripts/generate_samples.py scripts/submit_agent.py ./scripts/

RUN useradd --create-home --uid 1000 docvault \
 && mkdir -p /data && chown -R docvault:docvault /data
USER docvault
VOLUME ["/data"]

EXPOSE 8090

HEALTHCHECK --interval=5s --timeout=10s --start-period=20s --retries=12 \
  CMD python -c "import httpx,sys; r = httpx.get('http://localhost:8090/health', timeout=8).json(); sys.exit(0 if r['status']=='ok' and r['data']['composants']['stockage']['ok'] else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8090", "--proxy-headers", "--forwarded-allow-ips", "*"]
