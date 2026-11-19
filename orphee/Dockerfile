FROM python:3.11-slim

WORKDIR /app

# Python runtime flags
ENV PYTHONDONTWRITEBYTECODE=1 \
  PYTHONUNBUFFERED=1

# ffmpeg + curl + unzip + Deno
RUN apt-get update && apt-get install -y --no-install-recommends \
  ffmpeg \
  curl \
  unzip \
  && curl -fsSL https://github.com/denoland/deno/releases/latest/download/deno-x86_64-unknown-linux-gnu.zip -o /tmp/deno.zip \
  && unzip /tmp/deno.zip -d /usr/local/bin \
  && rm /tmp/deno.zip \
  && rm -rf /var/lib/apt/lists/*

# Dépendances Python (dont bgutil-ytdlp-pot-provider)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# yt-dlp séparé pour pouvoir le mettre à jour sans rebuild complet
RUN pip install --no-cache-dir --upgrade yt-dlp

# Code applicatif
COPY app/ /app/app/
COPY fonts/ /app/fonts/
COPY scripts/ /app/scripts/
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 8000

ENV UVICORN_HOST=0.0.0.0 \
  UVICORN_PORT=8000 \
  UVICORN_LOG_LEVEL=info

CMD ["/entrypoint.sh"]
