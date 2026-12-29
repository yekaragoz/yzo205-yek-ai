import os
import sys
import time
import torch
from transformers import (
    AutoModelForCausalLM,
    AutoTokenizer,
    BitsAndBytesConfig,
    TextIteratorStreamer,
)
from threading import Thread
from rag_engine import (
    STOP_STRINGS,
    build_system_prompt,
    clean_model_reply,
    detect_language,
    has_emoji_spam,
    retrieve_context,
    sanitize_chat_messages,
)

os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"

MODEL_ID = os.getenv("GEMMA9B_MODEL", "ytu-ce-cosmos/Turkish-Gemma-9b-v0.1")
LORA_ADAPTER = os.getenv("LORA_ADAPTER", "").strip()

print(f"4-bit modda YTÜ COSMOS Turkish-Gemma-9B + Derin RAG v5.1 yükleniyor: {MODEL_ID} ...")
bnb_config = BitsAndBytesConfig(
    load_in_4bit=True,
    bnb_4bit_quant_type="nf4",
    bnb_4bit_compute_dtype=torch.bfloat16,
    bnb_4bit_use_double_quant=True,
)

tokenizer = AutoTokenizer.from_pretrained(MODEL_ID)
model = AutoModelForCausalLM.from_pretrained(
    MODEL_ID,
    quantization_config=bnb_config,
    device_map={"": 0},
    use_kernels=False,
)
if LORA_ADAPTER and os.path.isdir(LORA_ADAPTER):
    from peft import PeftModel
    print(f"✨ Cerrahi LoRA adaptörü bağlanıyor: {LORA_ADAPTER}")
    model = PeftModel.from_pretrained(model, LORA_ADAPTER)
model.eval()

stop_ids = [tokenizer.eos_token_id]
eot_id = tokenizer.convert_tokens_to_ids("<end_of_turn>")
if isinstance(eot_id, int) and eot_id != tokenizer.unk_token_id:
    stop_ids.append(eot_id)

history = []
active_mode = "normal"
active_rag = True
active_doc_text = ""
active_doc_name = ""

print("\nYTÜ COSMOS Turkish-Gemma-9B + Derin RAG v5.1 + Canlı Araçlar hazır!")
print("Komutlar:")
print("  • 'mod normal | akademik | kod | kisa'  -> Üslup modunu değiştir")
print("  • 'rag ac | kapat'                      -> Canlı internet araştırmasını aç/kapat")
print("  • 'belge C:\\yol\\dosya.txt' (veya .pdf)  -> Belge yükle, üzerinden soru sor ('belge sil' kapatır)")
print("  • Mesaja doğrudan https://... yapıştır  -> Web linkini anında okuyup özetler!")
print("  • 'temizle' | 'cikis'\n" + "-" * 76)


def load_local_doc(path: str):
    path = path.strip().strip('"').strip("'")
    if not os.path.isfile(path):
        print(f"❌ Dosya bulunamadı: {path}")
        return "", ""
    name = os.path.basename(path)
    if path.lower().endswith(".pdf"):
        try:
            from pypdf import PdfReader
            reader = PdfReader(path)
            text = "\n\n".join((p.extract_text() or "").strip() for p in reader.pages[:40])
        except ImportError:
            print("❌ PDF için önce 'pip install pypdf' çalıştır.")
            return "", ""
        except Exception as e:
            print(f"❌ PDF okunamadı: {e}")
            return "", ""
    else:
        with open(path, "rb") as f:
            raw = f.read()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("cp1254", errors="ignore")
    text = text.strip()[:45000]
    print(f"📄 Belge yüklendi: {name} ({len(text)} karakter)")
    return text, name


