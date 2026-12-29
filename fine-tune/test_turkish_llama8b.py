import os
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig, TextStreamer

os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"

MODEL_ID = "ytu-ce-cosmos/Turkish-Llama-8b-DPO-v0.1"
SYSTEM_PROMPT = (
    "Sen hem Türkçe hem İngilizceyi akıcı, doğal ve doğru konuşan, güvenilir bilgi veren bir yapay zeka asistanısın. "
    "Kullanıcı Türkçe sorarsa doğru ve akıcı Türkçe ile, İngilizce sorarsa doğru ve akıcı İngilizce ile cevap ver."
)

print(f"4-bit modda YTÜ COSMOS Turkish-Llama-8B-DPO yükleniyor: {MODEL_ID} ...")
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

stop_ids = [tokenizer.eos_token_id]
eot_id = tokenizer.convert_tokens_to_ids("<|end_of_text|>")
if isinstance(eot_id, int) and eot_id != tokenizer.unk_token_id:
    stop_ids.append(eot_id)

streamer = TextStreamer(tokenizer, skip_prompt=True, skip_special_tokens=True)
history = []

print("\nYTÜ COSMOS Turkish-Llama-8B-DPO hazır! Aynı soruları sorup farkı gör!")
print("Komutlar: 'temizle' | 'cikis'\n" + "-" * 65)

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
    inputs = tokenizer([text], return_tensors="pt", add_special_tokens=False).to("cuda")

    print("Bot: ", end="", flush=True)
    with torch.no_grad():
        output_ids = model.generate(
            **inputs,
            max_new_tokens=384,
            do_sample=True,
            temperature=0.5,
            top_p=0.9,
            repetition_penalty=1.08,
            eos_token_id=stop_ids,
            pad_token_id=tokenizer.eos_token_id,
            streamer=streamer,
        )

    reply = tokenizer.decode(
        output_ids[0][inputs["input_ids"].shape[1]:], skip_special_tokens=True
    ).strip()
    history.append({"role": "assistant", "content": reply})
