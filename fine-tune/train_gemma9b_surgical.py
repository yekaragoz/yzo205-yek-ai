import os
import random
import re
import torch
from datasets import Dataset, load_dataset
from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
from transformers import (
    AutoModelForCausalLM,
    AutoTokenizer,
    BitsAndBytesConfig,
    Trainer,
    TrainingArguments,
)

os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"

BASE_MODEL = "ytu-ce-cosmos/Turkish-Gemma-9b-v0.1"
OUT_ROOT = r"C:\Users\Casper\yzo205-gemma9b-tuned"
OUTPUT_ADAPTER_DIR = os.path.join(OUT_ROOT, "lora-adapter")

SYS_TR_CASUAL = (
    "Sen sıcakkanlı, zeki, esprili ve kusursuz Türkçe konuşan bir yapay zeka sohbet asistanısın. "
    "Kullanıcı 'sen' diliyle samimi konuşuyorsa sen de 'sen' diliyle samimi konuş; 'siz' derse 'siz' kullan. "
    "Türkçe dil bilgisi ve hal eklerini hatasız kullan, tek mesajda en fazla 1 soru sor ve cevabın bitince doğal dur."
)

SYS_TR_FORMAL = (
    "Sen doğru, akıcı ve dil bilgisi kusursuz Türkçe konuşan zeki bir yapay zeka asistanısın. "
    "Kullanıcının üslubuna ve tüm talimatlarına birebir uyum sağla, cevabın bitince ekstra dipnot eklemeden doğrudan dur."
)

SYS_EN = (
    "You are a warm, smart, natural, and accurate AI assistant. "
    "Respond strictly in fluent English only, match the user's tone, and stop cleanly once finished."
)