while True:
    try:
        user_msg = input(f"\n[{active_mode.upper()}] Sen: ").strip()
    except (EOFError, KeyboardInterrupt):
        break

    if not user_msg:
        continue
    low = user_msg.lower()
    if low in ("cikis", "çıkış", "exit", "quit"):
        break
    if low in ("temizle", "clear", "reset"):
        history.clear()
        print("Sohbet geçmişi temizlendi.")
        continue
    if low.startswith("mod "):
        m_map = {"normal": "normal", "akademik": "academic", "kod": "coder", "kisa": "concise", "kısa": "concise"}
        chosen = m_map.get(low.split(maxsplit=1)[1].strip())
        if chosen:
            active_mode = chosen
            print(f"🎛️ Mod değiştirildi: {active_mode}")
        else:
            print("Geçerli modlar: normal, akademik, kod, kisa")
        continue
    if low in ("rag ac", "rag aç"):
        active_rag = True
        print("🌐 Canlı RAG açıldı.")
        continue
    if low == "rag kapat":
        active_rag = False
        print("📴 Canlı RAG kapatıldı (saf model modu).")
        continue
    if low == "belge sil":
        active_doc_text, active_doc_name = "", ""
        print("📄 Aktif belge kaldırıldı.")
        continue
    if low.startswith("belge "):
        active_doc_text, active_doc_name = load_local_doc(user_msg[6:])
        continue

    t_start = time.time()
    lang = detect_language(user_msg)
    context, sources, meta = retrieve_context(
        user_msg,
        history=history,
        use_rag=active_rag,
        doc_text=active_doc_text,
        doc_name=active_doc_name,
    )
    system_prompt = build_system_prompt(lang, context=context, mode=active_mode)

    if context:
        tools_str = f" | Araçlar: {', '.join(meta['tools_used'])}" if meta.get("tools_used") else ""
        print(
            f"🔎 [Derin Araştırma v5.1 ({lang.upper()}){tools_str}: {meta['scanned_count']} kaynak "
            f"→ {meta['selected_count']} kanıt ({meta['elapsed_s']} sn)]"
        )

    history.append({"role": "user", "content": user_msg})
    messages = sanitize_chat_messages(system_prompt, history, max_messages=9)

    text = tokenizer.apply_chat_template(
        messages, tokenize=False, add_generation_prompt=True
    )
    inputs = tokenizer([text], return_tensors="pt", add_special_tokens=False).to("cuda")

    max_toks = 900 if context else 300
    temp = 0.25 if context else 0.55

    # 18 karakterlik tamponlu temiz akış: "(Not:" veya emoji yağmuru ekrana HİÇ sızmaz!
    streamer = TextIteratorStreamer(tokenizer, skip_prompt=True, skip_special_tokens=True)
    gen_kwargs = dict(
        **inputs,
        max_new_tokens=max_toks,
        do_sample=True,
        temperature=temp,
        top_k=32,
        top_p=0.85,
        repetition_penalty=1.1,
        eos_token_id=stop_ids,
        pad_token_id=tokenizer.eos_token_id,
        stop_strings=STOP_STRINGS,
        tokenizer=tokenizer,
        streamer=streamer,
    )
    thread = Thread(target=model.generate, kwargs=gen_kwargs)
    thread.start()

    print("Bot: ", end="", flush=True)
    accumulated = ""
    sent_len = 0
    holdback = 18
    for piece in streamer:
        accumulated += piece
        if has_emoji_spam(accumulated):
            break
        if len(accumulated) - sent_len > holdback:
            safe_end = len(accumulated) - holdback
            sys.stdout.write(accumulated[sent_len:safe_end])
            sys.stdout.flush()
            sent_len = safe_end

    thread.join()
    reply = clean_model_reply(accumulated)
    if len(reply) > sent_len:
        sys.stdout.write(reply[sent_len:])
        sys.stdout.flush()
    print()

    history.append({"role": "assistant", "content": reply})

    elapsed = time.time() - t_start
    print(f"⏱️  [{elapsed:.1f} sn]")
    if sources:
        print("📚 Kullanılan Kaynaklar:")
        for s in sources[:5]:
            print(f"  - {s['title']} ({s['url']})")
