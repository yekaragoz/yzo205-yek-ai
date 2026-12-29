import os
import torch
from transformers import (
    AutoTokenizer,
    BitsAndBytesConfig,
    Gemma3ForConditionalGeneration,
    TextStreamer,
)
from rag_engine import build_system_prompt, detect_language, retrieve_context, sanitize_chat_messages

os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"

MODEL_ID = os.getenv("GEMMA_MODEL", "unsloth/gemma-3-4b-it")

print(f"4-bit modda Google Gemma-3-4B + Derin RAG v3 yükleniyor: {MODEL_ID} ...")
bnb_config = BitsAndBytesConfig(
    load_in_4bit=True,
    bnb_4bit_quant_type="nf4",
    bnb_4bit_compute_dtype=torch.bfloat16,
    bnb_4bit_use_double_quant=True,
)

tokenizer = AutoTokenizer.from_pretrained(MODEL_ID)
model = Gemma3ForConditionalGeneration.from_pretrained(
    MODEL_ID,
    quantization_config=bnb_config,
    device_map={"": 0},
    use_kernels=False,
)
model.eval()

stop_ids = [tokenizer.eos_token_id]
eot_id = tokenizer.convert_tokens_to_ids("<end_of_turn>")
if isinstance(eot_id, int) and eot_id != tokenizer.unk_token_id:
    stop_ids.append(eot_id)

streamer = TextStreamer(tokenizer, skip_prompt=True, skip_special_tokens=True)
history = []

print("\nGoogle Gemma-3-4B + Derin RAG v3 hazır!")
print("Önce samimi sohbet et ('selamlar nasılsın', 'ne diyon ya'), sonra bilgi sor ('Türkiyedeki anayasalar nelerdir')!")
print("Komutlar: 'temizle' | 'cikis'\n" + "-" * 72)

while True:
    try:
        user_msg = input("\nSen: ").strip()
    except (EOFError, KeyboardInterrupt):
        break

    if not user_msg:
        continue
    if user_msg.lower() in ("cikis", "çıkış", "exit", "quit"):
        break
    if user_msg.lower() in ("temizle", "clear", "reset"):
        history.clear()
        print("Sohbet temizlendi.")
        continue

    lang = detect_language(user_msg)
    context, sources, meta = retrieve_context(user_msg, history=history)
    system_prompt = build_system_prompt(lang, context=context)

    if context:
        print(
            f"🔎 [Derin Araştırma ({lang.upper()}): {meta['scanned_count']} kaynak tarandı "
            f"→ {meta['unique_domains']} farklı siteden {meta['selected_count']} güçlü kanıt seçildi ({meta['elapsed_s']} sn)]"
        )

    history.append({"role": "user", "content": user_msg})
    messages = sanitize_chat_messages(system_prompt, history, max_messages=9)

    text = tokenizer.apply_chat_template(
        messages, tokenize=False, add_generation_prompt=True
    )
    inputs = tokenizer([text], return_tensors="pt", add_special_tokens=False).to("cuda")

    temp = 0.3 if context else 0.7
    print("Bot: ", end="", flush=True)
    with torch.no_grad():
        output_ids = model.generate(
            **inputs,
            max_new_tokens=1024,
            do_sample=True,
            temperature=temp,
            top_p=0.9,
            repetition_penalty=1.05,
            eos_token_id=stop_ids,
            pad_token_id=tokenizer.eos_token_id,
            streamer=streamer,
        )

    reply = tokenizer.decode(
        output_ids[0][inputs["input_ids"].shape[1]:], skip_special_tokens=True
    ).strip()
    history.append({"role": "assistant", "content": reply})

    if sources:
        print("\n📚 Kullanılan Kaynaklar:")
        for s in sources[:5]:
            print(f"  - {s['title']} ({s['url']})")
