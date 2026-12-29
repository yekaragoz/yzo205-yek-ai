import gc
import os
import random
import torch
from datasets import Dataset, load_dataset
from peft import LoraConfig, PeftModel, get_peft_model, prepare_model_for_kbit_training
from transformers import (
    AutoModelForCausalLM,
    AutoTokenizer,
    BitsAndBytesConfig,
    Trainer,
    TrainingArguments,
)

os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"

BASE_MODEL = "Qwen/Qwen3-4B-Instruct-2507"
OUT_ROOT = r"C:\Users\Casper\yzo205-qwen3-4b-pro"
OUTPUT_ADAPTER_DIR = os.path.join(OUT_ROOT, "lora-adapter")
OUTPUT_MERGED_DIR = os.path.join(OUT_ROOT, "merged")

SYS_TR = (
    "Sen doğal, akıcı ve doğru Türkçe konuşan zeki bir yapay zeka asistanısın. "
    "Kullanıcının üslubuna (samimi, resmi, akademik veya teknik) ve verdiği tüm talimatlara birebir uyum sağla. "
    "Kaynak bilgisi verildiyse yalnızca o kaynaklardaki gerçeklere dayan, uydurma."
)

SYS_EN = (
    "You are a highly capable, fluent, and accurate AI assistant. "
    "Match the user's tone (casual, formal, academic, or technical) and strictly follow all prompt instructions. "
    "When reference sources are provided, base your answer strictly on those sources without fabricating facts."
)

# Üslup uyumu, kesin talimat takibi ve RAG kaynak sadakati için seçkin eğitim örnekleri
GOLDEN_CONVERSATIONS = [
    # Samimi üslup
    (
        SYS_TR,
        "Kanka bana Docker ne işe yarar 2 cümlede basitçe anlatsana",
        "Kanka şöyle düşün: Docker, yazdığın uygulamayı tüm kütüphaneleriyle tek bir taşınabilir kutuya (konteynere) paketliyor. Böylece 'benim bilgisayarımda çalışıyordu' derdi bitiyor; nereye atarsan aynı şekilde tıkır tıkır çalışıyor!",
    ),
    # Akademik / resmi üslup
    (
        SYS_TR,
        "Büyük dil modellerinde LoRA ince ayar yöntemini akademik bir dille kısaca açıklayınız.",
        "LoRA (Low-Rank Adaptation), önceden eğitilmiş büyük dil modellerinin temel ağırlık matrislerini dondurarak yalnızca düşük dereceli (low-rank) ayrıştırılmış ek matrislerin eğitilmesine dayanan parametre-verimli bir ince ayar yöntemidir. Bu yaklaşım, modelin genel temsil gücünü korurken bellek gereksinimini ve hesaplama maliyetini önemli ölçüde azaltmaktadır.",
    ),
    # Kesin biçim talimatı (tek cümle)
    (
        SYS_TR,
        "Yapay zekâ nedir? Sadece tek cümlede cevapla.",
        "Yapay zekâ, bilgisayar sistemlerinin öğrenme, akıl yürütme, problem çözme ve dili anlama gibi insan benzeri bilişsel görevleri yerine getirmesini sağlayan bilgisayar bilimi alanıdır.",
    ),
    # Kesin biçim talimatı (3 madde)
    (
        SYS_TR,
        "RAG mimarisinin en büyük avantajlarını tam 3 kısa maddede özetle.",
        "1. **Güncel bilgi erişimi:** Modeli yeniden eğitmeden canlı web veya veritabanı kaynaklarından en yeni bilgileri çeker.\n2. **Halüsinasyonu azaltma:** Yanıtları doğrulanmış kaynaklara dayandırdığı için uydurma bilgi riskini düşürür.\n3. **Şeffaflık:** Hangi kaynaktan yararlandığını göstererek bilginin doğrulanmasını kolaylaştırır.",
    ),
    # RAG kaynak sadakati (TR)
    (
        SYS_TR + "\n\n### Doğrulanmış Güncel Kaynaklar:\n[1] Wikipedia: Erciyes: Erciyes, İç Anadolu Bölgesi'nde, Kayseri'nin 25 km güneybatısında yer alan 3.917 metre yüksekliğinde sönmüş bir stratovolkandır.",
        "Erciyes Dağı nerededir ve yüksekliği kaç metredir?",
        "Erciyes Dağı, İç Anadolu Bölgesi'nde, Kayseri şehir merkezinin yaklaşık 25 km güneybatısında yer alan sönmüş bir stratovolkandır. Zirve yüksekliği **3.917 metredir**.",
    ),
    # RAG dürüstlük (kaynakta yoksa uydurmama)
    (
        SYS_TR + "\n\n### Doğrulanmış Güncel Kaynaklar:\n[1] Haber: Yapay zeka zirvesi Ankara'da düzenlendi ve teknoloji liderleri katıldı.",
        "Bu zirveye tam olarak kaç kişi katıldı?",
        "Paylaşılan kaynakta zirvenin Ankara'da düzenlendiği belirtiliyor ancak kesin katılımcı sayısına yer verilmemiş. Bu nedenle net bir sayı veremem.",
    ),
    # İngilizce samimi üslup
    (
        SYS_EN,
        "Hey bro, explain RAG in 2 simple sentences.",
        "Think of RAG as giving an AI an open-book exam instead of forcing it to memorize everything. Before answering, it looks up fresh, verified facts from live sources and uses them to give you an accurate reply.",
    ),
    # İngilizce akademik üslup
    (
        SYS_EN,
        "Briefly explain Retrieval-Augmented Generation in an academic tone.",
        "Retrieval-Augmented Generation (RAG) is a hybrid architecture that pairs a parametric language model with a non-parametric external retrieval system. By conditioning generation on dynamically retrieved, up-to-date documents, RAG significantly mitigates hallucinations and improves factual grounding without requiring full model retraining.",
    ),
    # İngilizce kesin talimat + RAG
    (
        SYS_EN + "\n\n### Verified Live Sources:\n[1] Wikipedia: Ankara is the capital of Türkiye and its second-largest city after Istanbul.",
        "What is the capital of Türkiye? Answer in one sentence.",
        "The capital of Türkiye is Ankara, which is also the country's second-largest city after Istanbul.",
    ),
    # Kod yazma talimatı (TR)
    (
        SYS_TR,
        "Python'da bir listenin ortalamasını alan temiz bir fonksiyon yaz.",
        "```python\ndef ortalama_hesapla(sayilar: list[float]) -> float:\n    if not sayilar:\n        raise ValueError(\"Liste boş olamaz.\")\n    return sum(sayilar) / len(sayilar)\n```\n\nBoş liste verilmesi durumunda sıfıra bölme hatasını önlemek için `ValueError` fırlatır.",
    ),
]


