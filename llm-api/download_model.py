import os
from huggingface_hub import hf_hub_download

MODEL_REPO = os.getenv("MODEL_REPO", "yekaragoz/turkish-gemma-9b-yzo205-gguf")
MODEL_FILE = os.getenv("MODEL_FILE", "turkish-gemma-9b-yzo205-Q4_K_M.gguf")
MODEL_DIR = os.getenv("MODEL_DIR", "/app/models")

os.makedirs(MODEL_DIR, exist_ok=True)
print(f"GGUF model indiriliyor: {MODEL_REPO} / {MODEL_FILE}")
path = hf_hub_download(
    repo_id=MODEL_REPO,
    filename=MODEL_FILE,
    local_dir=MODEL_DIR,
)
print(f"Model başarıyla imaj içine paketlendi: {path}")
