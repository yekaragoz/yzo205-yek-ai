import os
import random
import torch
from datasets import Dataset, load_dataset
from peft import LoraConfig, get_peft_model
from transformers import (
    AutoModelForCausalLM,
    AutoTokenizer,
    Trainer,
    TrainingArguments,
)

os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"

BASE_MODEL = "Qwen/Qwen2.5-1.5B-Instruct"
OUTPUT_ADAPTER_DIR = r"C:\Users\Casper\yzo205-finetuned\lora-adapter"
OUTPUT_MERGED_DIR = r"C:\Users\Casper\yzo205-finetuned\qwen25-1.5b-tr-en"

SYSTEM_PROMPT = (
    "Sen hem Türkçe hem İngilizceyi akıcı, doğal ve doğru konuşan yardımcı bir yapay zeka asistanısın. "
    "Kullanıcı Türkçe yazarsa doğal ve doğru Türkçe ile, İngilizce yazarsa doğal ve doğru İngilizce ile cevap ver."
)

GOLDEN_PAIRS = [
    ("Merhaba, kendini tanıtır mısın?", "Merhaba! Ben hem Türkçe hem de İngilizce konuşabilen yardımcı bir yapay zeka asistanıyım. Sorularını yanıtlamak, bilgi vermek ve sohbet etmek için buradayım. Sana nasıl yardımcı olabilirim?"),
    ("Hello, can you introduce yourself?", "Hello! I am a helpful AI assistant fluent in both Turkish and English. I am here to answer your questions, explain topics, and help with your tasks. How can I help you today?"),
    ("Türkiye'nin başkenti neresidir?", "Türkiye'nin başkenti Ankara'dır. 13 Ekim 1923 tarihinde başkent ilan edilmiştir."),
    ("What is the capital of Türkiye?", "The capital of Türkiye is Ankara. It was declared the capital on October 13, 1923."),
    ("Türkiye'nin en kalabalık şehri hangisidir?", "Türkiye'nin en kalabalık şehri İstanbul'dur. Başkent ise Ankara'dır."),
    ("What is the most populous city in Turkey?", "The most populous city in Turkey is Istanbul, while the capital city is Ankara."),
    ("Yapay zeka nedir, kısaca açıklar mısın?", "Yapay zeka (YZ), bilgisayarların ve yazılımların öğrenme, akıl yürütme, problem çözme ve doğal dili anlama gibi insan benzeri bilişsel görevleri yerine getirmesini sağlayan bilgisayar bilimi alanıdır."),
    ("What is artificial intelligence?", "Artificial intelligence (AI) is a branch of computer science focused on building systems capable of performing tasks that normally require human intelligence, such as learning, reasoning, problem-solving, and understanding natural language."),
    ("Docker ne işe yarar?", "Docker, uygulamaları ve tüm bağımlılıklarını 'konteyner' adı verilen hafif, taşınabilir paketler içine alır. Böylece bir uygulama kendi bilgisayarında nasıl çalışıyorsa sunucuda da aynı şekilde sorunsuz çalışır."),
    ("What is Docker used for?", "Docker packages applications and all their dependencies into lightweight, portable containers so that software runs consistently across different environments, from a developer's laptop to cloud servers."),
    ("Fine-tuning nedir?", "Fine-tuning (ince ayar), önceden büyük verilerle eğitilmiş bir yapay zeka modelini belirli bir dil, alan veya görev için daha küçük ve kaliteli bir veri setiyle yeniden eğiterek uzmanlaştırma sürecidir."),
    ("What is LoRA fine-tuning?", "LoRA (Low-Rank Adaptation) is an efficient fine-tuning method that freezes the original weights of a large language model and trains only small low-rank adapter matrices, drastically reducing GPU memory and training time."),
    ("Bugün nasılsın?", "Teşekkür ederim, harikayım! Senin için ne yapabilirim?"),
    ("How are you today?", "I'm doing great, thank you for asking! How can I help you today?"),
    ("Python'da liste ve demet (tuple) arasındaki fark nedir?", "Python'da listeler (list) değiştirilebilir (mutable) yapılardır; yani oluşturulduktan sonra eleman ekleyip çıkarabilirsin. Demetler (tuple) ise değiştirilemez (immutable) yapılardır; verinin sabit kalması gerektiğinde tercih edilir."),
    ("Explain the difference between a list and a tuple in Python.", "In Python, lists are mutable, meaning you can add, remove, or modify elements after creation. Tuples are immutable, meaning their contents cannot be changed once created, making them faster and safer for fixed data."),
]