def load_curated_dataset():
    items = []

    # 1) serhatkagans/turkish-chat-sft-v3 (Tertemiz, doğal ana dil Türkçe sohbetler)
    print("1/3 Yükleniyor: serhatkagans/turkish-chat-sft-v3 ...")
    chat_ds = load_dataset("serhatkagans/turkish-chat-sft-v3", split="train").shuffle(seed=42)
    chat_count = 0
    for row in chat_ds:
        if chat_count >= 2200:
            break
        if row.get("thinking", False):
            continue
        msgs = row.get("messages") or []
        clean_msgs = [
            {"role": m["role"], "content": (m.get("content") or "").strip()}
            for m in msgs
            if m.get("role") in ("user", "assistant") and (m.get("content") or "").strip()
        ]
        if len(clean_msgs) >= 2 and clean_msgs[0]["role"] == "user" and clean_msgs[-1]["role"] == "assistant":
            # Çok uzun olmayan, temiz ve öz örnekleri seç
            total_chars = sum(len(m["content"]) for m in clean_msgs)
            if 40 <= total_chars <= 2200:
                items.append({"system": SYS_TR, "messages": clean_msgs})
                chat_count += 1

    # 2) CohereLabs/aya_dataset (Gerçek insanlar tarafından yazılmış TR + EN)
    print("2/3 Yükleniyor: CohereLabs/aya_dataset (TR + EN) ...")
    aya = load_dataset("CohereLabs/aya_dataset", split="train").shuffle(seed=42)
    aya_tr, aya_en = 0, 0
    for row in aya:
        if aya_tr >= 800 and aya_en >= 900:
            break
        code = row.get("language_code")
        inp = (row.get("inputs") or "").strip()
        tgt = (row.get("targets") or "").strip()
        if len(inp) < 8 or len(tgt) < 20 or len(inp) + len(tgt) > 2000:
            continue
        if code == "tur" and aya_tr < 800:
            items.append(
                {
                    "system": SYS_TR,
                    "messages": [{"role": "user", "content": inp}, {"role": "assistant", "content": tgt}],
                }
            )
            aya_tr += 1
        elif code == "eng" and aya_en < 900:
            items.append(
                {
                    "system": SYS_EN,
                    "messages": [{"role": "user", "content": inp}, {"role": "assistant", "content": tgt}],
                }
            )
            aya_en += 1

    # 3) Seçkin üslup + RAG + talimat uyumu örnekleri (10x ağırlık)
    print("3/3 Seçkin üslup ve RAG örnekleri ekleniyor ...")
    for _ in range(10):
        for sys_p, u, a in GOLDEN_CONVERSATIONS:
            items.append(
                {
                    "system": sys_p,
                    "messages": [{"role": "user", "content": u}, {"role": "assistant", "content": a}],
                }
            )

    random.seed(42)
    random.shuffle(items)
    print(
        f"Toplam seçkin örnek: {len(items)} "
        f"(Native TR Chat: {chat_count}, Aya TR: {aya_tr}, Aya EN: {aya_en}, Golden: {len(GOLDEN_CONVERSATIONS)*10})"
    )
    return Dataset.from_list(items)


