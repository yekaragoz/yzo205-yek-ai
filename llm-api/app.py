import asyncio
import io
import json
import os
import re
import shutil
import subprocess
import time
from contextlib import asynccontextmanager
from typing import List, Optional

import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from pypdf import PdfReader

from rag_engine import (
    CITATION_PAREN_RE,
    CLOSING_STOP_PHRASES,
    FOLLOWUP_HINTS,
    INLINE_CITATION_BRACKET_RE,
    SELF_OR_META_CHAT_RE,
    STOP_STRINGS,
    TURN_STOP_MARKERS,
    build_gemma2_prompt,
    build_system_prompt,
    capitalize_leading_char,
    clean_model_reply,
    detect_language,
    get_live_time_payload,
    get_rag_init_banner,
    get_today_str,
    has_emoji_spam,
    is_fast_greeting,
    is_runaway_allcaps,
    retrieve_context,
    sanitize_chat_messages,
)

MODEL_FILE = os.getenv("MODEL_FILE", "turkish-gemma-9b-yzo205-Q4_K_M.gguf")
MODEL_DIR = os.getenv("MODEL_DIR", "/srv/api/models")
MODEL_PATH = os.path.join(MODEL_DIR, MODEL_FILE)
MODEL_DISPLAY = os.getenv("MODEL_DISPLAY", "yekaragoz/turkish-gemma-9b-yzo205-gguf (Q4_K_M)")
N_CTX = int(os.getenv("N_CTX", "2560"))
_logical_cpus = os.cpu_count() or 2
# Token üretiminde fiziksel çekirdek dengesi (-t), prompt ön-işlemede yüksek paralel batch (-tb)
_default_threads = _logical_cpus if _logical_cpus <= 4 else min(max(4, _logical_cpus // 2), 6)
_default_batch_threads = min(_logical_cpus, 8)
N_THREADS = int(os.getenv("N_THREADS", str(_default_threads)))
N_THREADS_BATCH = int(os.getenv("N_THREADS_BATCH", str(_default_batch_threads)))
MAX_AWS_RESPONSE_S = float(os.getenv("MAX_AWS_RESPONSE_S", "115.0"))
LLAMA_URL = "http://127.0.0.1:8081"

GEN_STOPS = list(TURN_STOP_MARKERS) + STOP_STRINGS
CASUAL_EXTRA_STOPS = [
    "\n\n",
    "\nÖrneğin:",
    "\n**Örneğin",
    "\nMesela:",
    "\n**Mesela",
    "\nİşte birkaç",
    "\nFor example:",
    "\nHere are some",
    "\nI am YEK AI",
    "\nI'm YEK AI",
    "\nBy the way",
]
_CHECK_STOP_PREFIXES = tuple(GEN_STOPS)
_CLOSING_PHRASES_LOW = tuple(p.lower() for p in CLOSING_STOP_PHRASES)
_CLOSING_FIRST_CHARS = frozenset(p[0] for p in _CLOSING_PHRASES_LOW if p)
CLOSE_THINK_TAGS = ("</think>", "</dusunce>", "</düşünce>")
_llama_proc: Optional[subprocess.Popen] = None
_http_client: Optional[httpx.AsyncClient] = None

_LONG_REPLY_RE = re.compile(
    r"\b(detay\w*|uzun\w*|kapsamlı|kapsamli|kod\w*|fonksiyon|script|program|örnek\w*|ornek\w*|"
    r"madde\w*|liste\w*|karşılaştır|karsilastir|analiz|açıkla\w*|acikla\w*|"
    r"şiir|siir|hikaye|hikâye|makale|rapor|dilekçe|e-?posta|mail|tablo|adım\s+adım|adim\s+adim|"
    r"detail\w*|code|function|example|list|compare|analy[sz]e|essay|story|poem|step\s+by\s+step)\b",
    re.IGNORECASE,
)
_SHORT_REPLY_RE = re.compile(
    r"\b(kısaca|kisaca|kısa\s+cevap|özetle|ozetle|tek\s+cümle|briefly|short|in\s+short|concisely|one\s+sentence)\b",
    re.IGNORECASE,
)
_BACKREF_RE = re.compile(
    r"\b(önceki|onceki|yukarıda|yukarida|az\s+önce|az\s+once|bunu|şunu|sunu|onu|orası|orasi|orada|oranın|oranin|"
    r"o\s+yer|bu\s+yer|aynı|ayni|previous|above|that|it)\b",
    re.IGNORECASE,
)


def _get_http_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(240.0, connect=10.0),
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
        )
    return _http_client


def _find_close_think(text: str):
    low = text.lower()
    best_i = -1
    best_len = 0
    for tag in CLOSE_THINK_TAGS:
        i = low.find(tag)
        if i >= 0 and (best_i == -1 or i < best_i):
            best_i = i
            best_len = len(tag)
    return best_i, best_len


def _find_closing_cut_index(text: str, sent_len: int) -> int:
    """Akış içinde yasaklı kapanış kalıplarından biri tam olarak oluştuysa başlangıç indeksini döndürür (sıfır flicker kesimi)."""
    if sent_len < 12 and len(text.strip()) < 16:
        return -1
    scan_from = max(0, sent_len - 2)
    tail = text[scan_from:]
    tail_low = tail.lower()
    for cp in _CLOSING_PHRASES_LOW:
        idx = tail_low.find(cp)
        if idx < 0:
            continue
        abs_i = scan_from + idx
        # Yalnızca öncesinde yeterli gerçek cevap varsa ve kelime sınırından (boşluk/yeni satır/noktalama) başlıyorsa kes
        if abs_i >= 12 and (abs_i == 0 or text[abs_i - 1] in " \t\n.!?:;,—–-"):
            # Öncesindeki fazla boşluk/yeni satırları da temiz kes
            cut = abs_i
            while cut > sent_len and text[cut - 1] in " \t\n":
                cut -= 1
            return cut
    return -1


def _safe_flush_index(text: str, sent_len: int, holdback: int = 24, stop_prefixes: tuple = _CHECK_STOP_PREFIXES) -> int:
    """Normal kelimeleri 0 gecikmeyle anında akıtır; yalnızca stop/kapanış-sorusu/parantez-notu/emoji olasılığında kısa tampon tutar."""
    tail = text[sent_len:]
    if not tail:
        return sent_len

    has_enough_prior = len(text[:sent_len].strip()) >= 12
    tail_low = tail.lower()
    for i, ch in enumerate(tail):
        if ch in ("<", "\n"):
            sub = tail[i:]
            should_hold = (
                (ch == "\n" and not sub.lstrip(" \t\n"))
                or any(sub.startswith(p) or p.startswith(sub) for p in stop_prefixes)
                or (sub.startswith("\n(") and ")" not in sub and len(sub) < 160)
            )
            if should_hold:
                hold = sent_len + i
                while hold > sent_len and text[hold - 1] in " \t\n":
                    hold -= 1
                return hold
        elif ch == "[" and "```" not in text:
            sub = tail[i:]
            if "]" not in sub and len(sub) < 42:
                hold = sent_len + i
                while hold > sent_len and text[hold - 1] in " \t":
                    hold -= 1
                return hold
        elif (has_enough_prior or i >= 12) and ch.lower() in _CLOSING_FIRST_CHARS:
            prev_ch = text[sent_len + i - 1] if (sent_len + i) > 0 else " "
            if prev_ch in " \t\n.!?:;,—–-":
                sub_low = tail_low[i:]
                if any(sub_low.startswith(cp) or cp.startswith(sub_low) for cp in _CLOSING_PHRASES_LOW):
                    # Öncesindeki boşluğu/yeni satırı da tamponda tut ki kesilirse sonda boşluk kalmasın
                    hold = sent_len + i
                    while hold > sent_len and text[hold - 1] in " \t\n":
                        hold -= 1
                    return hold
        elif ord(ch) > 0x2500:
            emoji_run = sum(1 for c in tail[i:] if ord(c) > 0x2500)
            if emoji_run >= 3 and len(tail) - i <= holdback:
                return sent_len + i
    return len(text)


def _find_llama_server() -> str:
    for cand in ("/app/llama-server", "/usr/local/bin/llama-server", shutil.which("llama-server") or ""):
        if cand and os.path.isfile(cand):
            return cand
    raise FileNotFoundError("llama-server ikili dosyası bulunamadı!")


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _llama_proc
    bin_path = _find_llama_server()
    cmd = [
        bin_path,
        "-m", MODEL_PATH,
        "--host", "127.0.0.1",
        "--port", "8081",
        "-c", str(N_CTX),
        "-np", "1",
        "-t", str(N_THREADS),
        "-tb", str(N_THREADS_BATCH),
        "-b", "512",
        "--cache-prompt",
        "--cache-reuse", "64",
        "--cache-ram", "512",
        "--no-warmup",
    ]
    if N_CTX <= 2150:
        # 8 GB RAM'li AWS EC2'de ağırlık repack ekstra RAM ayırıp disk swap'a (5 tok/s) düşürür; --no-repack ile mmap sıfır swap + 17+ tok/s!
        cmd.append("--no-repack")
    print(f"Resmi llama-server başlatılıyor: {' '.join(cmd)}")
    _llama_proc = subprocess.Popen(cmd)

    # Model RAM'e yüklenene kadar bekle (AWS EC2 soğuk disk için maks 300 sn)
    startup_timeout = int(os.getenv("STARTUP_TIMEOUT", "300"))
    ready = False
    for _ in range(startup_timeout):
        if _llama_proc.poll() is not None:
            raise RuntimeError(f"llama-server erken kapandı (exit={_llama_proc.returncode})")
        try:
            r = httpx.get(f"{LLAMA_URL}/health", timeout=2.0)
            if r.status_code == 200:
                ready = True
                break
        except Exception:
            pass
        time.sleep(1.0)

    if not ready:
        if _llama_proc and _llama_proc.poll() is None:
            _llama_proc.terminate()
        raise RuntimeError("llama-server zaman aşımına uğradı!")
    print("Model hazır! FastAPI + Deep Research RAG v5.1 yayında.", flush=True)
    print(get_rag_init_banner(), flush=True)

    try:
        _get_http_client()
        yield
    finally:
        if _http_client is not None and not _http_client.is_closed:
            await _http_client.aclose()
        if _llama_proc and _llama_proc.poll() is None:
            _llama_proc.terminate()
            try:
                _llama_proc.wait(timeout=5)
            except Exception:
                _llama_proc.kill()


app = FastAPI(title="YZO 205 AI Engine v2 (Turkish-Gemma-9B + Deep RAG v5)", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class Message(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    messages: List[Message]
    max_new_tokens: Optional[int] = None
    temperature: Optional[float] = None
    use_rag: bool = True
    mode: str = "normal"
    thinking_level: str = "medium"
    doc_text: str = ""
    doc_name: str = ""


def _prepare_generation(req: ChatRequest):
    history = [{"role": m.role, "content": m.content} for m in req.messages]
    user_messages = [m["content"] for m in history if m["role"] == "user"]
    if not user_messages:
        raise HTTPException(status_code=400, detail="En az bir kullanıcı mesajı gerekli.")

    last_user_msg = user_messages[-1]
    prior_history = history[:-1]
    lang = detect_language(last_user_msg)
    level = (req.thinking_level or "medium").lower().strip()
    if level not in ("low", "medium", "high"):
        level = "medium"

    wants_long = (
        bool(_LONG_REPLY_RE.search(last_user_msg)) or req.mode in ("coder", "academic")
    ) and not bool(_SHORT_REPLY_RE.search(last_user_msg))
    is_aws_compact = N_CTX <= 2150

    # AWS m7i-flex.large (2 vCPU) ultra-hızlı prefill bütçesi:
    # Normal bilgi sorularında en iyi 2 kaynak toplam maks 620 karakter (~155 token), detaylı/high modda 950 karakter!
    rag_char_cap = (950 if (wants_long or level == "high") else 620) if is_aws_compact else 950
    context, sources, meta = retrieve_context(
        last_user_msg,
        history=prior_history,
        use_rag=req.use_rag,
        doc_text=req.doc_text,
        doc_name=req.doc_name,
        max_chars=rag_char_cap,
        thinking_level=level,
    )
    meta["thinking_level"] = level
    meta["_wants_long"] = wants_long
    meta["_allow_paren_stop"] = (req.mode != "coder") and not bool(
        re.search(r"\b(kod|python|javascript|html|css|c\+\+|java|sql|fonksiyon|code|script|function)\b", last_user_msg, re.I)
    )

    is_fast_greet = bool(meta.get("fast_greeting")) or (not context and is_fast_greeting(last_user_msg))
    is_short_casual = is_fast_greet or (
        not context
        and len(last_user_msg.split()) <= 10
        and not wants_long
        and not SELF_OR_META_CHAT_RE.search(last_user_msg)
    )
    meta["_short_casual"] = is_short_casual
    use_concise_prompt = (not wants_long) and (level != "high") and (bool(context) or is_short_casual)

    if req.max_new_tokens is not None:
        max_tokens = req.max_new_tokens
    elif is_fast_greet:
        # Kısa selamlaşma ve günlük ifadeler için düşük max_tokens hızlı yolu
        max_tokens = 64
    elif is_aws_compact:
        if level == "low":
            max_tokens = (180 if wants_long else 80) if context else (75 if is_short_casual else (180 if wants_long else 110))
        elif level == "high":
            max_tokens = (340 if wants_long else 220) if context else (160 if is_short_casual else 220)
        else:
            max_tokens = (220 if wants_long else 85) if context else (85 if is_short_casual else (220 if wants_long else 140))
    elif level == "low":
        max_tokens = 320 if context else (140 if is_short_casual else 200)
    elif level == "high":
        max_tokens = 560 if context else (260 if is_short_casual else 380)
    else:
        max_tokens = min(680, max(280, N_CTX // 3)) if context else (200 if is_short_casual else 320)

    # 1) Dil değişiminde alakasız eski-dil turlarını ayıkla (İngilizce soruda eski Türkçe geçmişin dili bozmasını önler)
    effective_history = history
    if lang == "en" and len(prior_history) >= 1 and not re.search(r"\b(that|this|it|above|previous|translate|in\s+english)\b", last_user_msg, re.I):
        if any(detect_language(m["content"]) == "tr" for m in prior_history[-2:]):
            effective_history = [history[-1]]

    # 2) Bağımsız yeni bilgi sorularında (devam/zamir yoksa) alakasız önceki turları gönderme -> system prompt %100 KV cache isabeti + 2x hızlı prefill!
    is_standalone_fact_rag = (
        bool(context)
        and not req.doc_text
        and len(prior_history) >= 2
        and not _BACKREF_RE.search(last_user_msg)
        and (not FOLLOWUP_HINTS.match(last_user_msg) or bool(re.match(r"^\s*o\s+zaman\b", last_user_msg, re.I)))
        and str(meta.get("search_query") or "").strip().lower() == last_user_msg.strip().lower()
    )
    if is_standalone_fact_rag:
        effective_history = [history[-1]]

    # Kayan pencere: son 4 geçmiş mesaj (2 soru-cevap turu, her biri maks 260 kar) + aktif kullanıcı mesajı -> 350-450 token bandı!
    max_hist = 5
    reserve_out = min(max_tokens, max(220, N_CTX // 5))
    max_prompt_chars = max(900, int((N_CTX - reserve_out - 64) * 2.1))

    cur_ctx = context
    cur_hist_n = max_hist
    today_label = get_today_str(lang) if cur_ctx else ""
    while True:
        system_prompt = build_system_prompt(
            lang,
            context="",
            mode=req.mode,
            thinking_level=level,
            concise=use_concise_prompt,
            has_context=bool(cur_ctx),
        )
        sanitized = sanitize_chat_messages(
            system_prompt,
            effective_history,
            max_messages=cur_hist_n,
            max_prev_assistant_chars=250,
            max_prev_msg_chars=250,
        )
        # KV Cache bozulmasın diye tarih, [KAYNAKLAR] ve İngilizce dil kilidi YALNIZCA son user mesajına eklenir (system prompt %100 sabit kalır!)
        if sanitized and sanitized[-1]["role"] == "user":
            orig_q = sanitized[-1]["content"]
            if cur_ctx:
                if lang == "tr":
                    sanitized[-1]["content"] = f"[KAYNAKLAR | {today_label}]:\n{cur_ctx}\n\nSoru: {orig_q}"
                else:
                    sanitized[-1]["content"] = (
                        f"[SOURCES | {today_label}]:\n{cur_ctx}\n\n"
                        f"Reply strictly in natural English only (never Turkish).\nQuestion: {orig_q}"
                    )
            elif lang == "en":
                sanitized[-1]["content"] = f"Reply strictly in natural English only (never Turkish).\n{orig_q}"
        prompt = build_gemma2_prompt(sanitized, lang=lang)
        if len(prompt) <= max_prompt_chars:
            break
        if cur_hist_n > 1:
            cur_hist_n = max(1, cur_hist_n - 2)
        elif cur_ctx and len(cur_ctx) > 450:
            new_len = max(400, len(cur_ctx) - max(250, len(prompt) - max_prompt_chars))
            cur_ctx = cur_ctx[:new_len].rsplit(" ", 1)[0].rstrip()
        else:
            break

    use_cot = (level == "high") and not bool(meta.get("direct_reply"))
    if use_cot:
        prompt += "<think>\n"

    # Doğrulama teşhis verisi ([LLM PAYLOAD] logu için)
    meta["_payload_stats"] = {
        "sys_chars": len(system_prompt),
        "hist_chars": sum(len(m["content"]) for m in sanitized[1:-1]),
        "rag_chars": len(cur_ctx),
        "est_tokens": max(1, round(len(prompt) / 3.8)),
    }

    # Dinamik temperature: RAG aktifken 0.25, normal günlük sohbette 0.55 (doğal + sıfır büyük-harf sapması)
    if req.temperature is not None:
        temp = req.temperature
    elif context:
        temp = 0.25
    else:
        temp = 0.55

    return prompt, max_tokens, temp, sources, meta, lang, level, use_cot, bool(context)


@app.get("/health")
async def health():
    llama_ok = False
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            r = await client.get(f"{LLAMA_URL}/health")
            llama_ok = r.status_code == 200
    except Exception:
        pass
    return {
        "status": "ok" if llama_ok else "loading",
        "model": MODEL_DISPLAY,
        "engine": "llama.cpp server + Deep Research RAG v5.1 + Live Tools",
        "n_ctx": N_CTX,
        "n_threads": N_THREADS,
    }


@app.get("/time")
async def live_time():
    return await asyncio.to_thread(get_live_time_payload)


@app.post("/extract-doc")
async def extract_doc(file: UploadFile = File(...)):
    filename = file.filename or "belge"
    data = await file.read()
    if len(data) > 15 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Dosya boyutu 15 MB sınırını aşıyor.")

    text = ""
    pages = 1
    if filename.lower().endswith(".pdf"):
        try:
            reader = PdfReader(io.BytesIO(data))
            pages = len(reader.pages)
            parts = []
            for p in reader.pages[:40]:
                t = (p.extract_text() or "").strip()
                if t:
                    parts.append(t)
            text = "\n\n".join(parts)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"PDF okunamadı: {e}")
    else:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = data.decode("cp1254", errors="ignore")

    text = text.strip()[:45000]
    if not text:
        raise HTTPException(status_code=400, detail="Belgeden okunabilir metin çıkarılamadı.")

    return {"filename": filename, "pages": pages, "chars": len(text), "text": text}


@app.post("/chat")
async def chat(req: ChatRequest):
    t0 = time.time()
    prompt, max_tokens, temp, sources, meta, lang, level, use_cot, has_ctx = await asyncio.to_thread(_prepare_generation, req)

    direct_reply = meta.pop("direct_reply", "")
    exact_prefix = meta.pop("exact_prefix", "")
    is_short_casual = bool(meta.pop("_short_casual", False))
    meta.pop("_wants_long", None)
    allow_paren_stop = bool(meta.pop("_allow_paren_stop", True))
    p_stats = meta.pop("_payload_stats", {}) or {}
    active_stops = (
        GEN_STOPS
        + (["\n("] if allow_paren_stop else [])
        + (CASUAL_EXTRA_STOPS if is_short_casual else [])
    )
    rag_s = round(float(meta.get("elapsed_s") or 0.0), 2)
    if direct_reply:
        meta["rag_s"] = rag_s
        meta["llm_s"] = 0.0
        meta["total_s"] = round(time.time() - t0, 2)
        meta["lang"] = lang
        print(f"[SÜRE] STT: 0.00s | RAG: {rag_s:.2f}s | LLM: 0.00s", flush=True)
        return {
            "reply": direct_reply,
            "thought": "",
            "sources": sources[:5],
            "tools_used": meta.get("tools_used", []),
            "meta": meta,
        }

    print(
        f"[LLM PAYLOAD] sys_chars={p_stats.get('sys_chars', 0)} | hist_chars={p_stats.get('hist_chars', 0)} | "
        f"rag_chars={p_stats.get('rag_chars', 0)} | est_tokens~={p_stats.get('est_tokens', 0)} | cache_prompt=True",
        flush=True,
    )
    payload = {
        "prompt": prompt,
        "n_predict": max_tokens,
        "temperature": temp,
        "top_k": 20 if has_ctx else 36,
        "top_p": 0.80 if has_ctx else 0.90,
        "min_p": 0.05 if has_ctx else 0.06,
        "repeat_penalty": 1.12,
        "stop": active_stops,
        "special": True,
        "id_slot": 0,
        "cache_prompt": True,
        "stream": False,
    }
    t_llm0 = time.time()
    client = _get_http_client()
    r = await client.post(f"{LLAMA_URL}/completion", json=payload)
    r.raise_for_status()
    llm_s = round(time.time() - t_llm0, 2)
    raw_reply = r.json().get("content", "")

    thought_text = ""
    if use_cot:
        ci, clen = _find_close_think(raw_reply)
        if ci >= 0:
            thought_text = clean_model_reply(raw_reply[:ci])
            raw_reply = raw_reply[ci + clen :].lstrip("\n")

    reply = clean_model_reply(raw_reply, lang=lang)
    if exact_prefix:
        reply = f"{exact_prefix}\n\n{reply}".strip()
    meta["rag_s"] = rag_s
    meta["llm_s"] = llm_s
    meta["total_s"] = round(time.time() - t0, 2)
    meta["lang"] = lang
    print(f"[SÜRE] STT: 0.00s | RAG: {rag_s:.2f}s | LLM: {llm_s:.2f}s", flush=True)
    return {
        "reply": reply,
        "thought": thought_text,
        "sources": sources[:5],
        "tools_used": meta.get("tools_used", []),
        "meta": meta,
    }


@app.post("/chat/stream")
async def chat_stream(req: ChatRequest, request: Request):
    t0 = time.time()

    async def event_generator():
        try:
            if await request.is_disconnected():
                return

            # SSE bağlantısını anında aç ve keep-alive sinyali gönder (proxy/tarayıcı kopmasını önle)
            yield ": keep-alive\n\n"
            last_u = next((m.content for m in reversed(req.messages) if m.role == "user"), "")
            init_stage = "searching" if ((req.use_rag and not is_fast_greeting(last_u)) or bool(req.doc_text)) else "generating"
            yield f"event: meta\ndata: {json.dumps({'stage': init_stage, 'sources': [], 'tools_used': [], 'meta': {'thinking_level': req.thinking_level}}, ensure_ascii=False)}\n\n"

            prep_task = asyncio.create_task(asyncio.to_thread(_prepare_generation, req))
            while not prep_task.done():
                done_set, _ = await asyncio.wait({prep_task}, timeout=5.0)
                if not done_set:
                    if await request.is_disconnected():
                        return
                    yield ": keep-alive\n\n"
            prompt, max_tokens, temp, sources, meta, lang, level, use_cot, has_ctx = prep_task.result()

            if await request.is_disconnected():
                return

            # Araştırma tamamlandı -> "Cevap hazırlanıyor..." aşamasına geç (kaynak linkleri kullanıcıya gizli kalır!)
            yield f"event: meta\ndata: {json.dumps({'stage': 'generating', 'sources': [], 'tools_used': [], 'meta': {'thinking_level': level}}, ensure_ascii=False)}\n\n"

            direct_reply = meta.pop("direct_reply", "")
            exact_prefix = meta.pop("exact_prefix", "")
            is_short_casual = bool(meta.pop("_short_casual", False))
            wants_long_req = bool(meta.pop("_wants_long", False))
            allow_paren_stop = bool(meta.pop("_allow_paren_stop", True))
            p_stats = meta.pop("_payload_stats", {}) or {}
            active_stops = (
                GEN_STOPS
                + (["\n("] if allow_paren_stop else [])
                + (CASUAL_EXTRA_STOPS if is_short_casual else [])
            )
            active_stop_prefixes = tuple(active_stops)

            payload = {
                "prompt": prompt,
                "n_predict": max_tokens,
                "temperature": temp,
                "top_k": 20 if has_ctx else 36,
                "top_p": 0.80 if has_ctx else 0.90,
                "min_p": 0.05 if has_ctx else 0.06,
                "repeat_penalty": 1.12,
                "stop": active_stops,
                "special": True,
                "id_slot": 0,
                "cache_prompt": True,
                "stream": True,
            }

            # 1) Saf kesin/canlı araç sonucu (Tarih/Saat, Matematik Motoru, Canlı Spor vb.) -> 0 halüsinasyon, anında akış!
            rag_s = round(float(meta.get("elapsed_s") or 0.0), 2)
            if direct_reply:
                yield f"event: token\ndata: {json.dumps({'text': direct_reply}, ensure_ascii=False)}\n\n"
                done_payload = {
                    "reply": direct_reply,
                    "thought": "",
                    "thought_s": 0.0,
                    "rag_s": rag_s,
                    "llm_s": 0.0,
                    "total_s": round(time.time() - t0, 2),
                    "lang": lang,
                }
                print(f"[SÜRE] RAG: {rag_s:.2f}s | LLM: 0.00s | Toplam: {done_payload['total_s']:.2f}s", flush=True)
                yield f"event: done\ndata: {json.dumps(done_payload, ensure_ascii=False)}\n\n"
                return

            print(
                f"[LLM PAYLOAD] sys_chars={p_stats.get('sys_chars', 0)} | hist_chars={p_stats.get('hist_chars', 0)} | "
                f"rag_chars={p_stats.get('rag_chars', 0)} | est_tokens~={p_stats.get('est_tokens', 0)} | cache_prompt=True",
                flush=True,
            )

            # 2) Kesin sonuç + LLM açıklaması (hibrit mod)
            if exact_prefix:
                prefix_block = exact_prefix + "\n\n"
                yield f"event: token\ndata: {json.dumps({'text': prefix_block}, ensure_ascii=False)}\n\n"

            in_thinking = use_cot
            thought_raw = ""
            accumulated = ""
            sent_len = 0
            caps_guard_active: Optional[bool] = None

            t_llm0 = time.time()
            client = _get_http_client()
            line_queue: asyncio.Queue = asyncio.Queue()
            _END = object()

            async def _pump_llama_lines():
                try:
                    async with client.stream("POST", f"{LLAMA_URL}/completion", json=payload) as resp:
                        if resp.status_code != 200:
                            err = await resp.aread()
                            await line_queue.put(("error", f"LLM HTTP {resp.status_code}: {err.decode('utf-8', 'ignore')[:200]}"))
                            return
                        async for ln in resp.aiter_lines():
                            await line_queue.put(("line", ln))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    await line_queue.put(("error", f"LLM bağlantı/akış hatası: {str(exc)[:200]}"))
                finally:
                    await line_queue.put((_END, None))

            pump_task = asyncio.create_task(_pump_llama_lines())
            try:
                while True:
                    if await request.is_disconnected():
                        return
                    try:
                        kind, val = await asyncio.wait_for(line_queue.get(), timeout=5.0)
                    except asyncio.TimeoutError:
                        # İlk token / prefill beklemesinde bağlantıyı her 5 sn'de bir canlı tut!
                        yield ": keep-alive\n\n"
                        continue
                    if kind is _END:
                        break
                    if kind == "error":
                        yield f"event: error\ndata: {json.dumps({'detail': str(val)}, ensure_ascii=False)}\n\n"
                        return
                    line = str(val or "")
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if not data_str or data_str == "[DONE]":
                        continue
                    try:
                        obj = json.loads(data_str)
                    except Exception:
                        continue
                    piece = obj.get("content", "")
                    if piece:
                        if in_thinking:
                            # Yüksek modda içsel akıl yürütme sessizce yürür; kullanıcıya ara düşünce verisi gösterilmez!
                            thought_raw += piece
                            hit_t = False
                            for tm in TURN_STOP_MARKERS:
                                ti = thought_raw.find(tm)
                                if ti >= 0:
                                    thought_raw = thought_raw[:ti]
                                    hit_t = True
                                    break
                            if hit_t:
                                break

                            ci, clen = _find_close_think(thought_raw)
                            if ci >= 0:
                                in_thinking = False
                                after = thought_raw[ci + clen :].lstrip("\n")
                                if after:
                                    accumulated += after
                                    if caps_guard_active is None:
                                        alphas_so_far = [ch for ch in accumulated if ch.isalpha()]
                                        if any(ch.islower() for ch in alphas_so_far):
                                            caps_guard_active = False
                                        elif len(alphas_so_far) >= 16:
                                            caps_guard_active = is_runaway_allcaps(accumulated)
                                        elif len(alphas_so_far) >= 4:
                                            continue
                                    if caps_guard_active:
                                        continue
                                    if sent_len == 0:
                                        accumulated = capitalize_leading_char(accumulated, lang=lang)
                                    safe_end = _safe_flush_index(accumulated, sent_len, stop_prefixes=active_stop_prefixes)
                                    if safe_end > sent_len:
                                        to_send = accumulated[sent_len:safe_end]
                                        sent_len = safe_end
                                        yield f"event: token\ndata: {json.dumps({'text': to_send}, ensure_ascii=False)}\n\n"
                        else:
                            accumulated += piece
                            if has_emoji_spam(accumulated):
                                break
                            hit_turn = False
                            for tm in TURN_STOP_MARKERS:
                                ti = accumulated.find(tm)
                                if ti >= 0:
                                    accumulated = accumulated[:ti]
                                    hit_turn = True
                                    break
                            if hit_turn:
                                break
                            # Kapanan parantez/köşeli-parantez kaynak notlarını ([1], [Kaynak 1], (Kaynak:...)) canlı akıştan anında sil
                            if ")" in accumulated[sent_len:]:
                                cleaned_tail = CITATION_PAREN_RE.sub("", accumulated[sent_len:])
                                if cleaned_tail != accumulated[sent_len:]:
                                    accumulated = accumulated[:sent_len] + cleaned_tail
                            if "]" in accumulated[sent_len:] and "```" not in accumulated:
                                cleaned_tail = INLINE_CITATION_BRACKET_RE.sub("", accumulated[sent_len:])
                                if cleaned_tail != accumulated[sent_len:]:
                                    accumulated = accumulated[:sent_len] + cleaned_tail
                            # Yasaklı kapanış kalıbı ("Başka nelerde yardımcı...", "Başka bir konuda...") oluştuğu anda ekrana hiç düşmeden kes!
                            closing_cut = _find_closing_cut_index(accumulated, sent_len)
                            if closing_cut >= 0:
                                accumulated = accumulated[:closing_cut].rstrip()
                                if not caps_guard_active and len(accumulated) > sent_len:
                                    to_send = accumulated[sent_len:]
                                    sent_len = len(accumulated)
                                    yield f"event: token\ndata: {json.dumps({'text': to_send}, ensure_ascii=False)}\n\n"
                                break
                            # Büyük-harf kilitlenmesi koruması: normal küçük harf içeren yanıtlarda 0ms gecikme;
                            # yalnızca tamamen BÜYÜK HARF başlayan nadir durumlarda kısa bekleyip akış sonunda düzgün harfle gönderir
                            if caps_guard_active is None:
                                alphas_so_far = [ch for ch in accumulated if ch.isalpha()]
                                if any(ch.islower() for ch in alphas_so_far):
                                    caps_guard_active = False
                                elif len(alphas_so_far) >= 16:
                                    caps_guard_active = is_runaway_allcaps(accumulated)
                                elif len(alphas_so_far) >= 4:
                                    continue
                            if caps_guard_active:
                                continue
                            if sent_len == 0:
                                accumulated = capitalize_leading_char(accumulated, lang=lang)
                            safe_end = _safe_flush_index(accumulated, sent_len, stop_prefixes=active_stop_prefixes)
                            if safe_end > sent_len:
                                to_send = accumulated[sent_len:safe_end]
                                sent_len = safe_end
                                yield f"event: token\ndata: {json.dumps({'text': to_send}, ensure_ascii=False)}\n\n"
                            # AWS kesin süre sınırı: normal sorularda cümle bitiminde nazikçe dur
                            if (
                                N_CTX <= 2150
                                and not wants_long_req
                                and (time.time() - t0) >= MAX_AWS_RESPONSE_S
                                and len(accumulated.strip()) >= 30
                                and accumulated.rstrip().endswith((".", "!", "?", "…"))
                            ):
                                break
                    if obj.get("stop"):
                        break
            finally:
                if not pump_task.done():
                    pump_task.cancel()
                    try:
                        await pump_task
                    except BaseException:
                        pass

            if await request.is_disconnected():
                return

            # Güvenlik ağı: Model </think> kapatmayı unuttuysa tüm çıktıyı normal cevaba aktar (boş kalmasın!)
            if in_thinking:
                accumulated = thought_raw

            final_clean = clean_model_reply(accumulated, lang=lang)
            if len(final_clean) > sent_len:
                rem = final_clean[sent_len:]
                yield f"event: token\ndata: {json.dumps({'text': rem}, ensure_ascii=False)}\n\n"

            llm_s = round(time.time() - t_llm0, 2)
            full_final = f"{exact_prefix}\n\n{final_clean}".strip() if exact_prefix else final_clean
            done_payload = {
                "reply": full_final,
                "thought": "",
                "thought_s": 0.0,
                "rag_s": rag_s,
                "llm_s": llm_s,
                "total_s": round(time.time() - t0, 2),
                "lang": lang,
            }
            print(f"[SÜRE] RAG: {rag_s:.2f}s | LLM: {llm_s:.2f}s | Toplam: {done_payload['total_s']:.2f}s", flush=True)
            yield f"event: done\ndata: {json.dumps(done_payload, ensure_ascii=False)}\n\n"
        except asyncio.CancelledError:
            return
        except HTTPException as he:
            yield f"event: error\ndata: {json.dumps({'detail': str(he.detail)}, ensure_ascii=False)}\n\n"
        except Exception as exc:
            yield f"event: error\ndata: {json.dumps({'detail': str(exc)[:200]}, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
