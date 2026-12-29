FROM python:3.11-slim

WORKDIR /app

ENV PYTHONUNBUFFERED=1
ENV API_URL=http://llm-api:8000
ENV WHISPER_CACHE=/app/whisper_cache
ENV WHISPER_MODEL=tiny

# Windows Docker/WSL2 ortamında IPv6 zaman aşımına takılmaması için IPv4 önceliği
RUN echo "precedence ::ffff:0:0/96  100" >> /etc/gai.conf

# Ses dosyalarını (WebM/OGG/MP3/M4A/WAV) STT için çözmek üzere ffmpeg kuruyoruz
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Whisper tiny (~75 MB) modelini imaj içine önceden indir (demo günü bekleme olmasın!)
RUN python -c "from faster_whisper import WhisperModel; WhisperModel('tiny', device='cpu', compute_type='int8', download_root='/app/whisper_cache'); print('Whisper tiny hazır!')"

COPY server.py .
COPY static ./static

EXPOSE 8501

CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8501"]
