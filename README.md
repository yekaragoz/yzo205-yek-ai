# YEK AI — YZO 205 Operasyonel Yapay Zekâ Dönem Sonu Projesi

**Türk Hava Kurumu Üniversitesi — YZO 205 Operasyonel Yapay Zekâ** dersi kapsamında geliştirilen, **QLoRA ile ince ayar (fine-tune) yapılmış `Turkish-Gemma-9B` (GGUF Q4_K_M)** tabanlı, **canlı çoklu kaynak RAG**, **sesli soru (STT)** ve **sesli yanıt (TTS)** özellikli, Docker konteynerleri ile **AWS EC2 + Apache (Port 80)** üzerinde yayınlanan tam kapsamlı yapay zekâ sohbet uygulaması.

- **Öğrenci:** Yusuf Efe Karagöz (`250563004`)
- **Hugging Face Modeli:** https://huggingface.co/yekaragoz/turkish-gemma-9b-yzo205-gguf
- **Docker Hub (Backend / LLM API):** https://hub.docker.com/r/yekaragoz/yzo205-llm-api (`yekaragoz/yzo205-llm-api:v2`)
- **Docker Hub (Frontend / Web UI):** https://hub.docker.com/r/yekaragoz/yzo205-web-ui (`yekaragoz/yzo205-web-ui:v2`)

---

## Sistem Mimarisi

```text
Tarayıcı (http://<EC2_PUBLIC_IP>)
        │  Port 80 (HTTP)
        ▼
Apache Reverse Proxy (ProxyPass -> 127.0.0.1:8501, SSE uyumlu)
        │
        ▼
[Konteyner 1: web-ui]  (yekaragoz/yzo205-web-ui:v2)
  • FastAPI + Modern Responsive Web Arayüzü (HTML/CSS/JS)
  • Bonus STT: faster-whisper (tiny, int8 CPU, 16 kHz PCM WAV)
  • Bonus TTS: Microsoft Edge-TTS / gTTS (TR & EN)
  • SQLite kalıcı sohbet geçmişi (/app/data/chats.db)
        │  Docker Bridge Ağı (chat-net) -> http://llm-api:8000
        ▼
[Konteyner 2: llm-api] (yekaragoz/yzo205-llm-api:v2)
  • FastAPI + Resmi llama.cpp server (KV-Cache / prompt caching)
  • Model: Turkish-Gemma-9B QLoRA Fine-Tune (Q4_K_M GGUF)
  • Deep Research RAG v5.1:
      - Canlı Araçlar: Tarih/Saat (UTC/TSİ), Open-Meteo Hava Durumu,
        Döviz Kuru, Deprem, Spor, Kesin Matematik Motoru, PDF/TXT Okuyucu
      - Çoklu Web & Ansiklopedi Arama: Serper / Tavily (opsiyonel),
        Türkçe Wikipedia API, Google News RSS ve paralel kaynak puanlama
```

---

## Öne Çıkan Özellikler

- **Özel Fine-Tune Edilmiş Türkçe/İngilizce 9B LLM:** `ytu-ce-cosmos/Turkish-Gemma-9b-v0.1` modeli QLoRA ile ince ayarlanıp birleştirilmiş ve `Q4_K_M` GGUF formatında Hugging Face üzerinde yayınlanmıştır.
- **Gerçek Zamanlı Akış (SSE Streaming) & KV Cache:** `llama-server` üzerinde `--cache-prompt` ve sabit sistem istemi ile hızlı ilk token süresi; 5 saniyelik `keep-alive` sinyalleri ile kesintisiz yanıt akışı.
- **Çoklu Kaynak RAG & Canlı Araçlar:** Doğal dildeki sorguları sıfır gecikmeli temizleyerek Wikipedia, haber akışları ve arama API'lerinden çapraz doğrulanmış özetler üretir; hava durumu, güncel tarih/saat, döviz ve matematik sorularını canlı araçlarla yanıtlar.
- **Bonus — Sesten Metne (STT):** `ffmpeg` ile 16 kHz mono PCM WAV'a dönüştürülen mikrofon veya yüklenen ses kayıtları RAM'de hazır tutulan `faster-whisper` modeliyle yazıya çevrilir.
- **Bonus — Metinden Sese (TTS):** Asistan yanıtları tek tıkla (veya otomatik sesli yanıt modunda) Türkçe/İngilizce sesli olarak okunur.
- **Kalıcı ve Dayanıklı Yayın:** Konteynerler `--restart unless-stopped` politikasıyla çalışır; SSH bağlantısı kapansa veya sunucu yeniden başlasa dahi uygulama kesintisiz hizmet vermeye devam eder.

