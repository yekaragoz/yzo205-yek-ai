import os
import requests
import streamlit as st

API_URL = os.getenv("API_URL", "http://llm-api:8000")

st.set_page_config(page_title="YZO 205 AI Sohbet", page_icon="🤖", layout="centered")
st.title("🤖 Yapay Zeka Sohbet Asistanı")
st.caption("YZO 205 Operasyonel Yapay Zekâ — Docker + AWS EC2 Projesi")

# Yan menü (durum kontrolü ve ayarlar)
with st.sidebar:
    st.header("Ayarlar")
    try:
        health = requests.get(f"{API_URL}/health", timeout=3).json()
        st.success(f"Model bağlı: {health.get('model', 'Bilinmiyor')}")
    except Exception:
        st.warning("Model API henüz hazır değil veya ulaşılamıyor. Birkaç saniye sonra yenileyin.")

    temperature = st.slider("Yaratıcılık (Temperature)", 0.0, 1.2, 0.7, 0.1)
    max_tokens = st.slider("Maksimum Uzunluk (Token)", 64, 512, 256, 32)

    if st.button("Sohbeti Temizle", use_container_width=True):
        st.session_state.messages = []
        st.rerun()

# Sohbet geçmişi
if "messages" not in st.session_state:
    st.session_state.messages = []

for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])

# Kullanıcı mesaj girişi
if prompt := st.chat_input("Mesajınızı yazın..."):
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    with st.chat_message("assistant"):
        with st.spinner("Yanıt hazırlanıyor..."):
            try:
                response = requests.post(
                    f"{API_URL}/chat",
                    json={
                        "messages": st.session_state.messages[-8:],
                        "max_new_tokens": max_tokens,
                        "temperature": temperature,
                    },
                    timeout=180,
                )
                response.raise_for_status()
                reply = response.json()["reply"]
            except Exception as e:
                reply = f"⚠️ Model API'ye bağlanırken hata oluştu: {e}"

            st.markdown(reply)

    st.session_state.messages.append({"role": "assistant", "content": reply})