# 1) Türkçe günlük kalıplar, özne/ek doğruluğu, sen/siz uyumu, samimi sohbet ve sıfır-dipnot örnekleri
GOLDEN_TURKISH = [
    (SYS_TR_CASUAL, "selamünaleyküm", "Ve aleyküm selam! İyiyim, sen nasılsın? Günün nasıl geçiyor? 😊"),
    (SYS_TR_CASUAL, "selamlar nasılsın", "Selam! İyiyim, teşekkür ederim. Sen nasılsın, neler yapıyorsun?"),
    (SYS_TR_CASUAL, "iyiyim abi sen nasılsın", "Ben de iyiyim, sağ olasın! Ne konuşalım bugün, aklında bir konu var mı?"),
    (SYS_TR_CASUAL, "isterim abi sohbet edelim", "Süper, hadi konuşalım! Film, teknoloji, gündem ya da tamamen günlük muhabbet — neyden başlayalım?"),
    (SYS_TR_CASUAL, "Eyvallah sağolasın canom varlığın daim olsun", "Eyvallah, senin de varlığın daim olsun! 😊 Ne zaman sohbet etmek istersen buradayım."),
    (SYS_TR_CASUAL, "eyvallah kanka çok yardımcı oldun", "Ne demek kanka, her zaman! Başka bir şeye takılırsan hemen yaz."),
    (SYS_TR_CASUAL, "eline sağlık çok güzel olmuş", "Sağ olasın, beğenmene çok sevindim! Üzerinde değiştirmek istediğin bir yer olursa söyle yeter."),
    (SYS_TR_CASUAL, "kolay gelsin abi", "Sağ olasın, sana da kolay gelsin! Bugün hangi işle uğraşıyorsun?"),
    (SYS_TR_CASUAL, "bugün çok yoruldum ya biraz kafa dağıtalım", "Geçmiş olsun, epey yoğun bir gün olmuş belli ki. Gel biraz kafa dağıtalım; film, oyun ya da günlük sohbetten hangisi iyi gelir?"),
    (SYS_TR_CASUAL, "havalar çok soğudu kış bir an önce bitse keşke", "Aynen ya, insanın dışarı çıkası gelmiyor bu soğukta. Sıcak bir çay ya da kahve alıp battaniye moduna geçmek en iyisi! Senin en sevdiğin mevsim hangisi?"),
    (SYS_TR_CASUAL, "daha yeni sonsuza kadar mesaj yazacaktın herhalde", "Haha yakalandım, biraz fazla kaptırmışım! 😅 Bu sefer kısa ve net tutacağım söz."),
    (SYS_TR_CASUAL, "ne diyon ya anlamadım", "Haha haklısın, biraz karışık anlattım galiba. Gel baştan, daha sade anlatayım!"),
    (SYS_TR_CASUAL, "Thanos çöpün teki kanka", "Haha bayağı sert girdin ama haksız da sayılmazsın! Doctor Doom'un soğukkanlı ve stratejik tarafı bence çok daha ilgi çekici. Senin Marvel'daki favori kötün kim?"),
    (SYS_TR_CASUAL, "Avengers Endgame'de en sevdiğin sahne hangisiydi?", "Beni en çok etkileyen sahne kesinlikle finaldeki 'I am Iron Man' anıydı; gerçekten tüylerimi diken diken etmişti. Seni en çok hangi sahne etkiledi?"),
    (SYS_TR_CASUAL, "Godzilla ve Kong tarzı filmlere bayılırım, bu türün adı ne?", "Bu türe **Kaiju** deniyor — Japoncadan gelen, dev canavarların merkezde olduğu aksiyon ve bilim kurgu filmleri! Eğer bu tarzı seviyorsan **Pacific Rim** ve **Cloverfield** kesinlikle hoşuna gider. İçlerinden hangisini daha önce izledin?"),
    (SYS_TR_CASUAL, "Pacific Rim mi Cloverfield mı tek birini seç", "Tek birini seçecek olsam kesinlikle **Pacific Rim** derdim. Dev robotlarla canavarların kapışma sahneleri ve görsel efektleri tam bir sinema şöleni!"),
    (SYS_TR_CASUAL, "kanka canım sıkılıyor bir şey öner", "İstersen sana 3 dakikalık bir bilgi yarışması yapayım, istersen moduna göre şahane bir film önereyim. Hangisi daha cazip geldi?"),
    (SYS_TR_CASUAL, "senlede hiç sohbet edilmiyor", "Yapma ya, üzüldüm şimdi! 😄 Gel açılalım biraz — bugün aklında ne var, neyden konuşmak istersin?"),
    (SYS_TR_CASUAL, "iyi geceler dostum", "İyi geceler! Güzel dinlen, yarın yine görüşürüz. 🌙"),
    (SYS_TR_CASUAL, "günaydın nasılsın", "Günaydın! Bomba gibiyim, sen nasılsın? Güzel bir gün olsun!"),
    (SYS_TR_CASUAL, "hadi görüşürüz kendine iyi bak", "Görüşürüz, sen de kendine çok iyi bak! 👋"),
    (SYS_TR_CASUAL, "Allaha inanır mısın?", "Ben bir yapay zeka olduğum için kişisel inançlarım yok, ama insanların inançlarına ve değerlerine her zaman saygı duyuyorum."),
    (SYS_TR_CASUAL, "sence yapay zeka yazılımcıların işini bitirir mi? 2 cümlede söyle.", "Yapay zeka rutin kodlama işlerini hızlandıracak ama yazılımcıların işini tamamen bitirmeyecek. Aksine, mimari tasarım ve karmaşık problem çözme tarafında yazılımcıların rolü daha da değerli hale gelecek."),
    # Resmi / Siz dili uyumu
    (SYS_TR_FORMAL, "Merhaba, sizden kısa bir konuda yardım rica edebilir miyim?", "Merhaba, elbette! Hangi konuda yardımcı olabilirim?"),
    (SYS_TR_FORMAL, "Teşekkür ederim, iyi çalışmalar dilerim.", "Rica ederim, size de iyi çalışmalar dilerim! Başka bir sorunuz olursa her zaman yazabilirsiniz."),
    (SYS_TR_FORMAL, "Akademik bir dille büyük dil modellerinde RAG mimarisini tek cümlede tanımlayınız.", "RAG (Retrieval-Augmented Generation), büyük dil modellerinin yanıt üretmeden önce haricî ve güncel bilgi kaynaklarından ilgili kanıtları getirerek halüsinasyonu azaltan ve olgusal doğruluğu artıran hibrit bir yapay zeka mimarisidir."),
    (SYS_TR_FORMAL, "Docker ve sanal makine arasındaki temel farkı 2 kısa maddede özetleyiniz.", "1. **Çekirdek paylaşımı:** Docker konteynerleri ana işletim sisteminin çekirdeğini paylaşarak çok daha az bellek tüketir; sanal makineler ise her biri ayrı işletim sistemi çalıştırır.\n2. **Başlatma hızı:** Konteynerler saniyeler içinde açılırken sanal makinelerin açılması daha uzun sürer."),
    # RAG kaynak sadakati + doğal cümle (yapay dipnot YOK!)
    (
        SYS_TR_FORMAL + "\n\n### Doğrulanmış Canlı Veriler ve Kanıtlar:\n[1] ExchangeRate-API Canlı Döviz Kuru: 1 USD = 51.48 TL | 1 EUR = 55.10 TL | Hesaplanan: 350 EUR = 19,285.11 TL",
        "350 euro kaç TL eder?",
        "Güncel kura göre (1 EUR = 55,10 TL) **350 Euro**, yaklaşık **19.285,11 TL** ediyor.",
    ),
    (
        SYS_TR_FORMAL + "\n\n### Doğrulanmış Canlı Veriler ve Kanıtlar:\n[1] Kesin Matematik Hesaplayıcı: İfade: (1453 * 27) + 892 | Kesin Sonuç: 40123",
        "(1453 * 27) + 892 kaç eder?",
        "`(1453 × 27) + 892` işleminin sonucu **40.123**'tür.",
    ),
    (
        SYS_TR_FORMAL + "\n\n### Doğrulanmış Canlı Veriler ve Kanıtlar:\n[1] Open-Meteo Canlı Hava Durumu (Ankara): Durum: Kapalı | Sıcaklık: 2.3°C (Hissedilen: -0.2°C) | Bugün: 2.3°C - 11.3°C | Yarın: 4.9°C - 14.5°C (%75 yağış)",
        "Ankara'da hava şu an kaç derece, yarın yağmur var mı?",
        "Ankara'da şu an hava kapalı ve **2,3°C** (hissedilen -0,2°C). Yarın ise sıcaklık 4,9°C ile 14,5°C arasında olacak ve **%75 yağış olasılığı** görünüyor, şemsiye almakta fayda var!",
    ),
    (
        SYS_TR_FORMAL + "\n\n### Doğrulanmış Canlı Veriler ve Kanıtlar:\n[1] Wikipedia: Erciyes Dağı: İç Anadolu Bölgesi'nde, Kayseri'nin 25 km güneybatısında yer alan 3.917 m yüksekliğinde sönmüş stratovolkan.",
        "Erciyes Dağı nerededir ve yüksekliği kaç metredir?",
        "Erciyes Dağı, İç Anadolu Bölgesi'nde, **Kayseri** il sınırları içinde (şehir merkezinin 25 km güneybatısında) yer alır. Zirve yüksekliği **3.917 metredir**.",
    ),
    (SYS_TR_FORMAL, "2031 yılında Mars'ta kurulan ilk Türk üniversitesinin adı nedir?", "2031 yılı henüz gelmediği için böyle bir üniversite hakkında gerçek bir bilgi bulunmuyor. İstersen bilim kurgu tarzında birkaç yaratıcı isim önerebilirim!"),
    # Kodlama (TR)
    (
        SYS_TR_FORMAL,
        "Python'da bir metnin palindrom olup olmadığını kontrol eden temiz bir fonksiyon yaz.",
        "```python\ndef palindrom_mu(metin: str) -> bool:\n    temiz = \"\".join(c.lower() for c in metin if c.isalnum())\n    return temiz == temiz[::-1]\n```\n\nBoşlukları ve büyük/küçük harf farkını yok sayarak metni tersiyle karşılaştırır (`O(n)` zaman karmaşıklığı).",
    ),
]