def build_user_prompt(instruction, inp) -> str:
    instruction = (instruction or "").strip()
    inp = (inp or "").strip()
    return f"{instruction}\n\n{inp}" if inp else instruction


def prepare_examples(tr_count: int = 4000, en_count: int = 1500):
    print("Veri seti indiriliyor: malhajar/alpaca-gpt4-tr ...")
    raw = load_dataset("malhajar/alpaca-gpt4-tr", split="train").shuffle(seed=42)

    examples = []

    # 1) Türkçe örnekler
    tr_added = 0
    for row in raw:
        if tr_added >= tr_count:
            break
        u = build_user_prompt(row.get("instruction-turkish"), row.get("input-turkish"))
        a = (row.get("output-turkish") or "").strip()
        if len(u) >= 5 and len(a) >= 15:
            examples.append({"user": u, "assistant": a})
            tr_added += 1

    # 2) İngilizce denge örnekleri (farklı dilimden)
    en_added = 0
    start_idx = min(len(raw), tr_count + 5000)
    for row in raw.select(range(start_idx, len(raw))):
        if en_added >= en_count:
            break
        u = build_user_prompt(row.get("instruction"), row.get("input"))
        a = (row.get("output") or "").strip()
        if len(u) >= 5 and len(a) >= 15:
            examples.append({"user": u, "assistant": a})
            en_added += 1

    # 3) Seçkin iki dilli örnekler
    for _ in range(3):
        for u, a in GOLDEN_PAIRS:
            examples.append({"user": u, "assistant": a})

    random.seed(42)
    random.shuffle(examples)
    print(f"Hazır örnek: {len(examples)} (TR: {tr_added}, EN: {en_added}, Golden: {len(GOLDEN_PAIRS)*3})")
    return Dataset.from_list(examples)


def tokenize_and_mask(dataset, tokenizer, max_length: int = 512):
    def _process(example):
        prompt_msgs = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": example["user"]},
        ]
        full_msgs = prompt_msgs + [{"role": "assistant", "content": example["assistant"]}]

        prompt_text = tokenizer.apply_chat_template(
            prompt_msgs, tokenize=False, add_generation_prompt=True
        )
        full_text = tokenizer.apply_chat_template(
            full_msgs, tokenize=False, add_generation_prompt=False
        )

        prompt_ids = tokenizer(prompt_text, add_special_tokens=False)["input_ids"]
        full_ids = tokenizer(
            full_text, add_special_tokens=False, truncation=True, max_length=max_length
        )["input_ids"]

        prompt_len = min(len(prompt_ids), len(full_ids))
        labels = [-100] * prompt_len + full_ids[prompt_len:]

        return {
            "input_ids": full_ids,
            "attention_mask": [1] * len(full_ids),
            "labels": labels,
            "has_target": any(x != -100 for x in labels),
        }

    tokenized = dataset.map(_process, remove_columns=dataset.column_names)
    tokenized = tokenized.filter(lambda x: x["has_target"])
    return tokenized.remove_columns(["has_target"])


class ChatDataCollator:
    def __init__(self, pad_token_id: int):
        self.pad_token_id = pad_token_id

    def __call__(self, features):
        max_len = max(len(f["input_ids"]) for f in features)
        ids, masks, labels = [], [], []
        for f in features:
            pad = max_len - len(f["input_ids"])
            ids.append(f["input_ids"] + [self.pad_token_id] * pad)
            masks.append(f["attention_mask"] + [0] * pad)
            labels.append(f["labels"] + [-100] * pad)
        return {
            "input_ids": torch.tensor(ids, dtype=torch.long),
            "attention_mask": torch.tensor(masks, dtype=torch.long),
            "labels": torch.tensor(labels, dtype=torch.long),
        }


