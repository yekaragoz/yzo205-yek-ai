import os
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig, TextStreamer

os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"

MODEL_ID = "Qwen/Qwen3-4B-Instruct-2507"
SYSTEM_PROMPT = (
    "Sen hem Türkçe hem İngilizceyi akıcı, doğal ve doğru konuşan yardımcı bir yapay zeka asistanısın. "
    "Kullanıcı Türkçe yazarsa doğal ve doğru Türkçe ile, İngilizce yazarsa doğal ve doğru İngilizce ile cevap ver."
)

print(f"4-bit modda model yükleniyor: {MODEL_ID} ...")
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
    device_map="auto",
    use_kernels=False,
)
model.eval()

streamer = TextStreamer(tokenizer, skip_prompt=True, skip_special_tokens=True)
history = []

print("\nQwen3-4B hazır! Aynı soruları ('Erciyes Dağı nerededir', 'Türkiye'deki partiler' vb.) sorup farkı gör!")
print("Komutlar: 'temizle' | 'cikis'\n" + "-" * 60)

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

    history.append({"role": "user", "content": user_msg})
    messages = [{"role": "system", "content": SYSTEM_PROMPT}] + history[-8:]

    text = tokenizer.apply_chat_template(
        messages, tokenize=False, add_generation_prompt=True
    )
    inputs = tokenizer([text], return_tensors="pt").to("cuda")

    print("Bot: ", end="", flush=True)
    with torch.no_grad():
        output_ids = model.generate(
            **inputs,
            max_new_tokens=384,
            do_sample=True,
            temperature=0.6,
            top_p=0.9,
            pad_token_id=tokenizer.eos_token_id,
            streamer=streamer,
        )

    reply = tokenizer.decode(
        output_ids[0][inputs["input_ids"].shape[1]:], skip_special_tokens=True
    ).strip()
    history.append({"role": "assistant", "content": reply})
