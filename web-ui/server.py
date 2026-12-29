import asyncio
import io
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import edge_tts
import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from gtts import gTTS
from pydantic import BaseModel

API_URL = os.getenv("API_URL", "http://llm-api:8000").rstrip("/")
WHISPER_CACHE = os.getenv("WHISPER_CACHE", os.path.join(tempfile.gettempdir(), "yzo205_whisper"))
WHISPER_MODEL_NAME = os.getenv("WHISPER_MODEL", "tiny")
WHISPER_CPU_THREADS = max(1, int(os.getenv("WHISPER_CPU_THREADS", "2")))

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")

_whisper_lock = threading.Lock()
_whisper_model = None
_stt_timing_lock = threading.Lock()
_last_stt_timing: Dict[str, Any] = {"ts": 0.0, "stt_s": 0.0, "text": ""}


def _preload_whisper_bg() -> None:
    t0 = time.time()
    try:
        get_whisper_model()
        print(
            f"[STT] Whisper modeli RAM'e önceden yüklendi ({WHISPER_MODEL_NAME}, int8, cpu_threads={WHISPER_CPU_THREADS}, {time.time() - t0:.2f}s)",
            flush=True,
        )
    except Exception as exc:
        print(f"[STT] Whisper ön yükleme uyarısı (ilk istekte yüklenecek): {exc}", flush=True)


@asynccontextmanager
async def _ui_lifespan(_app: FastAPI):
    threading.Thread(target=_preload_whisper_bg, daemon=True, name="whisper-preload").start()
    yield


