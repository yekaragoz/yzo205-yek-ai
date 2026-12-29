import os
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig, TextStreamer
from rag_engine import build_system_prompt, detect_language, retrieve_context

os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"

# Eğitim bittiğinde aşağıyı r"C:\Users\Casper\yzo205-qwen3-4b-pro\merged" yapıp kendi modelini test edebilirsin!
MODEL_ID = os.getenv("TEST_MODEL", "Qwen/Qwen3-4B-Instruct-2507")

print(f"4-bit modda yükleniyor: {MODEL_ID} ...")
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
model.eval()

streamer = TextStreamer(tokenizer, skip_prompt=True, skip_special_tokens=True)
history = []

print("\nQwen3-4B + Pro Canlı RAG v2 (Haber + Web + Wikipedia + Takip Sorusu + Üslup Uyumu) hazır!")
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
    context, sources, search_q = retrieve_context(user_msg, history=history)
    system_prompt = build_system_prompt(lang, context=context)

    if context:
        print(f"🔎 [Canlı RAG ({lang.upper()}) | Arama: '{search_q}' | {len(sources)} kaynak]")

    history.append({"role": "user", "content": user_msg})
    messages = [{"role": "system", "content": system_prompt}] + history[-6:]

    text = tokenizer.apply_chat_template(
        messages, tokenize=False, add_generation_prompt=True
    )
    inputs = tokenizer([text], return_tensors="pt").to("cuda")

    temp = 0.35 if context else 0.7
    print("Bot: ", end="", flush=True)
    with torch.no_grad():
        output_ids = model.generate(
            **inputs,
            max_new_tokens=1024,
            do_sample=True,
            temperature=temp,
            top_p=0.9,
            repetition_penalty=1.06,
            pad_token_id=tokenizer.eos_token_id,
            streamer=streamer,
        )

    reply = tokenizer.decode(
        output_ids[0][inputs["input_ids"].shape[1]:], skip_special_tokens=True
    ).strip()
    history.append({"role": "assistant", "content": reply})

    if sources:
        print("\n📚 Kaynaklar:")
        for s in sources[:3]:
            print(f"  - {s['title']} ({s['url']})")
