FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DATA_DIR=/data \
    WORK_DIR=/tmp/pdfbot

# poppler-utils : watermark preview rendering (pdftoppm)
# libraqm0 + libfribidi0 : correct Arabic shaping / right-to-left in Pillow
# fonts : Arabic-capable fonts for text watermarks
RUN apt-get update && apt-get install -y --no-install-recommends \
        poppler-utils libraqm0 libfribidi0 \
        fonts-noto-core fonts-hosny-amiri fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && (pip install --no-cache-dir cryptg || echo "cryptg not installed (optional speed-up)")

COPY . .

# Railway mounts the Volume at /data when the container starts (root user).
CMD ["python", "main.py"]