def tokenize_and_mask(dataset, tokenizer, max_length: int = 640):
    def _process(example):
        sys_msg = [{"role": "system", "content": example["system"]}]
        msgs = example["messages"]

        # Son asistan cevabı dışındaki tüm geçmişi prompt olarak maskele (-100)
        prompt_msgs = sys_msg + msgs[:-1]
        full_msgs = sys_msg + msgs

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
            "has_target": sum(1 for x in labels if x != -100) >= 8,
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


def main():
    assert torch.cuda.is_available(), "CUDA GPU bulunamadı!"
    print(f"GPU: {torch.cuda.get_device_name(0)}")

    tokenizer = AutoTokenizer.from_pretrained(BASE_MODEL)
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token

    raw_ds = load_curated_dataset()
    split = raw_ds.train_test_split(test_size=0.03, seed=42)
    train_ds = tokenize_and_mask(split["train"], tokenizer, max_length=640)
    eval_ds = tokenize_and_mask(split["test"], tokenizer, max_length=640)
    print(f"Eğitim: {len(train_ds)} | Doğrulama: {len(eval_ds)}")

    print(f"4-bit QLoRA için temel model yükleniyor: {BASE_MODEL}")
    bnb_config = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_compute_dtype=torch.bfloat16,
        bnb_4bit_use_double_quant=True,
    )
    model = AutoModelForCausalLM.from_pretrained(
        BASE_MODEL,
        quantization_config=bnb_config,
        device_map={"": 0},
        use_kernels=False,
    )
    model.use_kernels = False
    model.config.use_cache = False
    model = prepare_model_for_kbit_training(
        model,
        use_gradient_checkpointing=True,
        gradient_checkpointing_kwargs={"use_reentrant": False},
    )
    model.use_kernels = False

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
        output_dir=os.path.join(OUT_ROOT, "checkpoints"),
        num_train_epochs=1,
        per_device_train_batch_size=1,
        per_device_eval_batch_size=1,
        gradient_accumulation_steps=16,
        learning_rate=3e-5,
        lr_scheduler_type="cosine",
        warmup_steps=15,
        bf16=True,
        optim="paged_adamw_8bit",
        logging_steps=10,
        eval_strategy="steps",
        eval_steps=80,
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

    print("Qwen3-4B Türkçe+İngilizce+RAG QLoRA eğitimi başlıyor...")
    trainer.train()

    os.makedirs(OUTPUT_ADAPTER_DIR, exist_ok=True)
    os.makedirs(OUTPUT_MERGED_DIR, exist_ok=True)

    print(f"LoRA adaptörü kaydediliyor: {OUTPUT_ADAPTER_DIR}")
    model.save_pretrained(OUTPUT_ADAPTER_DIR)
    tokenizer.save_pretrained(OUTPUT_ADAPTER_DIR)

    # 4-bit modeli bellekten temizle, sonra tam hassasiyetli (bf16) CPU RAM üzerinde kayıpsız merge yap!
    del trainer, model
    gc.collect()
    torch.cuda.empty_cache()

    print("Kayıpsız (bf16) birleştirme (merge) için temel model CPU RAM'e yükleniyor...")
    base_bf16 = AutoModelForCausalLM.from_pretrained(
        BASE_MODEL,
        dtype=torch.bfloat16,
        device_map="cpu",
        use_kernels=False,
    )
    merged = PeftModel.from_pretrained(base_bf16, OUTPUT_ADAPTER_DIR)
    merged = merged.merge_and_unload()
    merged.config.use_cache = True

    print(f"Birleştirilmiş model kaydediliyor: {OUTPUT_MERGED_DIR}")
    merged.save_pretrained(OUTPUT_MERGED_DIR, safe_serialization=True)
    tokenizer.save_pretrained(OUTPUT_MERGED_DIR)
    print("\n✅ TAMAMLANDI! Yeni modelin hazır:", OUTPUT_MERGED_DIR)


if __name__ == "__main__":
    main()
