FROM ghcr.io/ggml-org/llama.cpp:server

ENTRYPOINT []
WORKDIR /srv/api

ARG MODEL_REPO=yekaragoz/turkish-gemma-9b-yzo205-gguf
ARG MODEL_FILE=turkish-gemma-9b-yzo205-Q4_K_M.gguf
ENV MODEL_REPO=${MODEL_REPO}
ENV MODEL_FILE=${MODEL_FILE}
ENV MODEL_DIR=/srv/api/models
ENV MODEL_DISPLAY="yekaragoz/turkish-gemma-9b-yzo205-gguf (Q4_K_M)"
ENV LD_LIBRARY_PATH=/app:/usr/local/lib
ENV PYTHONUNBUFFERED=1

# Sıfır C++ derlemesi! Resmi hazır llama-server üzerine sadece Python + paketleri kuruyoruz
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 python3-pip \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip3 install --no-cache-dir --break-system-packages -r requirements.txt

# Fine-tune edilmiş 9B GGUF modelini imajın içine paketle
COPY download_model.py .
RUN python3 download_model.py

COPY rag_engine.py app.py ./

EXPOSE 8000

CMD ["python3", "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