---

## Proje Dizin Yapısı

```text
yzo205-proje/
├── llm-api/                 # FastAPI + llama.cpp server + Deep Research RAG v5.1
│   ├── app.py               # LLM servisi, SSE streaming, KV-cache ve PDF okuma uç noktaları
│   ├── rag_engine.py        # Çoklu kaynak RAG, sorgu temizleme ve canlı araçlar
│   ├── download_model.py    # Hugging Face GGUF model indirici
│   ├── Dockerfile           # llama.cpp:server tabanlı üretim imajı
│   └── requirements.txt
├── web-ui/                  # FastAPI Web Arayüzü + STT (Whisper) + TTS (Edge-TTS) + SQLite
│   ├── server.py            # Proxy, SSE akışı, /stt, /tts ve SQLite sohbet API'si
│   ├── static/              # index.html, style.css, app.js
│   ├── Dockerfile           # Python 3.11 + ffmpeg + önceden paketli Whisper tiny
│   └── requirements.txt
├── fine-tune/               # QLoRA eğitim, birleştirme ve yerel test betikleri
│   ├── train_gemma9b_surgical.py
│   ├── merge_gemma9b.py
│   └── ...
└── streamlit-ui/            # İlk prototip Streamlit arayüzü
```

---

## AWS EC2 Üzerinde Kurulum ve Çalıştırma

### 1. Docker Ağı ve Konteynerlerin Başlatılması

```bash
# Ortak Docker köprü ağı oluştur
docker network create chat-net

# 1) LLM API konteynerini başlat (opsiyonel SERPER_API_KEY / TAVILY_API_KEY ile)
docker run -d --name llm-api \
  --network chat-net \
  --restart unless-stopped \
  -e N_CTX=4096 \
  -e SERPER_API_KEY="<OPSIYONEL_SERPER_ANAHTARI>" \
  -e TAVILY_API_KEY="<OPSIYONEL_TAVILY_ANAHTARI>" \
  yekaragoz/yzo205-llm-api:v2

# 2) Web UI konteynerini başlat (yalnızca localhost:8501 üzerinden Apache'ye açılır)
docker run -d --name web-ui \
  --network chat-net \
  --restart unless-stopped \
  -v yekai-chat-data:/app/data \
  -p 127.0.0.1:8501:8501 \
  -e API_URL=http://llm-api:8000 \
  yekaragoz/yzo205-web-ui:v2
```

### 2. Apache Port 80 Ters Vekil (Reverse Proxy) Yapılandırması

```apache
<VirtualHost *:80>
    ProxyPreserveHost On
    ProxyRequests Off
    ProxyTimeout 240
    ProxyPass / http://127.0.0.1:8501/ flushpackets=on
    ProxyPassReverse / http://127.0.0.1:8501/
</VirtualHost>
```

Kurulum tamamlandıktan sonra uygulama doğrudan **`http://<EC2_PUBLIC_IP>`** adresinden (port numarası olmadan) erişilebilir.

---

## Güvenlik Notu

Bu depoda hiçbir özel SSH anahtarı (`.pem`), API anahtarı (`.env`), parola veya erişim belirteci yer almamaktadır. Opsiyonel web arama API anahtarları yalnızca çalışma zamanında ortam değişkeni (`-e`) olarak sağlanır.
