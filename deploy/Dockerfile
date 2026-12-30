FROM python:3.12-slim-bookworm AS bootstrap
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY deploy/bootstrap.py deploy/prepare_models.py ./deploy/
COPY pdf_ocr_module/ocr_service/models/manifest.json ./pdf_ocr_module/ocr_service/models/

FROM bootstrap AS runtime
ENV PYTHONPATH=/app/pdf_system:/app/pdf_ocr_module HOME=/home/pdf
RUN useradd --create-home --uid 10001 pdf && install -d -o pdf -g pdf /data
COPY pdf_system/requirements.txt ./pdf_system/
COPY pdf_ocr_module/ocr_service/requirements.txt ./pdf_ocr_module/ocr_service/
RUN python -m pip install --no-cache-dir -r pdf_system/requirements.txt -r pdf_ocr_module/ocr_service/requirements.txt
ENTRYPOINT ["python", "deploy/bootstrap.py"]

FROM runtime AS api
COPY deploy/smoke.py ./deploy/
COPY pdf_system/backend/ ./pdf_system/backend/
COPY pdf_ocr_module/ocr_service/ ./pdf_ocr_module/ocr_service/
USER pdf
CMD ["api"]

FROM runtime AS worker
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*
# Use the project's CPU versions for the inference stack, without re-pinning
# the host's test runner or installing the unrelated Windows environment.
COPY pdf_ocr_module/ocr_service/environment-service-lock.txt /tmp/ocr-lock.txt
RUN grep -Ei '^(albucore|albumentations|lmdb|matplotlib|paddlepaddle|pyclipper|rapidfuzz|scikit-image|scipy|setuptools|shapely|tqdm)==' /tmp/ocr-lock.txt > /tmp/cpu.txt \
    && grep -q '^paddlepaddle==' /tmp/cpu.txt \
    && python -m pip install --no-cache-dir -r /tmp/cpu.txt -r pdf_ocr_module/ocr_service/requirements.txt \
    && python -m pip check
COPY pdf_system/backend/ ./pdf_system/backend/
COPY pdf_ocr_module/ocr_service/ ./pdf_ocr_module/ocr_service/
USER pdf
CMD ["worker"]
