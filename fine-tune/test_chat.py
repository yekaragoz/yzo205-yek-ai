import os
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer, TextStreamer

os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"

MODEL_DIR = r"C:\Users\Casper\yzo205-finetuned\qwen25-1.5b-tr-en"
SYSTEM_PROMPT = (
    "Sen hem Türkçe hem İngilizceyi akıcı, doğal ve doğru konuşan yardımcı bir yapay zeka asistanısın. "
    "Kullanıcı Türkçe yazarsa doğal ve doğru Türkçe ile, İngilizce yazarsa doğal ve doğru İngilizce ile cevap ver."
)

print("Model GPU'ya yükleniyor...")
tokenizer = AutoTokenizer.from_pretrained(MODEL_DIR)
model = AutoModelForCausalLM.from_pretrained(
    MODEL_DIR,
    dtype=torch.bfloat16,
    use_kernels=False,
).to("cuda")
model.eval()

streamer = TextStreamer(tokenizer, skip_prompt=True, skip_special_tokens=True)
history = []

print("\nHazır! İstediğin soruyu sorabilirsin.")
print("Komutlar: 'temizle' (sohbeti sıfırlar) | 'cikis' (çıkar)\n" + "-" * 55)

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
        print("Sohbet geçmişi temizlendi.")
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
            max_new_tokens=320,
            do_sample=True,
            temperature=0.5,
            top_p=0.9,
            repetition_penalty=1.1,
            pad_token_id=tokenizer.eos_token_id,
            streamer=streamer,
        )

    reply = tokenizer.decode(
        output_ids[0][inputs["input_ids"].shape[1]:], skip_special_tokens=True
    ).strip()
    history.append({"role": "assistant", "content": reply})