app = FastAPI(title="YEK AI Studio Web UI (Chat + STT + TTS + Translate + Media Studio)", lifespan=_ui_lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# ==================== SQLITE SOHBET GEÇMİŞİ (HTTP & HTTPS ORTAK SENKRON) ====================
CHAT_DB_PATH = os.getenv("CHAT_DB_PATH", "/app/data/chats.db")
_db_lock = threading.Lock()


def _resolve_chat_db_path() -> str:
    global CHAT_DB_PATH
    try:
        parent = os.path.dirname(os.path.abspath(CHAT_DB_PATH))
        if parent:
            os.makedirs(parent, exist_ok=True)
        return CHAT_DB_PATH
    except OSError:
        CHAT_DB_PATH = os.path.join(tempfile.gettempdir(), "yekai_chats.db")
        return CHAT_DB_PATH


def _db_connect() -> sqlite3.Connection:
    conn = sqlite3.connect(_resolve_chat_db_path(), timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _init_chat_db() -> None:
    with _db_lock:
        conn = _db_connect()
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chats (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL DEFAULT 'Yeni Sohbet',
                    messages_json TEXT NOT NULL DEFAULT '[]',
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.commit()
        finally:
            conn.close()


_init_chat_db()


def _db_list_chats(limit: int = 40) -> List[Dict[str, Any]]:
    with _db_lock:
        conn = _db_connect()
        try:
            rows = conn.execute(
                "SELECT id, title, messages_json, updated_at FROM chats ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        finally:
            conn.close()
    result: List[Dict[str, Any]] = []
    for r in rows:
        try:
            msgs = json.loads(r["messages_json"] or "[]")
            if not isinstance(msgs, list):
                msgs = []
        except Exception:
            msgs = []
        result.append(
            {
                "id": r["id"],
                "title": r["title"] or "Yeni Sohbet",
                "messages": msgs,
                "updated_at": float(r["updated_at"] or 0.0),
            }
        )
    return result


def _db_upsert_chat(chat_id: str, title: str, messages: List[Dict[str, Any]], updated_at: Optional[float] = None) -> Dict[str, Any]:
    cid = (chat_id or "").strip()[:120]
    if not cid:
        raise ValueError("Geçersiz sohbet ID")
    clean_title = (title or "Yeni Sohbet").strip()[:160] or "Yeni Sohbet"
    clean_msgs = messages if isinstance(messages, list) else []
    ts = float(updated_at) if updated_at is not None else time.time()
    payload_json = json.dumps(clean_msgs, ensure_ascii=False)
    with _db_lock:
        conn = _db_connect()
        try:
            conn.execute(
                """
                INSERT INTO chats (id, title, messages_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    messages_json = excluded.messages_json,
                    updated_at = excluded.updated_at
                """,
                (cid, clean_title, payload_json, ts),
            )
            conn.commit()
        finally:
            conn.close()
    return {"id": cid, "title": clean_title, "messages": clean_msgs, "updated_at": ts}


def _db_import_chats(chats: List[Dict[str, Any]]) -> int:
    inserted = 0
    now = time.time()
    with _db_lock:
        conn = _db_connect()
        try:
            for idx, c in enumerate(chats[:40]):
                cid = str(c.get("id") or "").strip()[:120]
                msgs = c.get("messages") if isinstance(c.get("messages"), list) else []
                if not cid or not msgs:
                    continue
                title = (str(c.get("title") or "Yeni Sohbet")).strip()[:160] or "Yeni Sohbet"
                ts = float(c.get("updated_at") or (now - idx * 0.01))
                cur = conn.execute(
                    "INSERT OR IGNORE INTO chats (id, title, messages_json, updated_at) VALUES (?, ?, ?, ?)",
                    (cid, title, json.dumps(msgs, ensure_ascii=False), ts),
                )
                if cur.rowcount > 0:
                    inserted += 1
            conn.commit()
        finally:
            conn.close()
    return inserted


def _db_delete_chat(chat_id: str) -> bool:
    cid = (chat_id or "").strip()[:120]
    if not cid:
        return False
    with _db_lock:
        conn = _db_connect()
        try:
            cur = conn.execute("DELETE FROM chats WHERE id = ?", (cid,))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

VOICES = {
    "tr_female": "tr-TR-EmelNeural",
    "tr_male": "tr-TR-AhmetNeural",
    "en_male": "en-US-AndrewNeural",
    "en_female": "en-US-JennyNeural",
}

LANG_VOICES = {
    "tr": "tr-TR-EmelNeural",
    "en": "en-US-AndrewNeural",
    "de": "de-DE-KatjaNeural",
    "fr": "fr-FR-DeniseNeural",
    "es": "es-ES-ElviraNeural",
    "ru": "ru-RU-SvetlanaNeural",
    "ar": "ar-SA-ZariyahNeural",
    "ja": "ja-JP-NanamiNeural",
}

LANG_NAMES_TR = {
    "tr": "Türkçe",
    "en": "İngilizce",
    "de": "Almanca",
    "fr": "Fransızca",
    "es": "İspanyolca",
    "ru": "Rusça",
    "ar": "Arapça",
    "ja": "Japonca",
}


def get_whisper_model():
    global _whisper_model
    if _whisper_model is not None:
        return _whisper_model
    with _whisper_lock:
        if _whisper_model is None:
            from faster_whisper import WhisperModel

            os.makedirs(WHISPER_CACHE, exist_ok=True)
            _whisper_model = WhisperModel(
                WHISPER_MODEL_NAME,
                device="cpu",
                compute_type="int8",
                cpu_threads=WHISPER_CPU_THREADS,
                download_root=WHISPER_CACHE,
            )
    return _whisper_model


def _record_stt_timing(stt_s: float, text: str) -> None:
    with _stt_timing_lock:
        _last_stt_timing["ts"] = time.time()
        _last_stt_timing["stt_s"] = round(float(stt_s), 2)
        _last_stt_timing["text"] = (text or "").strip().lower()


def _pop_recent_stt_s(messages: List[Dict[str, Any]]) -> float:
    last_user = ""
    for m in reversed(messages or []):
        if isinstance(m, dict) and m.get("role") == "user":
            last_user = str(m.get("content") or "").strip().lower()
            break
    now = time.time()
    with _stt_timing_lock:
        ts = float(_last_stt_timing.get("ts") or 0.0)
        stt_s = float(_last_stt_timing.get("stt_s") or 0.0)
        stt_txt = str(_last_stt_timing.get("text") or "")
        age = now - ts
        if ts > 0 and stt_s > 0 and age <= 30.0:
            if (stt_txt and last_user and (stt_txt in last_user or last_user in stt_txt)) or age <= 15.0:
                _last_stt_timing["ts"] = 0.0
                _last_stt_timing["stt_s"] = 0.0
                _last_stt_timing["text"] = ""
                return stt_s
    return 0.0


def clean_text_for_tts(text: str) -> str:
    """Markdown işaretlerini, linkleri ve kod bloklarını temizleyip doğal okuma metni üretir."""
    t = text or ""
    t = re.sub(r"```[\s\S]*?```", " kod bloğu ", t)
    t = re.sub(r"`([^`]+)`", r"\1", t)
    t = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", t)
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"[#*_~>|]", " ", t)
    # Emojileri ses motoru okumasın diye temizle
    t = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:1800]


def detect_tts_lang(text: str) -> str:
    if re.search(r"[çğıöşüÇĞİÖŞÜ]", text):
        return "tr"
    en_hits = len(re.findall(r"\b(the|is|are|and|of|to|in|that|this|with|for|you|hello|hi)\b", text, re.I))
    tr_hits = len(re.findall(r"\b(ve|bir|bu|için|ile|olan|merhaba|selam|türkiye|evet|hayır|nasıl)\b", text, re.I))
    return "en" if en_hits > tr_hits + 1 else "tr"


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatPayload(BaseModel):
    messages: List[ChatMessage]
    max_new_tokens: Optional[int] = None
    temperature: Optional[float] = None
    use_rag: bool = True
    mode: str = "normal"
    thinking_level: str = "medium"
    doc_text: str = ""
    doc_name: str = ""


class TTSPayload(BaseModel):
    text: str
    voice: str = "auto"
    lang: str = "auto"


class TranslatePayload(BaseModel):
    text: str
    target_lang: str = "auto"


class ChatSyncPayload(BaseModel):
    id: Optional[str] = None
    title: str = "Yeni Sohbet"
    messages: List[Dict[str, Any]] = []
    updated_at: Optional[float] = None


class ChatBulkImportPayload(BaseModel):
    chats: List[ChatSyncPayload] = []


@app.get("/api/chats")
async def api_list_chats():
    chats = await asyncio.to_thread(_db_list_chats, 40)
    return Response(
        content=json.dumps({"chats": chats}, ensure_ascii=False),
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
    )


@app.put("/api/chats/{chat_id}")
async def api_upsert_chat(chat_id: str, payload: ChatSyncPayload):
    try:
        saved = await asyncio.to_thread(
            _db_upsert_chat,
            chat_id,
            payload.title,
            payload.messages,
            payload.updated_at,
        )
        return {"ok": True, "chat": saved}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Sohbet kaydedilemedi: {e}")


@app.post("/api/chats/import")
async def api_import_chats(payload: ChatBulkImportPayload):
    try:
        raw_list = [c.model_dump() for c in payload.chats]
        inserted = await asyncio.to_thread(_db_import_chats, raw_list)
        chats = await asyncio.to_thread(_db_list_chats, 40)
        return {"ok": True, "inserted": inserted, "chats": chats}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Sohbet aktarımı başarısız: {e}")


@app.delete("/api/chats/{chat_id}")
async def api_delete_chat(chat_id: str):
    try:
        deleted = await asyncio.to_thread(_db_delete_chat, chat_id)
        return {"ok": True, "deleted": deleted}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Sohbet silinemedi: {e}")


_STATIC_ASSET_VER_RE = re.compile(r'(/static/([A-Za-z0-9_.\-]+\.(?:css|js)))(?:\?v=[^"\'\s>]+)?')


def _render_index_html() -> str:
    index_path = os.path.join(STATIC_DIR, "index.html")
    with open(index_path, "r", encoding="utf-8") as fh:
        html_src = fh.read()

    def _inject_mtime(m: re.Match) -> str:
        rel_url, fname = m.group(1), m.group(2)
        fpath = os.path.join(STATIC_DIR, fname)
        try:
            ver = str(int(os.path.getmtime(fpath)))
        except OSError:
            ver = str(int(time.time()))
        return f"{rel_url}?v={ver}"

    return _STATIC_ASSET_VER_RE.sub(_inject_mtime, html_src)


@app.get("/")
def serve_index():
    """Otomatik dosya mtime cache-busting + sıfır HTML önbelleği (manuel Ctrl+F5 gerektirmez)."""
    return Response(
        content=_render_index_html(),
        media_type="text/html; charset=utf-8",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


@app.get("/api/health")
async def api_health():
    llm_info: Dict[str, Any] = {"status": "offline", "model": "Bağlantı bekleniyor"}
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            r = await client.get(f"{API_URL}/health")
            if r.status_code == 200:
                llm_info = r.json()
    except Exception as e:
        llm_info["error"] = str(e)
    return {
        "ui": "ok",
        "llm": llm_info,
        "stt": "faster-whisper (tiny int8)",
        "tts": "edge-tts Neural + gTTS fallback",
    }


@app.get("/api/time")
async def api_live_time():
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            r = await client.get(f"{API_URL}/time")
            if r.status_code == 200:
                return r.json()
    except Exception:
        pass
    # LLM API yüklenirken de anında Türkiye saati (TSİ / UTC+3) döndür
    now = datetime.now(timezone(timedelta(hours=3)))
    months = ["", "Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"]
    months_s = ["", "Oca", "Şub", "Mar", "Nis", "May", "Haz", "Tem", "Ağu", "Eyl", "Eki", "Kas", "Ara"]
    days = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"]
    days_s = ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"]
    return {
        "unix_ms": int(now.timestamp() * 1000),
        "iso": now.isoformat(),
        "date_tr": f"{now.day} {months[now.month]} {now.year}",
        "date_short_tr": f"{now.day} {months_s[now.month]} {now.year}",
        "weekday_tr": days[now.weekday()],
        "weekday_short_tr": days_s[now.weekday()],
        "time_tr": now.strftime("%H:%M:%S"),
        "time_hm": now.strftime("%H:%M"),
        "tz": "TSİ (UTC+3)",
        "synced": False,
        "source": "Sunucu Saati (TSİ)",
    }


@app.post("/api/extract-doc")
async def proxy_extract_doc(file: UploadFile = File(...)):
    data = await file.read()
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            files = {"file": (file.filename or "belge.txt", data, file.content_type or "application/octet-stream")}
            r = await client.post(f"{API_URL}/extract-doc", files=files)
            if r.status_code != 200:
                detail = r.json().get("detail", r.text) if "application/json" in r.headers.get("content-type", "") else r.text
                raise HTTPException(status_code=r.status_code, detail=detail)
            return r.json()
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Belge işlenirken LLM API'ye ulaşılamadı: {e}")


@app.post("/api/chat")
async def proxy_chat(payload: ChatPayload):
    body = payload.model_dump()
    stt_s = _pop_recent_stt_s(body.get("messages") or [])
    try:
        async with httpx.AsyncClient(timeout=240.0) as client:
            r = await client.post(f"{API_URL}/chat", json=body)
            r.raise_for_status()
            data = r.json()
            meta = data.get("meta") if isinstance(data, dict) else {}
            rag_s = float((meta or {}).get("rag_s", (meta or {}).get("elapsed_s", 0.0)) or 0.0)
            llm_s = float((meta or {}).get("llm_s", 0.0) or 0.0)
            print(f"[SÜRE] STT: {stt_s:.2f}s | RAG: {rag_s:.2f}s | LLM: {llm_s:.2f}s", flush=True)
            return data
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Model API hatası: {e}")


@app.post("/api/chat/stream")
async def proxy_chat_stream(payload: ChatPayload, request: Request):
    """LLM API'nin SSE akışını kesintisiz aktarır; 5 sn keep-alive heartbeat ile proxy/tarayıcı kopmalarını önler."""
    body = payload.model_dump()
    stt_s = _pop_recent_stt_s(body.get("messages") or [])

    async def stream_gen():
        cur_event = ""
        # Akışı 0. saniyede açarak tarayıcı/Apache/proxy idle kopmalarını engelle
        yield b": keep-alive\n\n"
        line_queue: asyncio.Queue = asyncio.Queue()
        _END = object()

        async def _pump_upstream():
            try:
                async with httpx.AsyncClient(timeout=httpx.Timeout(240.0, connect=12.0)) as client:
                    async with client.stream("POST", f"{API_URL}/chat/stream", json=body) as resp:
                        if resp.status_code != 200:
                            err = await resp.aread()
                            await line_queue.put(("error", f"API HTTP {resp.status_code}: {err.decode('utf-8', 'ignore')[:200]}"))
                            return
                        async for ln in resp.aiter_lines():
                            await line_queue.put(("line", ln))
            except asyncio.CancelledError:
                raise
            except httpx.ConnectError:
                await line_queue.put(("error", "Model sunucusu henüz hazır değil veya yeniden başlatılıyor. Birkaç saniye sonra tekrar deneyin."))
            except Exception as exc:
                await line_queue.put(("error", f"Model API bağlantı hatası: {str(exc)[:200]}"))
            finally:
                await line_queue.put((_END, None))

        pump_task = asyncio.create_task(_pump_upstream())
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    kind, val = await asyncio.wait_for(line_queue.get(), timeout=5.0)
                except asyncio.TimeoutError:
                    yield b": keep-alive\n\n"
                    continue
                if kind is _END:
                    break
                if kind == "error":
                    yield f"event: error\ndata: {json.dumps({'detail': str(val)}, ensure_ascii=False)}\n\n".encode("utf-8")
                    return
                line = str(val or "")
                if line.startswith("event:"):
                    cur_event = line[6:].strip()
                elif cur_event == "done" and line.startswith("data:"):
                    try:
                        done_obj = json.loads(line[5:].strip())
                        rag_s = float(done_obj.get("rag_s", 0.0) or 0.0)
                        llm_s = float(done_obj.get("llm_s", 0.0) or 0.0)
                        print(
                            f"[SÜRE] STT: {stt_s:.2f}s | RAG: {rag_s:.2f}s | LLM: {llm_s:.2f}s",
                            flush=True,
                        )
                    except Exception:
                        pass
                    cur_event = ""
                elif not line:
                    cur_event = ""
                yield (line + "\n").encode("utf-8")
        except asyncio.CancelledError:
            return
        except Exception as e:
            yield f"event: error\ndata: {json.dumps({'detail': f'Akış hatası: {str(e)[:200]}'}, ensure_ascii=False)}\n\n".encode("utf-8")
        finally:
            if not pump_task.done():
                pump_task.cancel()
                try:
                    await pump_task
                except BaseException:
                    pass

    return StreamingResponse(
        stream_gen(),
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/translate")
async def translate_text(payload: TranslatePayload):
    """Mesajları anında (~0.3 sn) seçilen dile çevirir (Google GTX + MyMemory + Yerel LLM yedekli)."""
    raw = (payload.text or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="Çevrilecek metin boş.")

    src_guess = detect_tts_lang(raw)
    target = (payload.target_lang or "auto").lower().strip()
    if target == "auto" or target not in LANG_NAMES_TR:
        target = "en" if src_guess == "tr" else "tr"

    # Uzun metinleri paragraf sınırlarından ~1400 karakterlik parçalara böl
    chunks: List[str] = []
    cur = ""
    for para in raw.split("\n"):
        if len(cur) + len(para) + 1 > 1400 and cur:
            chunks.append(cur)
            cur = para
        else:
            cur = (cur + "\n" + para) if cur else para
    if cur:
        chunks.append(cur)

    # 1) Birincil: Hızlı ücretsiz Google Translate GTX
    try:
        translated_parts: List[str] = []
        detected_src = src_guess
        async with httpx.AsyncClient(timeout=10.0) as client:
            for ch in chunks:
                r = await client.get(
                    "https://translate.googleapis.com/translate_a/single",
                    params={"client": "gtx", "sl": "auto", "tl": target, "dt": "t", "q": ch},
                )
                r.raise_for_status()
                data = r.json()
                part = "".join(seg[0] for seg in (data[0] or []) if seg and seg[0])
                translated_parts.append(part)
                if len(data) > 2 and isinstance(data[2], str):
                    detected_src = data[2]
        result = "\n".join(translated_parts).strip()
        if result:
            return {
                "translated": result,
                "source_lang": detected_src,
                "target_lang": target,
                "engine": "fast-translate",
            }
    except Exception:
        pass

    # 2) Yedek: MyMemory API
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.get(
                "https://api.mymemory.translated.net/get",
                params={"q": raw[:480], "langpair": f"{src_guess}|{target}"},
            )
            r.raise_for_status()
            txt = (r.json().get("responseData", {}).get("translatedText") or "").strip()
            if txt:
                return {
                    "translated": txt,
                    "source_lang": src_guess,
                    "target_lang": target,
                    "engine": "mymemory",
                }
    except Exception:
        pass

    # 3) Yerel LLM yedeği (internet kısıtlıysa bile çalışır)
    try:
        lang_label = LANG_NAMES_TR.get(target, target)
        async with httpx.AsyncClient(timeout=90.0) as client:
            r = await client.post(
                f"{API_URL}/chat",
                json={
                    "messages": [
                        {
                            "role": "user",
                            "content": f"Aşağıdaki metni anlamını koruyarak doğal {lang_label} diline çevir. Yalnızca çeviriyi yaz:\n\n{raw[:1800]}",
                        }
                    ],
                    "use_rag": False,
                    "mode": "concise",
                    "temperature": 0.2,
                },
            )
            r.raise_for_status()
            txt = (r.json().get("reply") or "").strip()
            if txt:
                return {
                    "translated": txt,
                    "source_lang": src_guess,
                    "target_lang": target,
                    "engine": "local-llm",
                }
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Çeviri yapılamadı: {e}")

    raise HTTPException(status_code=502, detail="Çeviri sonucu boş döndü.")


@app.post("/api/tts")
async def text_to_speech(payload: TTSPayload):
    """Bonus +10: Cevabı doğal Microsoft Neural sesiyle MP3 olarak üretir; gTTS yedekli."""
    clean = clean_text_for_tts(payload.text)
    if not clean:
        raise HTTPException(status_code=400, detail="Okunacak metin bulunamadı.")

    explicit_lang = (payload.lang or "auto").lower().strip()
    lang = explicit_lang if explicit_lang in LANG_VOICES else detect_tts_lang(clean)

    if explicit_lang in LANG_VOICES and explicit_lang not in ("tr", "en"):
        voice_name = LANG_VOICES[explicit_lang]
    elif payload.voice in VOICES:
        voice_name = VOICES[payload.voice]
        if lang == "en" and voice_name.startswith("tr-TR"):
            voice_name = VOICES["en_male"]
        elif lang == "tr" and voice_name.startswith("en-US"):
            voice_name = VOICES["tr_female"]
    else:
        voice_name = LANG_VOICES.get(lang, VOICES["tr_female"])

    # 1) Öncelik: Microsoft Neural Edge-TTS (çok doğal insan sesi, 0 MB RAM!)
    try:
        comm = edge_tts.Communicate(clean, voice_name)
        buf = io.BytesIO()
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                buf.write(chunk["data"])
        audio_bytes = buf.getvalue()
        if len(audio_bytes) > 256:
            return Response(content=audio_bytes, media_type="audio/mpeg")
    except Exception:
        pass

    # 2) Yedek: Google TTS (gTTS) — demo günü asla yarı yolda bırakmaz!
    try:
        buf = io.BytesIO()
        gTTS(text=clean, lang=lang).write_to_fp(buf)
        return Response(content=buf.getvalue(), media_type="audio/mpeg")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Ses üretilemedi: {e}")


_WHISPER_HALLUCINATION_RE = re.compile(
    r"^(?:altyazı\s*m\.?\s*k\.?|abone\s+olmayı\s+unutmayın\.?|izlediğiniz\s+için\s+teşekkür(?:ler| ederim)\.?|"
    r"beğenmeyi\s+ve\s+abone\s+olmayı\s+unutmayın\.?|thank\s+you\s+for\s+watching\.?|thanks\s+for\s+watching\.?|"
    r"please\s+subscribe\.?|subtitles\s+by\b.*)$",
    re.IGNORECASE,
)


def _convert_audio_to_wav16k(src_path: str) -> str:
    """Tarayıcı WebM/Opus/M4A/OGG/MP3 kaydını ffmpeg ile kesin 16kHz, mono (1 kanal), 16-bit PCM WAV formatına çevirir."""
    wav_path = src_path + ".16k.wav"
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel", "error",
        "-i", src_path,
        "-ac", "1",
        "-ar", "16000",
        "-af", "highpass=f=80",
        "-c:a", "pcm_s16le",
        wav_path,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    if res.returncode == 0 and os.path.exists(wav_path) and os.path.getsize(wav_path) > 400:
        return wav_path
    cmd_plain = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", src_path, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", wav_path,
    ]
    res2 = subprocess.run(cmd_plain, capture_output=True, text=True, timeout=15)
    if res2.returncode == 0 and os.path.exists(wav_path) and os.path.getsize(wav_path) > 400:
        return wav_path
    return src_path


@app.post("/api/stt")
async def speech_to_text(
    audio: UploadFile = File(...),
    language: str = Form("tr"),
):
    """Bonus +10: Mikrofon kaydı veya yüklenen ses dosyasını (WebM/WAV/MP3/OGG/M4A) 16kHz mono WAV'a çevirip yazıya döker."""
    t_stt0 = time.time()
    raw = await audio.read()
    if len(raw) < 400:
        raise HTTPException(status_code=400, detail="Ses kaydı çok kısa veya boş.")
    if len(raw) > 20 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Ses dosyası 20 MB sınırını aşıyor.")

    ext = os.path.splitext(audio.filename or "rec.webm")[1] or ".webm"
    tmp_path = None
    wav_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as tmp:
            tmp.write(raw)
            tmp_path = tmp.name

        wav_path = await asyncio.to_thread(_convert_audio_to_wav16k, tmp_path)
        decode_target = wav_path if (wav_path and os.path.exists(wav_path)) else tmp_path

        # 0.5 saniyeden kısa (16kHz * 2 byte * 0.5s = 16000 byte) boş WAV kayıtlarını hemen ele
        wav_sz = os.path.getsize(decode_target) if os.path.exists(decode_target) else 0
        if decode_target.endswith(".wav") and wav_sz < 12000:
            return {"text": "", "language": "tr", "probability": 0.0}

        # Kısa Türkçe kayıtlarda yanlış dil sapmasını önlemek için varsayılan dili "tr" sabitle
        req_lang = (language or "tr").lower().strip()
        lang_arg = "en" if req_lang.startswith("en") else "tr"

        def _run_whisper(target_file: str, lang_code: str):
            model = get_whisper_model()
            segs, inf = model.transcribe(
                target_file,
                language=lang_code,
                task="transcribe",
                beam_size=1,
                best_of=1,
                temperature=0.0,
                vad_filter=True,
                condition_on_previous_text=False,
            )
            txt = " ".join(seg.text.strip() for seg in segs if seg.text).strip()
            if _WHISPER_HALLUCINATION_RE.match(txt):
                txt = ""
            return txt, inf

        transcript, info = await asyncio.to_thread(_run_whisper, decode_target, lang_arg)
        stt_s = round(time.time() - t_stt0, 2)
        _record_stt_timing(stt_s, transcript)
        print(
            f"[SÜRE] STT: {stt_s:.2f}s | file={audio.filename} raw={len(raw)}B wav={wav_sz}B lang={lang_arg} text={transcript[:80]!r}",
            flush=True,
        )
        return {
            "text": transcript,
            "language": lang_arg,
            "probability": round(float(info.language_probability or 0.0), 2),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Ses yazıya çevrilemedi: {e}")
    finally:
        for p in (wav_path, tmp_path):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