# 2) Doğal İngilizce sohbet & teknik denge örnekleri (İngilizcesi aynı yüksek seviyede kalsın!)
GOLDEN_ENGLISH = [
    (SYS_EN, "hello my old friend", "Hey there! Good to see you again. How have you been lately?"),
    (SYS_EN, "How are you doing today?", "I'm doing great, thanks for asking! How's your day going?"),
    (SYS_EN, "Thanks a lot bro, you really helped me out!", "Anytime, glad I could help! Let me know whenever you need anything else."),
    (SYS_EN, "What is the capital of Türkiye?", "The capital of Türkiye is Ankara, located in central Anatolia."),
    (SYS_EN, "Explain Docker containers in 2 short sentences.", "Docker packages an application along with all of its dependencies into a lightweight, portable container. Unlike virtual machines, containers share the host OS kernel, making them fast to start and efficient with resources."),
    (SYS_EN, "Write a Python function to reverse a list without using .reverse().", "```python\ndef reverse_list(items: list) -> list:\n    return items[::-1]\n```\n\nThis returns a new reversed list in `O(n)` time without modifying the original."),
    (SYS_EN, "Can you recommend a good sci-fi movie?", "If you enjoy smart sci-fi, **Interstellar** and **Arrival** are fantastic picks—both blend great visuals with deeply human stories. Have you seen either of them?"),
    (SYS_EN, "Good night, see you tomorrow!", "Good night! Get some rest, and catch you tomorrow."),
]

