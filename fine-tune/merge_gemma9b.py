import gc
import os
import torch
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer

os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"

BASE_MODEL = "ytu-ce-cosmos/Turkish-Gemma-9b-v0.1"
OUT_ROOT = r"C:\Users\Casper\yzo205-gemma9b-tuned"
ADAPTER_DIR = os.path.join(OUT_ROOT, "lora-adapter")
MERGED_DIR = os.path.join(OUT_ROOT, "merged")


def main():
    assert os.path.isdir(ADAPTER_DIR), f"LoRA adaptörü bulunamadı: {ADAPTER_DIR}"
    os.makedirs(MERGED_DIR, exist_ok=True)

    print(f"1/3 Temel model CPU RAM'e yükleniyor (bfloat16): {BASE_MODEL}")
    tokenizer = AutoTokenizer.from_pretrained(BASE_MODEL)
    base_model = AutoModelForCausalLM.from_pretrained(
        BASE_MODEL,
        dtype=torch.bfloat16,
        device_map="cpu",
        low_cpu_mem_usage=True,
        use_kernels=False,
    )

    print(f"2/3 Cerrahi LoRA adaptörü kayıpsız birleştiriliyor: {ADAPTER_DIR}")
    model = PeftModel.from_pretrained(base_model, ADAPTER_DIR)
    merged = model.merge_and_unload()
    merged.config.use_cache = True

    del model, base_model
    gc.collect()

    print(f"3/3 Birleştirilmiş model kaydediliyor: {MERGED_DIR}")
    merged.save_pretrained(MERGED_DIR, safe_serialization=True, max_shard_size="4GB")
    tokenizer.save_pretrained(MERGED_DIR)

    print(f"\n✅ MERGE TAMAMLANDI! Klasör hazır: {MERGED_DIR}")


if __name__ == "__main__":
    main()