def quick_test(model, tokenizer):
    print("\n" + "=" * 60)
    print("EĞİTİLMİŞ MODEL HIZLI TESTİ (TÜRKÇE + İNGİLİZCE)")
    print("=" * 60)
    model.eval()
    questions = [
        "Merhaba, kendini kısaca tanıtır mısın?",
        "Türkiye'nin başkenti neresidir?",
        "What is the capital of Türkiye?",
        "Yapay zeka mühendisliğinde Docker neden önemlidir?",
        "Explain what LoRA fine-tuning is in two sentences.",
    ]
    for q in questions:
        msgs = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": q},
        ]
        text = tokenizer.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True)
        inputs = tokenizer([text], return_tensors="pt").to(model.device)
        with torch.no_grad():
            out = model.generate(
                **inputs,
                max_new_tokens=128,
                do_sample=True,
                temperature=0.4,
                top_p=0.9,
                pad_token_id=tokenizer.eos_token_id,
            )
        reply = tokenizer.decode(out[0][inputs["input_ids"].shape[1]:], skip_special_tokens=True).strip()
        print(f"\nSoru : {q}\nCevap: {reply}")


def main():
    assert torch.cuda.is_available(), "CUDA GPU bulunamadı!"
    print(f"GPU: {torch.cuda.get_device_name(0)}")

    tokenizer = AutoTokenizer.from_pretrained(BASE_MODEL)
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token

    raw_ds = prepare_examples(tr_count=4000, en_count=1500)
    split = raw_ds.train_test_split(test_size=0.03, seed=42)
    train_ds = tokenize_and_mask(split["train"], tokenizer, max_length=512)
    eval_ds = tokenize_and_mask(split["test"], tokenizer, max_length=512)
    print(f"Eğitim: {len(train_ds)} | Doğrulama: {len(eval_ds)}")

    print(f"Temel model yükleniyor (bfloat16): {BASE_MODEL}")
    model = AutoModelForCausalLM.from_pretrained(
        BASE_MODEL,
        dtype=torch.bfloat16,
        use_kernels=False,
    ).to("cuda")
    model.use_kernels = False
    model.config.use_cache = False
    model.enable_input_require_grads()

    lora_config = LoraConfig(
        r=16,
        lora_alpha=32,
        lora_dropout=0.05,
        bias="none",
        task_type="CAUSAL_LM",
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
    )
    model = get_peft_model(model, lora_config)
    model.print_trainable_parameters()

    training_args = TrainingArguments(
        output_dir=r"C:\Users\Casper\yzo205-finetuned\checkpoints",
        num_train_epochs=1,
        per_device_train_batch_size=1,
        per_device_eval_batch_size=1,
        gradient_accumulation_steps=16,
        learning_rate=1e-4,
        lr_scheduler_type="cosine",
        warmup_steps=20,
        bf16=True,
        activation_checkpointing=True,
        activation_checkpointing_kwargs={"use_reentrant": False},
        logging_steps=15,
        eval_strategy="steps",
        eval_steps=100,
        save_strategy="no",
        dataloader_num_workers=0,
        report_to="none",
    )

    trainer = Trainer(
        model=model,
        args=training_args,
        train_dataset=train_ds,
        eval_dataset=eval_ds,
        processing_class=tokenizer,
        data_collator=ChatDataCollator(tokenizer.pad_token_id),
    )

    print("LoRA eğitimi başlıyor...")
    trainer.train()

    os.makedirs(OUTPUT_ADAPTER_DIR, exist_ok=True)
    os.makedirs(OUTPUT_MERGED_DIR, exist_ok=True)

    print(f"LoRA adaptörü kaydediliyor: {OUTPUT_ADAPTER_DIR}")
    model.save_pretrained(OUTPUT_ADAPTER_DIR)
    tokenizer.save_pretrained(OUTPUT_ADAPTER_DIR)

    del trainer
    torch.cuda.empty_cache()

    print("LoRA ağırlıkları temel modelle birleştiriliyor (merge)...")
    merged_model = model.merge_and_unload()
    merged_model.gradient_checkpointing_disable()
    merged_model.config.use_cache = True
    merged_model.save_pretrained(OUTPUT_MERGED_DIR, safe_serialization=True)
    tokenizer.save_pretrained(OUTPUT_MERGED_DIR)
    print(f"Birleştirilmiş model hazır: {OUTPUT_MERGED_DIR}")

    quick_test(merged_model, tokenizer)


if __name__ == "__main__":
    main()