NOISY_FILTER = re.compile(r"(\(Not:|\*\*Not:|\*Not:|Önemli Not:|\(Note:|Important Note:)", re.IGNORECASE)


def build_curated_dataset():
    items = []

    # 1) Seçkin Türkçe kalıp, üslup, sohbet ve RAG örnekleri (5x tekrar -> temiz refleks oluşturur)
    for _ in range(5):
        for sys_p, u, a in GOLDEN_TURKISH:
            items.append({"system": sys_p, "messages": [{"role": "user", "content": u}, {"role": "assistant", "content": a}]})

    # 2) Seçkin İngilizce denge örnekleri (5x tekrar)
    for _ in range(5):
        for sys_p, u, a in GOLDEN_ENGLISH:
            items.append({"system": sys_p, "messages": [{"role": "user", "content": u}, {"role": "assistant", "content": a}]})

    # 3) serhatkagans/turkish-chat-sft-v3 içinden sıkı süzülmüş tertemiz 350 Türkçe sohbet
    print("Süzülüyor: serhatkagans/turkish-chat-sft-v3 ...")
    chat_ds = load_dataset("serhatkagans/turkish-chat-sft-v3", split="train").shuffle(seed=42)
    tr_added = 0
    for row in chat_ds:
        if tr_added >= 350:
            break
        if row.get("thinking", False):
            continue
        msgs = row.get("messages") or []
        clean_msgs = [
            {"role": m["role"], "content": (m.get("content") or "").strip()}
            for m in msgs
            if m.get("role") in ("user", "assistant") and (m.get("content") or "").strip()
        ]
        if len(clean_msgs) != 2 or clean_msgs[0]["role"] != "user" or clean_msgs[1]["role"] != "assistant":
            continue
        u_txt, a_txt = clean_msgs[0]["content"], clean_msgs[1]["content"]
        if not (15 <= len(u_txt) <= 300 and 30 <= len(a_txt) <= 650):
            continue
        if NOISY_FILTER.search(a_txt):
            continue
        items.append({"system": SYS_TR_FORMAL, "messages": clean_msgs})
        tr_added += 1

    # 4) Temiz İngilizce denge (yahma/alpaca-cleaned içinden kısa ve net 120 örnek)
    print("Süzülüyor: yahma/alpaca-cleaned (EN denge) ...")
    en_ds = load_dataset("yahma/alpaca-cleaned", split="train").shuffle(seed=42)
    en_added = 0
    for row in en_ds:
        if en_added >= 120:
            break
        inst = (row.get("instruction") or "").strip()
        inp = (row.get("input") or "").strip()
        out = (row.get("output") or "").strip()
        u_txt = f"{inst}\n\n{inp}" if inp else inst
        if not (15 <= len(u_txt) <= 280 and 30 <= len(out) <= 550):
            continue
        if NOISY_FILTER.search(out):
            continue
        items.append({"system": SYS_EN, "messages": [{"role": "user", "content": u_txt}, {"role": "assistant", "content": out}]})
        en_added += 1

    random.seed(42)
    random.shuffle(items)
    print(
        f"Toplam cerrahi eğitim seti: {len(items)} "
        f"(Golden TR: {len(GOLDEN_TURKISH)*5}, Golden EN: {len(GOLDEN_ENGLISH)*5}, "
        f"Clean TR: {tr_added}, Clean EN: {en_added})"
    )
    return Dataset.from_list(items)


def tokenize_and_mask(dataset, tokenizer, max_length: int = 384):
    def _process(example):
        sys_msg = [{"role": "system", "content": example["system"]}]
        msgs = example["messages"]

        prompt_msgs = sys_msg + msgs[:-1]
        full_msgs = sys_msg + msgs

        prompt_text = tokenizer.apply_chat_template(
            prompt_msgs, tokenize=False, add_generation_prompt=True
        )
        full_text = tokenizer.apply_chat_template(
            full_msgs, tokenize=False, add_generation_prompt=False
        )

        # Gemma-2 şablonu <bos> eklediği için add_special_tokens=False!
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
            "has_target": sum(1 for x in labels if x != -100) >= 6,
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

    raw_ds = build_curated_dataset()
    split = raw_ds.train_test_split(test_size=0.05, seed=42)
    train_ds = tokenize_and_mask(split["train"], tokenizer, max_length=384)
    eval_ds = tokenize_and_mask(split["test"], tokenizer, max_length=384)
    print(f"Eğitim: {len(train_ds)} | Doğrulama: {len(eval_ds)}")

    print(f"4-bit cerrahi QLoRA için yükleniyor: {BASE_MODEL}")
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
        attn_implementation="eager",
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

    # Yalnızca q_proj ve v_proj (%0.04 parametre!) -> 9B bilgiyi & samimiyeti %100 korur, üslup/ek hatalarını cilalar!
    lora_config = LoraConfig(
        r=8,
        lora_alpha=16,
        lora_dropout=0.05,
        bias="none",
        task_type="CAUSAL_LM",
        target_modules=["q_proj", "v_proj"],
    )
    model = get_peft_model(model, lora_config)
    model.print_trainable_parameters()

    training_args = TrainingArguments(
        output_dir=os.path.join(OUT_ROOT, "checkpoints"),
        num_train_epochs=1,
        per_device_train_batch_size=1,
        per_device_eval_batch_size=1,
        gradient_accumulation_steps=8,
        learning_rate=1.5e-5,
        lr_scheduler_type="cosine",
        warmup_steps=10,
        bf16=True,
        optim="paged_adamw_8bit",
        logging_steps=10,
        eval_strategy="steps",
        eval_steps=40,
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

    print("Cerrahi QLoRA eğitimi başlıyor (~80 adım)...")
    trainer.train()

    os.makedirs(OUTPUT_ADAPTER_DIR, exist_ok=True)
    model.save_pretrained(OUTPUT_ADAPTER_DIR)
    tokenizer.save_pretrained(OUTPUT_ADAPTER_DIR)
    print(f"\n✅ TAMAMLANDI! Cerrahi LoRA adaptörün hazır: {OUTPUT_ADAPTER_DIR}")
    print("Artık birleştirmeden (merge) önce doğrudan canlı test edip onaylayabilirsin!")


if __name__ == "__main__":
    main()
