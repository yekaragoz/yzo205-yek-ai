/* ==================== DURUM & YEREL HAFIZA ==================== */
const STORAGE_KEY = "aeromind_yzo205_chats_v1";
const SEARCH_HISTORY_KEY = "yekai_search_history_v1";

const state = {
  chats: [],
  activeChatId: null,
  searchQuery: "",
  searchHistory: [],
  thinkingLevel: localStorage.getItem("aeromind_thinking_level") || "medium",
  streams: {}, // chatId -> arka planda devam edebilen bağımsız akış nesnesi
  docText: "",
  docName: "",
  currentAudio: null,
  currentAudioBtn: null,
  mediaRecorder: null,
  speechRec: null,
  recordedChunks: [],
};

function isChatStreaming(chatId = state.activeChatId) {
  return Boolean(chatId && state.streams[chatId]);
}

const $ = (id) => document.getElementById(id);

const YEK_LOGO_SVG = `
  <svg class="yek-svg" viewBox="0 0 64 64" xmlns="http://www.w3.org/2000/svg" aria-label="YEK AI Karagöz Amblemi">
    <rect x="2" y="2" width="60" height="60" rx="16" fill="url(#kgBg)" />
    <circle cx="32" cy="32" r="27" fill="none" stroke="url(#kgRing)" stroke-width="2.1" />
    <circle cx="32" cy="32" r="23.5" fill="none" stroke="rgba(34,211,238,0.25)" stroke-width="0.9" stroke-dasharray="3 3" />
    <path d="M15.5 25 C16.5 13, 33 8.5, 48.5 15 C45 20.5, 34.5 23.5, 15.5 25 Z" fill="url(#kgCrimson)" />
    <path d="M17 23.8 C24 16.5, 38 14.5, 50 18.5 C44 23.5, 31 25.5, 17 23.8 Z" fill="url(#kgGold)" />
    <path d="M21.5 16.2 C29 11.8, 39.5 11.8, 46.8 15.6" fill="none" stroke="#22d3ee" stroke-width="2" stroke-linecap="round" />
    <polygon points="48.5,12.5 51,15 48.5,17.5 46,15" fill="#fde047" />
    <path d="M19 26.5 L42.5 25 C46.5 27.5, 49 32.5, 45.2 36.2 C47.5 39, 44 44.5, 36.5 46 C27.5 47.5, 20.5 42.5, 19 34.5 Z" fill="url(#kgFace)" />
    <path d="M27.5 30.2 C31 27.2, 39 27.2, 42.2 30.8" fill="none" stroke="#090d16" stroke-width="2.2" stroke-linecap="round" />
    <circle cx="35" cy="33.2" r="5.3" fill="#090d16" />
    <circle cx="35" cy="33.2" r="3" fill="none" stroke="#22d3ee" stroke-width="1.35" />
    <circle cx="36.6" cy="31.5" r="1.45" fill="#fde047" />
    <circle cx="33.2" cy="34.8" r="0.7" fill="#ffffff" />
    <path d="M21.5 40.5 C23.5 51.5, 36.5 55.5, 47.5 46.5 C41.5 48.2, 33 47.5, 27 41.5 Z" fill="url(#kgBeard)" stroke="url(#kgRing)" stroke-width="1.15" />
  </svg>
`;

const THINKING_META = {
  low: { label: "⚡ Düşük", cls: "low" },
  medium: { label: "⚖️ Orta", cls: "medium" },
  high: { label: "🧠 Yüksek", cls: "high" },
};

function setThinkingLevel(level) {
  if (!THINKING_META[level]) level = "medium";
  state.thinkingLevel = level;
  localStorage.setItem("aeromind_thinking_level", level);
  const sel = $("thinkingSelect");
  if (sel && sel.value !== level) {
    sel.value = level;
  }
}

const thinkingSelEl = $("thinkingSelect");
if (thinkingSelEl) {
  thinkingSelEl.addEventListener("change", () => setThinkingLevel(thinkingSelEl.value));
}
setThinkingLevel(state.thinkingLevel);

function showToast(msg, ms = 3600) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(el._timer);
  el._timer = setTimeout(() => el.classList.add("hidden"), ms);
}

/* ==================== TEMA & NAVİGASYON ==================== */
function syncThemeToggleLabel(theme) {
  const btn = $("themeToggleBtn");
  if (!btn) return;
  btn.textContent = theme === "dark" ? "☀️ Aydınlık Moda Geç" : "🌙 Koyu Moda Geç";
}

function initTheme() {
  const saved = localStorage.getItem("aeromind_theme") || "dark";
  document.documentElement.setAttribute("data-theme", saved);
  syncThemeToggleLabel(saved);

  const savedAccent = localStorage.getItem("yekai_accent") || "indigo";
  setAccentPalette(savedAccent);

  const savedBright = parseInt(localStorage.getItem("yekai_brightness") || "100", 10);
  applyBrightness(isNaN(savedBright) ? 100 : savedBright);
}

function applyBrightness(val) {
  const clamped = Math.max(55, Math.min(100, Number(val) || 100));
  const slider = $("brightnessSlider");
  const label = $("brightnessVal");
  const overlay = $("dimOverlay");
  if (slider) slider.value = String(clamped);
  if (label) label.textContent = `${clamped}%`;
  if (overlay) overlay.style.opacity = ((100 - clamped) / 100).toFixed(2);
  localStorage.setItem("yekai_brightness", String(clamped));
}

$("brightnessSlider")?.addEventListener("input", (e) => {
  applyBrightness(e.target.value);
});

function setAccentPalette(name) {
  const valid = ["indigo", "gold", "emerald", "violet"];
  if (!valid.includes(name)) name = "indigo";
  if (name === "indigo") document.documentElement.removeAttribute("data-accent");
  else document.documentElement.setAttribute("data-accent", name);
  localStorage.setItem("yekai_accent", name);
  document.querySelectorAll("#accentSwatches .swatch-dot").forEach((d) => {
    d.classList.toggle("active", d.dataset.accent === name);
  });
}

document.querySelectorAll("#accentSwatches .swatch-dot").forEach((dot) => {
  dot.addEventListener("click", () => setAccentPalette(dot.dataset.accent));
});

// YEK AI Hakkında & Mimari Modalı
function openAboutModal() {
  $("aboutModal")?.classList.remove("hidden");
}
function closeAboutModal() {
  $("aboutModal")?.classList.add("hidden");
}
$("aboutBtn")?.addEventListener("click", openAboutModal);
$("closeAboutBtn")?.addEventListener("click", closeAboutModal);
$("aboutModal")?.addEventListener("click", (e) => {
  if (e.target === $("aboutModal")) closeAboutModal();
});

// Görünüm (Tema / Renk / Parlaklık) Popover
const appearanceBtn = $("appearanceBtn");
const appearancePopover = $("appearancePopover");
function setAppearanceOpen(open) {
  if (!appearancePopover || !appearanceBtn) return;
  appearancePopover.classList.toggle("hidden", !open);
  appearanceBtn.classList.toggle("active", open);
  appearanceBtn.setAttribute("aria-expanded", open ? "true" : "false");
}
appearanceBtn?.addEventListener("click", (e) => {
  e.stopPropagation();
  setAppearanceOpen(appearancePopover?.classList.contains("hidden"));
});

// Hızlı Prompt Şablonları Popover
const tplPopover = $("templatesPopover");
$("templatesBtn")?.addEventListener("click", (e) => {
  e.stopPropagation();
  tplPopover?.classList.toggle("hidden");
});
$("closeTemplatesBtn")?.addEventListener("click", () => tplPopover?.classList.add("hidden"));
document.querySelectorAll(".tpl-item").forEach((btn) => {
  btn.addEventListener("click", () => {
    const raw = (btn.dataset.tpl || "").replace(/\\n/g, "\n");
    const inp = $("promptInput");
    inp.value = raw;
    inp.dispatchEvent(new Event("input"));
    tplPopover?.classList.add("hidden");
    inp.focus();
  });
});
document.addEventListener("click", (e) => {
  if (tplPopover && !tplPopover.classList.contains("hidden")) {
    if (!tplPopover.contains(e.target) && e.target !== $("templatesBtn")) {
      tplPopover.classList.add("hidden");
    }
  }
  if (appearancePopover && !appearancePopover.classList.contains("hidden")) {
    if (!appearancePopover.contains(e.target) && !appearanceBtn?.contains(e.target)) {
      setAppearanceOpen(false);
    }
  }
});

// Sohbeti Markdown (.md) olarak dışa aktar
$("exportChatBtn")?.addEventListener("click", () => {
  const chat = getActiveChat();
  if (!chat || !chat.messages.length) {
    showToast("⚠️ Dışa aktarılacak mesaj bulunamadı.");
    return;
  }
  const nowStr = new Date().toISOString().slice(0, 10);
  const lines = [`# YEK AI Sohbet Kaydı — ${chat.title}`, `_Tarih: ${nowStr}_`, ""];
  chat.messages.forEach((m) => {
    const speaker = m.role === "user" ? "👤 Kullanıcı" : "⚡ YEK AI";
    lines.push(`### ${speaker}`);
    lines.push(m.content || "");
    lines.push("");
  });
  const blob = new Blob([lines.join("\n")], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.download = `YEK_AI_sohbet_${nowStr}.md`;
  a.href = url;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  showToast("📥 Sohbet Markdown (.md) olarak indirildi!");
});

$("themeToggleBtn").addEventListener("click", () => {
  const cur = document.documentElement.getAttribute("data-theme");
  const next = cur === "dark" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  localStorage.setItem("aeromind_theme", next);
  syncThemeToggleLabel(next);
});

const appShellEl = document.querySelector(".app-shell");

function isMobileView() {
  return window.innerWidth <= 920;
}

function setSidebarOpen(open) {
  if (isMobileView()) {
    $("sidebar").classList.toggle("open", open);
    $("sidebarBackdrop").classList.toggle("open", open);
  } else {
    appShellEl?.classList.toggle("sidebar-collapsed", !open);
    localStorage.setItem("yekai_sidebar_open", open ? "1" : "0");
  }
}

function initSidebar() {
  if (isMobileView()) {
    $("sidebar").classList.remove("open");
    $("sidebarBackdrop").classList.remove("open");
  } else {
    // Gemini tarzı: ilk açılışta kapalı (ferah tam ekran), YEK logosuna basınca kayarak açılır!
    const savedOpen = localStorage.getItem("yekai_sidebar_open") === "1";
    appShellEl?.classList.toggle("sidebar-collapsed", !savedOpen);
  }
}

function closeMobileSidebar() {
  if (isMobileView()) {
    $("sidebar").classList.remove("open");
    $("sidebarBackdrop").classList.remove("open");
  }
}

$("openSidebarBtn")?.addEventListener("click", () => setSidebarOpen(true));
$("sidebarLogoBtn")?.addEventListener("click", () => setSidebarOpen(false));
$("closeSidebarBtn")?.addEventListener("click", () => setSidebarOpen(false));
$("sidebarBackdrop")?.addEventListener("click", () => setSidebarOpen(false));
initSidebar();

document.querySelectorAll(".nav-tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    const view = btn.dataset.view;
    document.querySelectorAll(".nav-tab").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    $("viewChat").classList.toggle("active", view === "chat");
    $("viewStudio").classList.toggle("active", view === "studio");
    $("activeViewTitle").textContent =
      view === "chat" ? "YEK AI Sohbet" : "Fotoğraf & Video Stüdyosu";
    $("clearChatBtn").classList.toggle("hidden", view !== "chat");
    $("exportChatBtn")?.classList.toggle("hidden", view !== "chat");
    closeMobileSidebar();
  });
});

$("modeSelect").addEventListener("change", () => {
  const labels = { normal: "Normal", academic: "Akademik", coder: "Kodlama", concise: "Kısa & Net" };
  $("activeModePill").textContent = labels[$("modeSelect").value] || "Normal";
});

/* ==================== SİSTEM SAĞLIK KONTROLÜ ==================== */
async function checkHealth() {
  try {
    const res = await fetch("/api/health");
    const data = await res.json();
    const ok = data.llm && data.llm.status === "ok";
    $("statusDot").className = "status-dot " + (ok ? "ok" : "err");
    $("statusText").textContent = ok ? "Sistem Çevrimiçi" : "Model Yükleniyor / Bekliyor";
    $("statusModel").textContent = (data.llm && data.llm.model) || "LLM API bağlanıyor...";
  } catch {
    $("statusDot").className = "status-dot err";
    $("statusText").textContent = "Sunucu Erişilemiyor";
    $("statusModel").textContent = "Bağlantı kontrol ediliyor...";
  }
}
checkHealth();
setInterval(checkHealth, 15000);

/* ==================== GÜVENLİ MARKDOWN RENDERER ==================== */
function escapeHtml(str) {
  return (str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderMarkdown(md) {
  let text = escapeHtml(md || "");

  // Kod bloklarını geçici yer tutuculara al (dil etiketi + tek tıkla kopyala)
  const codeBlocks = [];
  text = text.replace(/```([\w#+-]*)[ \t]*\n([\s\S]*?)```/g, (_, lang, code) => {
    const idx = codeBlocks.length;
    const langLabel = (lang || "kod").trim().toLowerCase();
    codeBlocks.push(
      `<pre><div class="code-block-header"><span class="code-lang-tag">${langLabel}</span><button type="button" class="code-copy-btn" onclick="copyCodeBlock(this)">Kopyala</button></div><code>${code.trimEnd()}</code></pre>`
    );
    return `@@CODEBLOCK_${idx}@@`;
  });

  // Satır içi kod
  text = text.replace(/`([^`\n]+)`/g, "<code>$1</code>");
  // Başlıklar
  text = text.replace(/^###\s+(.+)$/gm, "<h3>$1</h3>");
  text = text.replace(/^##\s+(.+)$/gm, "<h2>$1</h2>");
  text = text.replace(/^#\s+(.+)$/gm, "<h1>$1</h1>");
  // Kalın & italik
  text = text.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  text = text.replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
  // Linkler
  text = text.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');

  // Listeler, tablolar ve paragraflar
  const lines = text.split("\n");
  let out = [];
  let inUl = false;
  let inOl = false;

  const closeLists = () => {
    if (inUl) { out.push("</ul>"); inUl = false; }
    if (inOl) { out.push("</ol>"); inOl = false; }
  };

  for (let i = 0; i < lines.length; i++) {
    const trimmed = lines[i].trim();

    // Markdown Tablo Algılama (| Başlık | ... | + |---|---|)
    if (
      trimmed.startsWith("|") &&
      trimmed.endsWith("|") &&
      i + 1 < lines.length &&
      /^\|[\s:|-]+\|$/.test(lines[i + 1].trim())
    ) {
      closeLists();
      const headers = trimmed
        .slice(1, -1)
        .split("|")
        .map((c) => `<th>${c.trim()}</th>`)
        .join("");
      const bodyRows = [];
      i += 2;
      while (i < lines.length && lines[i].trim().startsWith("|") && lines[i].trim().endsWith("|")) {
        const cells = lines[i]
          .trim()
          .slice(1, -1)
          .split("|")
          .map((c) => `<td>${c.trim()}</td>`)
          .join("");
        bodyRows.push(`<tr>${cells}</tr>`);
        i++;
      }
      i--;
      out.push(
        `<div class="md-table-wrap"><table class="md-table"><thead><tr>${headers}</tr></thead><tbody>${bodyRows.join("")}</tbody></table></div>`
      );
      continue;
    }

    if (/^@@CODEBLOCK_\d+@@$/.test(trimmed)) {
      closeLists();
      out.push(trimmed);
    } else if (/^[-*•]\s+/.test(trimmed)) {
      if (inOl) { out.push("</ol>"); inOl = false; }
      if (!inUl) { out.push("<ul>"); inUl = true; }
      out.push(`<li>${trimmed.replace(/^[-*•]\s+/, "")}</li>`);
    } else if (/^\d+\.\s+/.test(trimmed)) {
      if (inUl) { out.push("</ul>"); inUl = false; }
      if (!inOl) { out.push("<ol>"); inOl = true; }
      out.push(`<li>${trimmed.replace(/^\d+\.\s+/, "")}</li>`);
    } else if (/^<h[1-3]>/.test(trimmed)) {
      closeLists();
      out.push(trimmed);
    } else if (trimmed === "") {
      closeLists();
    } else {
      closeLists();
      out.push(`<p>${trimmed}</p>`);
    }
  }
  closeLists();

  let html = out.join("\n");
  codeBlocks.forEach((blk, idx) => {
    html = html.replace(`@@CODEBLOCK_${idx}@@`, blk);
  });
  return html;
}

window.copyCodeBlock = function (btn) {
  const codeEl = btn.closest("pre")?.querySelector("code") || btn.nextElementSibling;
  const code = codeEl ? codeEl.innerText : "";
  copyTextSafe(code)
    .then(() => {
      btn.textContent = "Kopyalandı ✓";
      btn.classList.add("copied");
      clearTimeout(btn._copyTimer);
      btn._copyTimer = setTimeout(() => {
        btn.textContent = "Kopyala";
        btn.classList.remove("copied");
      }, 1500);
    })
    .catch(() => showToast("⚠️ Panoya kopyalanamadı."));
};

/* ==================== SOHBET YÖNETİMİ (SQLITE SUNUCU + YEREL ÖNBELLEK) ==================== */
function _saveLocalChatsCache() {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(state.chats.slice(0, 25)));
  } catch {}
}

function _readLocalChatsCache() {
  try {
    const arr = JSON.parse(localStorage.getItem(STORAGE_KEY) || "[]");
    return Array.isArray(arr) ? arr : [];
  } catch {
    return [];
  }
}

function _serializeChatForServer(chat) {
  return {
    id: chat.id,
    title: chat.title || "Yeni Sohbet",
    messages: (chat.messages || []).map((m) => ({
      role: m.role,
      content: m.content || "",
      elapsed: m.elapsed || null,
      feedback: m.feedback || null,
    })),
    updated_at: chat.updated_at || Date.now() / 1000,
  };
}

function syncChatToServer(chat) {
  if (!chat || !chat.id) return;
  const hasMsgs = Array.isArray(chat.messages) && chat.messages.length > 0;
  if (!hasMsgs && !chat._savedToServer) return;
  chat.updated_at = Date.now() / 1000;
  chat._savedToServer = true;
  fetch(`/api/chats/${encodeURIComponent(chat.id)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(_serializeChatForServer(chat)),
    keepalive: true,
  }).catch(() => {});
}

function deleteChatOnServer(chatId) {
  if (!chatId) return;
  fetch(`/api/chats/${encodeURIComponent(chatId)}`, {
    method: "DELETE",
    keepalive: true,
  }).catch(() => {});
}

function saveChats(targetChat = null) {
  const chatToSync = targetChat || getActiveChat();
  if (chatToSync && chatToSync.id) {
    // Güncellenen sohbeti listenin en üstüne taşı
    const idx = state.chats.findIndex((c) => c.id === chatToSync.id);
    if (idx > 0 && Array.isArray(chatToSync.messages) && chatToSync.messages.length > 0) {
      state.chats.splice(idx, 1);
      state.chats.unshift(chatToSync);
    }
    syncChatToServer(chatToSync);
  }
  _saveLocalChatsCache();
}

async function loadChats(preferredActiveId = null) {
  const localCache = _readLocalChatsCache();
  let serverChats = null;

  try {
    const res = await fetch("/api/chats", { cache: "no-store" });
    if (res.ok) {
      const data = await res.json();
      if (Array.isArray(data.chats)) {
        serverChats = data.chats;
      }
    }
  } catch {}

  if (serverChats !== null) {
    // Sunucu DB'de henüz olmayan eski yerel sohbetler varsa tek seferlik otomatik aktar (veri kaybı sıfır!)
    const serverIds = new Set(serverChats.map((c) => c.id));
    const missingLocal = localCache.filter(
      (c) => c && c.id && !serverIds.has(c.id) && Array.isArray(c.messages) && c.messages.length > 0
    );
    if (missingLocal.length) {
      try {
        const impRes = await fetch("/api/chats/import", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ chats: missingLocal.map(_serializeChatForServer) }),
        });
        if (impRes.ok) {
          const impData = await impRes.json();
          if (Array.isArray(impData.chats)) serverChats = impData.chats;
        }
      } catch {}
    }

    state.chats = serverChats.map((c) => ({ ...c, _savedToServer: true }));
    _saveLocalChatsCache();
  } else {
    // Sunucu geçici erişilemezse yerel önbellekten aç
    state.chats = localCache;
  }

  if (!state.chats.length) {
    createNewChat(false);
    return;
  }

  if (preferredActiveId && state.chats.some((c) => c.id === preferredActiveId)) {
    state.activeChatId = preferredActiveId;
  } else {
    state.activeChatId = state.chats[0].id;
  }
  renderHistoryList();
  renderActiveChat();
}

async function refreshChatsFromServer() {
  // Akış devam ediyorsa veya kullanıcı mesaj düzenliyorsa DOM'u kesme
  if (Object.keys(state.streams).length > 0 || document.querySelector(".inline-edit-box")) return;
  try {
    const res = await fetch("/api/chats", { cache: "no-store" });
    if (!res.ok) return;
    const data = await res.json();
    if (!Array.isArray(data.chats)) return;
    const incoming = data.chats.map((c) => ({ ...c, _savedToServer: true }));
    // Yerel boş taslak sohbet aktifse ve sunucuda yoksa koru
    const cur = getActiveChat();
    const keepEmptyDraft = cur && !cur._savedToServer && (!cur.messages || !cur.messages.length);
    const prevSnap = JSON.stringify(
      state.chats.filter((c) => c._savedToServer).map((c) => [c.id, c.title, (c.messages || []).length, c.updated_at || 0])
    );
    const nextSnap = JSON.stringify(
      incoming.map((c) => [c.id, c.title, (c.messages || []).length, c.updated_at || 0])
    );
    if (prevSnap === nextSnap) return;

    state.chats = keepEmptyDraft ? [cur, ...incoming] : incoming;
    if (!state.chats.some((c) => c.id === state.activeChatId)) {
      state.activeChatId = state.chats[0]?.id || null;
    }
    if (!state.chats.length) {
      createNewChat(false);
      return;
    }
    _saveLocalChatsCache();
    renderHistoryList();
    renderActiveChat();
  } catch {}
}

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") {
    refreshChatsFromServer();
  }
});

function getActiveChat() {
  return state.chats.find((c) => c.id === state.activeChatId);
}

function createNewChat(focus = true) {
  const chat = {
    id: "c_" + Date.now(),
    title: "Yeni Sohbet",
    messages: [],
    _savedToServer: false,
  };
  state.chats.unshift(chat);
  state.activeChatId = chat.id;
  if (state.searchQuery) {
    setChatSearchQuery("", false);
  }
  _saveLocalChatsCache();
  renderHistoryList();
  renderActiveChat();
  if (focus) $("promptInput").focus();
}

/* ==================== SOHBET ARAMA & ARAMA GEÇMİŞİ ==================== */
function normalizeSearchTR(str) {
  return String(str || "").toLocaleLowerCase("tr-TR");
}

function loadSearchHistory() {
  try {
    const parsed = JSON.parse(localStorage.getItem(SEARCH_HISTORY_KEY) || "[]");
    state.searchHistory = Array.isArray(parsed)
      ? parsed.filter((x) => typeof x === "string" && x.trim().length >= 2).slice(0, 8)
      : [];
  } catch {
    state.searchHistory = [];
  }
  renderSearchHistory();
}

function saveSearchHistory() {
  try {
    localStorage.setItem(SEARCH_HISTORY_KEY, JSON.stringify(state.searchHistory.slice(0, 8)));
  } catch {}
}

function addSearchHistory(term) {
  const clean = String(term || "").trim();
  if (clean.length < 2) return;
  const norm = normalizeSearchTR(clean);
  state.searchHistory = [
    clean,
    ...state.searchHistory.filter((item) => normalizeSearchTR(item) !== norm),
  ].slice(0, 8);
  saveSearchHistory();
  renderSearchHistory();
}

function removeSearchHistory(term) {
  const norm = normalizeSearchTR(term);
  state.searchHistory = state.searchHistory.filter((item) => normalizeSearchTR(item) !== norm);
  saveSearchHistory();
  renderSearchHistory();
}

function clearSearchHistory() {
  state.searchHistory = [];
  saveSearchHistory();
  renderSearchHistory();
}

function renderSearchHistory() {
  const box = $("searchHistoryBox");
  const chips = $("searchHistoryChips");
  if (!box || !chips) return;
  if (!state.searchHistory.length) {
    box.classList.add("hidden");
    chips.innerHTML = "";
    return;
  }
  box.classList.remove("hidden");
  chips.innerHTML = "";
  state.searchHistory.forEach((term) => {
    const chip = document.createElement("span");
    chip.className = "search-chip";
    chip.innerHTML = `
      <span class="search-chip-text" title="${escapeHtml(term)}">${escapeHtml(term)}</span>
      <button type="button" class="search-chip-del" title="Bu aramayı sil">×</button>
    `;
    chip.querySelector(".search-chip-text").addEventListener("click", () => {
      setChatSearchQuery(term, false);
      $("chatSearchInput")?.focus();
    });
    chip.querySelector(".search-chip-del").addEventListener("click", (e) => {
      e.stopPropagation();
      removeSearchHistory(term);
    });
    chips.appendChild(chip);
  });
}

function findNormMatchIndex(normChars, qChars, fromIdx = 0) {
  if (!qChars.length) return -1;
  const max = normChars.length - qChars.length;
  for (let i = fromIdx; i <= max; i++) {
    let ok = true;
    for (let j = 0; j < qChars.length; j++) {
      if (normChars[i + j] !== qChars[j]) {
        ok = false;
        break;
      }
    }
    if (ok) return i;
  }
  return -1;
}

function highlightMatchHtml(text, query) {
  const raw = String(text || "");
  const qNorm = normalizeSearchTR(String(query || "").trim());
  if (!qNorm) return escapeHtml(raw);
  const chars = Array.from(raw);
  const normChars = chars.map((ch) => normalizeSearchTR(ch));
  const qChars = Array.from(qNorm);
  let out = "";
  let pos = 0;
  while (pos < chars.length) {
    const hit = findNormMatchIndex(normChars, qChars, pos);
    if (hit === -1) {
      out += escapeHtml(chars.slice(pos).join(""));
      break;
    }
    if (hit > pos) {
      out += escapeHtml(chars.slice(pos, hit).join(""));
    }
    out += `<mark class="search-hit">${escapeHtml(chars.slice(hit, hit + qChars.length).join(""))}</mark>`;
    pos = hit + qChars.length;
  }
  return out;
}

function buildSearchSnippet(content, query) {
  const flat = String(content || "").replace(/\s+/g, " ").trim();
  const qNorm = normalizeSearchTR(String(query || "").trim());
  if (!flat || !qNorm) return "";
  const chars = Array.from(flat);
  const normChars = chars.map((ch) => normalizeSearchTR(ch));
  const qChars = Array.from(qNorm);
  const idx = findNormMatchIndex(normChars, qChars, 0);
  if (idx === -1) return "";
  const start = Math.max(0, idx - 18);
  const end = Math.min(chars.length, idx + qChars.length + 44);
  const slice = (start > 0 ? "…" : "") + chars.slice(start, end).join("") + (end < chars.length ? "…" : "");
  return highlightMatchHtml(slice, query);
}

function setChatSearchQuery(val, recordHistory = false) {
  state.searchQuery = String(val || "");
  const inp = $("chatSearchInput");
  const clr = $("clearChatSearchBtn");
  if (inp && inp.value !== state.searchQuery) inp.value = state.searchQuery;
  if (clr) clr.classList.toggle("hidden", !state.searchQuery.trim());
  if (recordHistory) addSearchHistory(state.searchQuery);
  renderHistoryList();
}

function jumpToChatMessage(msgIndex) {
  if (typeof msgIndex !== "number" || msgIndex < 0) return;
  const target = document.querySelector(`#messagesContainer .msg-row[data-msg-index="${msgIndex}"]`);
  if (!target) return;
  target.scrollIntoView({ behavior: "smooth", block: "center" });
  target.classList.remove("msg-search-flash");
  void target.offsetWidth;
  target.classList.add("msg-search-flash");
  setTimeout(() => target.classList.remove("msg-search-flash"), 1900);
}

function renderHistoryList() {
  const list = $("chatHistoryList");
  const countEl = $("chatSearchCount");
  if (!list) return;
  list.innerHTML = "";

  const qRaw = state.searchQuery.trim();
  const qNorm = normalizeSearchTR(qRaw);

  const matchedItems = [];
  state.chats.forEach((c) => {
    if (!qNorm) {
      matchedItems.push({ chat: c, matchMsgIdx: -1, snippetHtml: "" });
      return;
    }
    const titleHit = normalizeSearchTR(c.title).includes(qNorm);
    let matchMsgIdx = -1;
    let snippetHtml = "";
    const msgs = Array.isArray(c.messages) ? c.messages : [];
    for (let i = msgs.length - 1; i >= 0; i--) {
      if (normalizeSearchTR(msgs[i].content).includes(qNorm)) {
        matchMsgIdx = i;
        snippetHtml = buildSearchSnippet(msgs[i].content, qRaw);
        break;
      }
    }
    if (titleHit || matchMsgIdx !== -1) {
      matchedItems.push({ chat: c, matchMsgIdx, snippetHtml });
    }
  });

  if (countEl) {
    if (qNorm) {
      countEl.textContent = `${matchedItems.length} / ${state.chats.length}`;
      countEl.classList.remove("hidden");
    } else {
      countEl.classList.add("hidden");
    }
  }

  if (qNorm && !matchedItems.length) {
    list.innerHTML = `<div class="history-empty">“${escapeHtml(qRaw)}” ile eşleşen sohbet bulunamadı.</div>`;
    return;
  }

  matchedItems.forEach(({ chat: c, matchMsgIdx, snippetHtml }) => {
    const running = Boolean(state.streams[c.id]);
    const row = document.createElement("div");
    row.className = "history-item" + (c.id === state.activeChatId ? " active" : "");
    const titleHtml = qNorm ? highlightMatchHtml(c.title, qRaw) : escapeHtml(c.title);
    row.innerHTML = `
      <div class="history-item-main">
        <span class="history-item-title">${running ? '<span class="hist-live-dot" title="Yanıt üretiliyor..."></span>' : "💬 "}${titleHtml}</span>
        ${snippetHtml ? `<span class="history-item-snippet">${snippetHtml}</span>` : ""}
      </div>
      <button class="history-del" title="Sil">✕</button>
    `;
    row.querySelector(".history-item-main").addEventListener("click", () => {
      if (qRaw.length >= 2) addSearchHistory(qRaw);
      state.activeChatId = c.id;
      const chatTabBtn = document.querySelector('.nav-tab[data-view="chat"]');
      if (chatTabBtn && !chatTabBtn.classList.contains("active")) {
        chatTabBtn.click();
      }
      renderHistoryList();
      renderActiveChat();
      if (matchMsgIdx >= 0) {
        requestAnimationFrame(() => jumpToChatMessage(matchMsgIdx));
      }
      closeMobileSidebar();
    });
    row.querySelector(".history-del").addEventListener("click", (e) => {
      e.stopPropagation();
      stopGeneration(c.id);
      deleteChatOnServer(c.id);
      state.chats = state.chats.filter((x) => x.id !== c.id);
      if (!state.chats.length) createNewChat(false);
      else if (state.activeChatId === c.id) state.activeChatId = state.chats[0].id;
      _saveLocalChatsCache();
      renderHistoryList();
      renderActiveChat();
    });
    list.appendChild(row);
  });
}

$("chatSearchInput")?.addEventListener("input", (e) => {
  setChatSearchQuery(e.target.value, false);
});
$("chatSearchInput")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    addSearchHistory(state.searchQuery);
  } else if (e.key === "Escape") {
    e.preventDefault();
    setChatSearchQuery("", false);
    e.target.blur();
  }
});
$("clearChatSearchBtn")?.addEventListener("click", () => {
  setChatSearchQuery("", false);
  $("chatSearchInput")?.focus();
});
$("clearSearchHistoryBtn")?.addEventListener("click", () => {
  clearSearchHistory();
  showToast("🧹 Arama geçmişi temizlendi.");
});

function renderActiveChat() {
  // Arka planda çalışan diğer sohbetlerin eski DOM bağlarını temizle (akışları KESMEDEN!)
  Object.values(state.streams).forEach((job) => {
    if (job.rafId) {
      cancelAnimationFrame(job.rafId);
      job.rafId = null;
    }
    job.dom = null;
  });

  const container = $("messagesContainer");
  const chat = getActiveChat();
  container.innerHTML = "";

  const activeJob = chat ? state.streams[chat.id] : null;
  if (!chat || (!chat.messages.length && !activeJob)) {
    container.appendChild(buildWelcomeEl());
    syncSendButton();
    updateScrollBottomBtn();
    return;
  }

  chat.messages.forEach((m, idx) => {
    appendMessageDOM(
      m.role,
      m.content,
      m.sources || [],
      m.tools_used || [],
      m.elapsed || null,
      false,
      "",
      0,
      idx,
      m.feedback || null
    );
  });

  if (activeJob) {
    attachStreamDOM(activeJob);
  }
  syncSendButton();
  scrollToBottom();
}

function buildWelcomeEl() {
  const div = document.createElement("div");
  div.id = "welcomeScreen";
  div.className = "welcome-screen";
  div.innerHTML = `
    <div class="welcome-orb karagoz-hero-emblem" aria-label="YEK AI Karagöz Logosu">${YEK_LOGO_SVG}</div>
    <div class="welcome-brand-lockup">
      <div class="welcome-brand-name">YEK <span>AI</span></div>
      <div class="welcome-brand-tag">MODERN GELENEK • YAPAY ZEKÂ</div>
    </div>
    <h2>Merhaba! Ben YEK AI, nasıl yardımcı olabilirim?</h2>
    <p class="welcome-desc">
      Cerrahi fine-tune edilmiş <strong>Turkish-Gemma 9B</strong>, çoklu arama motorlu
      <strong>Canlı Araştırma (RAG v5)</strong>, anlık araçlar, PDF/Link okuyucu ve
      <strong>sesli sohbet (STT + TTS)</strong> emrinde.
    </p>
    <div class="starter-grid">
      <button class="starter-card" data-prompt="Bugünkü en önemli güncel haberleri kısa maddelerle özetle.">
        <span class="starter-icon">📰</span>
        <div><strong>Güncel haberleri özetle</strong><span>Bugünün öne çıkan gündem başlıkları</span></div>
      </button>
      <button class="starter-card" data-prompt="Bir PDF veya metni nasıl analiz edebilirim? Örnek bir özetleme yaklaşımı anlat.">
        <span class="starter-icon">📄</span>
        <div><strong>PDF veya metin analiz et</strong><span>Belge özetleme ve kritik bilgi çıkarma</span></div>
      </button>
      <button class="starter-card" data-prompt="Python'da boş liste geldiğinde oluşan ZeroDivisionError hatasını nasıl güvenli şekilde çözerim? Kısa bir örnek kod yaz.">
        <span class="starter-icon">🛠️</span>
        <div><strong>Kod hatası çöz</strong><span>Hata ayıklama ve temiz çözüm örneği</span></div>
      </button>
      <button class="starter-card" data-prompt="Şu cümleyi doğal ve akıcı İngilizceye çevir: Yapay zekâ teknolojileri günlük işlerimizi hızla kolaylaştırıyor.">
        <span class="starter-icon">🌐</span>
        <div><strong>Hızlı çeviri yap</strong><span>Doğal Türkçe ↔ İngilizce anında çeviri</span></div>
      </button>
    </div>
  `;
  div.querySelectorAll(".starter-card").forEach((card) => {
    card.addEventListener("click", () => {
      $("promptInput").value = card.dataset.prompt;
      sendMessage();
    });
  });
  return div;
}

function updateScrollBottomBtn() {
  const c = $("messagesContainer");
  const btn = $("scrollBottomBtn");
  if (!c || !btn) return;
  const dist = c.scrollHeight - c.scrollTop - c.clientHeight;
  btn.classList.toggle("visible", dist > 120);
}

function scrollToBottom(smooth = false) {
  const c = $("messagesContainer");
  if (!c) return;
  if (smooth) {
    c.scrollTo({ top: c.scrollHeight, behavior: "smooth" });
  } else {
    c.scrollTop = c.scrollHeight;
  }
  updateScrollBottomBtn();
}

$("messagesContainer")?.addEventListener("scroll", updateScrollBottomBtn, { passive: true });
$("scrollBottomBtn")?.addEventListener("click", () => scrollToBottom(true));

function appendMessageDOM(
  role,
  content,
  sources = [],
  toolsUsed = [],
  elapsed = null,
  streaming = false,
  thought = "",
  thoughtSec = 0,
  msgIndex = -1,
  feedback = null
) {
  const welcome = $("welcomeScreen");
  if (welcome) welcome.remove();

  const row = document.createElement("div");
  row.className = `msg-row ${role === "user" ? "user" : "bot"}`;
  row.dataset.msgIndex = String(msgIndex);

  if (role === "user") {
    row.innerHTML = `
      <div class="user-msg-col">
        <div class="bubble">
          <div class="user-text">${escapeHtml(content).replace(/\n/g, "<br>")}</div>
        </div>
        <div class="user-msg-actions">
          <button type="button" class="msg-act-btn edit-msg-btn" title="Mesajı Düzenle">✏️ Düzenle</button>
          <button type="button" class="msg-act-btn translate-btn" title="Başka Dile Çevir">🌐 Çevir</button>
          <button type="button" class="msg-act-btn user-copy-btn" title="Mesajı Kopyala">📋 Kopyala</button>
        </div>
        <div class="translation-box hidden"></div>
      </div>
      <div class="avatar user" title="Sen" aria-label="Kullanıcı"><span>YE</span></div>
    `;
    wireTranslateButton(row, content);
    wireUserEditButton(row, content, msgIndex);
    wireUserCopyButton(row, content);
  } else {
    row.innerHTML = `
      <div class="avatar bot" title="YEK AI">${YEK_LOGO_SVG}</div>
      <div class="bubble">
        <div class="rag-status ${streaming ? "" : "hidden"}"></div>
        <div class="md-body ${streaming ? "typing-cursor hidden" : ""}"></div>
        <div class="translation-box hidden"></div>
        <div class="msg-actions ${streaming ? "hidden" : ""}">
          <button class="msg-act-btn copy-btn" title="Yanıtı Kopyala">📋 Kopyala</button>
          <button class="msg-act-btn fb-btn like-btn ${feedback === "up" ? "liked" : ""}" title="Beğen">👍</button>
          <button class="msg-act-btn fb-btn dislike-btn ${feedback === "down" ? "disliked" : ""}" title="Beğenme">👎</button>
          <span class="act-sep"></span>
          <button class="msg-act-btn tts-btn" title="Sesli Dinle">🔊 Dinle</button>
          <button class="msg-act-btn translate-btn" title="Başka Dile Çevir">🌐 Çevir</button>
          <button class="msg-act-btn regen-btn" title="Yeniden Üret">🔄 Yeniden</button>
          <span class="msg-time">${elapsed ? `⏱️ ${elapsed} sn` : ""}</span>
        </div>
      </div>
    `;

    const mdEl = row.querySelector(".md-body");
    const ragEl = row.querySelector(".rag-status");

    if (streaming) {
      const initStage = $("ragToggle")?.checked || state.docText ? "searching" : "generating";
      renderThinkingStatus(ragEl, initStage);
    } else {
      mdEl.innerHTML = renderMarkdown(content);
      wireBotActionButtons(row, content, msgIndex);
    }
  }

  $("messagesContainer").appendChild(row);
  scrollToBottom();
  return row;
}

function renderThinkingStatus(ragEl, stage = "generating") {
  if (!ragEl) return;
  const label = stage === "searching" ? "🔍 Kaynaklar taranıyor" : "🧠 Cevap hazırlanıyor";
  ragEl.innerHTML = `
    <span class="thinking-dot"></span>
    <span class="thinking-label">${label}<span class="thinking-dots"></span></span>
  `;
  ragEl.classList.remove("hidden");
}

const TRANSLATE_LANG_OPTIONS = [
  ["en", "🇬🇧 İngilizce"],
  ["tr", "🇹🇷 Türkçe"],
  ["de", "🇩🇪 Almanca"],
  ["fr", "🇫🇷 Fransızca"],
  ["es", "🇪🇸 İspanyolca"],
  ["ru", "🇷🇺 Rusça"],
  ["ar", "🇸🇦 Arapça"],
  ["ja", "🇯🇵 Japonca"],
];

function guessDefaultTranslateTarget(text) {
  if (/[çğıöşüÇĞİÖŞÜ]/.test(text || "")) return "en";
  const enHits = ((text || "").match(/\b(the|is|are|and|of|to|in|that|this|with|for|you|hello|hi|maybe|friend|correct|reply|thank|thanks)\b/gi) || []).length;
  const trHits = ((text || "").match(/\b(ve|bir|bu|icin|ile|olan|merhaba|selam|evet|hayir|nasil|kanka|abi|tamam|cok)\b/gi) || []).length;
  return enHits > trHits ? "tr" : "en";
}

function wireTranslateButton(row, rawText) {
  const trBtn = row.querySelector(".translate-btn");
  const trBox = row.querySelector(".translation-box");
  if (!trBtn || !trBox) return;

  const cache = {};
  let currentLang = guessDefaultTranslateTarget(rawText);

  async function runTranslate(langCode) {
    currentLang = langCode;
    trBox.classList.remove("hidden");
    trBtn.classList.add("active");

    const optsHtml = TRANSLATE_LANG_OPTIONS.map(
      ([code, label]) => `<option value="${code}" ${code === langCode ? "selected" : ""}>${label}</option>`
    ).join("");

    trBox.innerHTML = `
      <div class="translation-head">
        <span class="translation-title">
          🌐 Çeviri:
          <select class="tr-lang-select">${optsHtml}</select>
        </span>
        <span class="tr-head-actions">
          <button class="tr-mini-btn tr-tts-btn" title="Çeviriyi Sesli Dinle">🔊</button>
          <button class="tr-mini-btn tr-copy-btn" title="Çeviriyi Kopyala">📋</button>
          <button class="tr-mini-btn tr-close-btn" title="Gizle">✕</button>
        </span>
      </div>
      <div class="translation-body">⏳ Çevriliyor...</div>
    `;

    const sel = trBox.querySelector(".tr-lang-select");
    const bodyEl = trBox.querySelector(".translation-body");
    const ttsEl = trBox.querySelector(".tr-tts-btn");
    const copyEl = trBox.querySelector(".tr-copy-btn");
    const closeEl = trBox.querySelector(".tr-close-btn");

    sel.onchange = () => runTranslate(sel.value);
    closeEl.onclick = () => {
      trBox.classList.add("hidden");
      trBtn.classList.remove("active");
    };

    try {
      let translated = cache[langCode];
      if (!translated) {
        const res = await fetch("/api/translate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text: rawText, target_lang: langCode }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Çeviri hatası");
        translated = data.translated || "";
        cache[langCode] = translated;
      }

      bodyEl.innerHTML = renderMarkdown(translated);
      copyEl.onclick = () => {
        copyTextSafe(translated)
          .then(() => {
            copyEl.textContent = "✓";
            clearTimeout(copyEl._copyTimer);
            copyEl._copyTimer = setTimeout(() => (copyEl.textContent = "📋"), 1500);
          })
          .catch(() => showToast("⚠️ Panoya kopyalanamadı."));
      };
      ttsEl.onclick = () => playTTS(translated, ttsEl, langCode);
    } catch (err) {
      bodyEl.innerHTML = `<span style="color:#f87171;">⚠️ ${escapeHtml(err.message)}</span>`;
    }
  }

  trBtn.onclick = () => {
    if (!trBox.classList.contains("hidden")) {
      trBox.classList.add("hidden");
      trBtn.classList.remove("active");
    } else {
      runTranslate(currentLang);
    }
  };
}

function _fallbackExecCopy(text) {
  return new Promise((resolve, reject) => {
    const ta = document.createElement("textarea");
    ta.value = String(text ?? "");
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.top = "-9999px";
    ta.style.left = "-9999px";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    try {
      ta.focus();
      ta.select();
      ta.setSelectionRange(0, ta.value.length);
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      if (ok) resolve();
      else reject(new Error("execCommand copy failed"));
    } catch (err) {
      if (ta.parentNode) document.body.removeChild(ta);
      reject(err);
    }
  });
}

function copyTextSafe(text) {
  const payload = String(text ?? "");
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(payload).catch(() => _fallbackExecCopy(payload));
  }
  return _fallbackExecCopy(payload);
}

function wireUserCopyButton(row, rawText) {
  const copyBtn = row.querySelector(".user-copy-btn");
  if (!copyBtn) return;
  copyBtn.onclick = () => {
    copyTextSafe(rawText)
      .then(() => {
        copyBtn.textContent = "Kopyalandı ✓";
        clearTimeout(copyBtn._timer);
        copyBtn._timer = setTimeout(() => {
          copyBtn.textContent = "📋 Kopyala";
        }, 1500);
      })
      .catch(() => showToast("⚠️ Panoya kopyalanamadı."));
  };
}

function wireUserEditButton(row, originalText, msgIndex) {
  const editBtn = row.querySelector(".edit-msg-btn");
  if (!editBtn) return;

  editBtn.onclick = () => {
    if (isChatStreaming()) {
      showToast("⏳ Önce bu sohbetteki devam eden yanıtı durdur veya bitmesini bekle.");
      return;
    }
    const textEl = row.querySelector(".user-text");
    const actsEl = row.querySelector(".user-msg-actions");
    if (!textEl || row.querySelector(".inline-edit-box")) return;

    const origHtml = textEl.innerHTML;
    actsEl.classList.add("hidden");
    textEl.innerHTML = `
      <div class="inline-edit-box">
        <textarea class="inline-edit-area"></textarea>
        <div class="inline-edit-actions">
          <button type="button" class="msg-act-btn cancel-edit-btn">İptal</button>
          <button type="button" class="msg-act-btn save-edit-btn">✓ Gönder</button>
        </div>
      </div>
    `;
    const area = textEl.querySelector(".inline-edit-area");
    area.value = originalText;
    area.focus();
    area.setSelectionRange(area.value.length, area.value.length);

    textEl.querySelector(".cancel-edit-btn").onclick = () => {
      textEl.innerHTML = origHtml;
      actsEl.classList.remove("hidden");
    };
    textEl.querySelector(".save-edit-btn").onclick = () => {
      const updated = area.value.trim();
      if (!updated) return;
      const chat = getActiveChat();
      if (!chat) return;
      const idx = msgIndex >= 0 ? msgIndex : chat.messages.length - 1;
      chat.messages = chat.messages.slice(0, idx);
      chat.messages.push({ role: "user", content: updated });
      if (idx === 0) {
        chat.title = updated.slice(0, 36) + (updated.length > 36 ? "…" : "");
        renderHistoryList();
      }
      saveChats(chat);
      renderActiveChat();
      streamAssistantReply(chat);
    };
  };
}

function wireBotActionButtons(row, rawText, msgIndex = -1) {
  const ttsBtn = row.querySelector(".tts-btn");
  const copyBtn = row.querySelector(".copy-btn");
  const regenBtn = row.querySelector(".regen-btn");
  const likeBtn = row.querySelector(".like-btn");
  const dislikeBtn = row.querySelector(".dislike-btn");

  copyBtn.onclick = () => {
    const chat = getActiveChat();
    const storedText =
      chat && msgIndex >= 0 && chat.messages[msgIndex] && typeof chat.messages[msgIndex].content === "string"
        ? chat.messages[msgIndex].content
        : "";
    const domText = row.querySelector(".md-body")?.innerText || "";
    const textToCopy = storedText || rawText || domText;
    copyTextSafe(textToCopy)
      .then(() => {
        copyBtn.textContent = "Kopyalandı ✓";
        clearTimeout(copyBtn._copyTimer);
        copyBtn._copyTimer = setTimeout(() => (copyBtn.textContent = "📋 Kopyala"), 1500);
      })
      .catch(() => showToast("⚠️ Panoya kopyalanamadı."));
  };

  function setFeedback(val) {
    const chat = getActiveChat();
    const targetMsg = chat && msgIndex >= 0 && chat.messages[msgIndex] ? chat.messages[msgIndex] : null;
    const nextVal = targetMsg && targetMsg.feedback === val ? null : val;
    if (targetMsg) {
      targetMsg.feedback = nextVal;
      saveChats(chat);
    }
    likeBtn?.classList.toggle("liked", nextVal === "up");
    dislikeBtn?.classList.toggle("disliked", nextVal === "down");
    if (nextVal === "up") showToast("👍 Geri bildirimin için teşekkürler!", 1800);
    else if (nextVal === "down") showToast("👎 Geri bildirimin kaydedildi.", 1800);
  }

  if (likeBtn) likeBtn.onclick = () => setFeedback("up");
  if (dislikeBtn) dislikeBtn.onclick = () => setFeedback("down");

  ttsBtn.onclick = () => playTTS(rawText, ttsBtn, "auto");
  wireTranslateButton(row, rawText);

  if (regenBtn) {
    regenBtn.onclick = () => {
      if (isChatStreaming()) return;
      const chat = getActiveChat();
      if (!chat || !chat.messages.length) return;
      const idx = msgIndex >= 0 ? msgIndex : chat.messages.length - 1;
      if (idx <= 0) return;
      chat.messages = chat.messages.slice(0, idx);
      saveChats(chat);
      renderActiveChat();
      streamAssistantReply(chat);
    };
  }
}

/* ==================== CANLI AKIŞLI MESAJ GÖNDERME & ARKA PLAN AKIŞI ==================== */
function setSendButtonMode(stopping) {
  const btn = $("sendBtn");
  if (!btn) return;
  if (stopping) {
    btn.classList.add("stopping");
    btn.innerHTML = "■";
    btn.title = "Bu Sohbetteki Cevabı Durdur (Esc)";
    btn.disabled = false;
  } else {
    btn.classList.remove("stopping");
    btn.innerHTML = "➤";
    btn.title = "Gönder";
    btn.disabled = false;
  }
}

function syncSendButton() {
  setSendButtonMode(isChatStreaming(state.activeChatId));
}

function stopGeneration(chatId = state.activeChatId) {
  const job = chatId ? state.streams[chatId] : null;
  if (!job) return;
  if (job.controller) job.controller.abort();
  if (job.reader) {
    try {
      job.reader.cancel().catch(() => {});
    } catch {}
  }
}

function attachStreamDOM(job) {
  const botRow = appendMessageDOM("assistant", "", [], [], null, true, "", 0, job.botMsgIdx);
  const mdEl = botRow.querySelector(".md-body");
  const ragEl = botRow.querySelector(".rag-status");
  const actEl = botRow.querySelector(".msg-actions");
  const timeEl = botRow.querySelector(".msg-time");
  job.dom = { row: botRow, mdEl, ragEl, actEl, timeEl };

  if (job.fullReply) {
    ragEl.innerHTML = "";
    ragEl.classList.add("hidden");
    mdEl.classList.remove("hidden");
    job.displayedLen = job.fullReply.length;
    mdEl.innerHTML = renderMarkdown(job.fullReply);
  } else {
    renderThinkingStatus(ragEl, job.statusStage || "generating");
  }
  scrollToBottom();
}

function startSmoothRenderForJob(job) {
  // Yapay daktilo gecikmesi yok: gelen her token bir sonraki animasyon karesinde (<=16ms) anında ve tek seferde aktif mesaja basılır
  if (!job.dom || job.rafId) return;
  job.rafId = requestAnimationFrame(() => {
    job.rafId = null;
    if (!job.dom || job.controller.signal.aborted) return;
    if (job.displayedLen === job.fullReply.length) return;
    job.displayedLen = job.fullReply.length;
    job.dom.mdEl.innerHTML = renderMarkdown(job.fullReply);
    scrollToBottom();
  });
}

async function sendMessage() {
  if (isChatStreaming()) {
    stopGeneration();
    return;
  }
  const input = $("promptInput");
  const text = input.value.trim();
  if (!text) return;

  const chat = getActiveChat();
  if (!chat) return;

  input.value = "";
  input.style.height = "auto";
  tplPopover?.classList.add("hidden");

  if (!chat.messages.length) {
    chat.title = text.slice(0, 36) + (text.length > 36 ? "…" : "");
    renderHistoryList();
  }

  chat.messages.push({ role: "user", content: text });
  saveChats(chat);
  appendMessageDOM("user", text, [], [], null, false, "", 0, chat.messages.length - 1);
  streamAssistantReply(chat);
}

async function streamAssistantReply(chat) {
  if (!chat || state.streams[chat.id]) return;

  const chatId = chat.id;
  const controller = new AbortController();
  const job = {
    chatId,
    controller,
    reader: null,
    botMsgIdx: chat.messages.length,
    statusStage: $("ragToggle")?.checked || state.docText ? "searching" : "generating",
    fullReply: "",
    fullThought: "",
    thoughtSec: 0,
    thoughtDone: false,
    displayedLen: 0,
    rafId: null,
    sources: [],
    toolsUsed: [],
    thinkingMeta: null,
    elapsed: null,
    dom: null,
  };
  state.streams[chatId] = job;
  renderHistoryList();

  if (state.activeChatId === chatId) {
    attachStreamDOM(job);
    syncSendButton();
  }

  try {
    const payload = {
      messages: chat.messages.slice(-9).map((m) => ({ role: m.role, content: m.content })),
      use_rag: $("ragToggle").checked,
      mode: $("modeSelect").value,
      thinking_level: state.thinkingLevel,
      doc_text: state.docText,
      doc_name: state.docName,
    };

    const res = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: controller.signal,
    });

    if (!res.ok || !res.body) {
      throw new Error(`HTTP ${res.status}`);
    }

    const reader = res.body.getReader();
    job.reader = reader;
    const decoder = new TextDecoder("utf-8");
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done || controller.signal.aborted) break;
      buffer += decoder.decode(value, { stream: true });

      const events = buffer.split("\n\n");
      buffer = events.pop() || "";

      for (const rawEv of events) {
        let evName = "message";
        let dataStr = "";
        for (const line of rawEv.split("\n")) {
          if (line.startsWith("event:")) evName = line.slice(6).trim();
          else if (line.startsWith("data:")) dataStr += line.slice(5).trim();
        }
        if (!dataStr) continue;
        let data;
        try {
          data = JSON.parse(dataStr);
        } catch {
          continue;
        }

        if (evName === "meta" || evName === "thought" || evName === "thought_done") {
          if (evName === "meta" && data.stage) {
            job.statusStage = data.stage;
          } else if (evName !== "meta") {
            job.statusStage = "generating";
          }
          if (job.dom && !job.fullReply) {
            renderThinkingStatus(job.dom.ragEl, job.statusStage);
          }
        } else if (evName === "token") {
          job.fullReply += data.text || "";
          if (job.dom) {
            job.dom.ragEl.innerHTML = "";
            job.dom.ragEl.classList.add("hidden");
            job.dom.mdEl.classList.remove("hidden");
            startSmoothRenderForJob(job);
          } else {
            job.displayedLen = job.fullReply.length;
          }
        } else if (evName === "done") {
          if (data.reply) job.fullReply = data.reply;
          job.elapsed = data.total_s || null;
        } else if (evName === "error") {
          throw new Error(data.detail || "Bilinmeyen akış hatası");
        }
      }
    }

    if (controller.signal.aborted) {
      const abortErr = new Error("Aborted");
      abortErr.name = "AbortError";
      throw abortErr;
    }

    if (job.rafId) {
      cancelAnimationFrame(job.rafId);
      job.rafId = null;
    }

    const chatStillExists = state.chats.some((c) => c.id === chatId);
    if (chatStillExists) {
      chat.messages.push({
        role: "assistant",
        content: job.fullReply || "Yanıt alınamadı.",
        thought: job.fullThought,
        thought_s: job.thoughtSec,
        sources: job.sources,
        tools_used: job.toolsUsed,
        elapsed: job.elapsed,
      });
      saveChats(chat);
    }

    if (job.dom && state.activeChatId === chatId) {
      job.dom.ragEl.innerHTML = "";
      job.dom.ragEl.classList.add("hidden");
      job.dom.mdEl.classList.remove("hidden");
      job.dom.mdEl.classList.remove("typing-cursor");
      job.dom.mdEl.innerHTML = renderMarkdown(job.fullReply || "Yanıt alınamadı.");
      if (job.elapsed) job.dom.timeEl.textContent = `⏱️ ${job.elapsed} sn`;
      job.dom.actEl.classList.remove("hidden");
      wireBotActionButtons(job.dom.row, job.fullReply, job.botMsgIdx);

      if ($("autoTtsToggle").checked && job.fullReply) {
        playTTS(job.fullReply, job.dom.row.querySelector(".tts-btn"));
      }
    } else if (chatStillExists) {
      showToast(`✅ "${chat.title}" sohbetinin yanıtı hazır!`, 3500);
    }
  } catch (err) {
    if (job.rafId) {
      cancelAnimationFrame(job.rafId);
      job.rafId = null;
    }
    const isAbort = err.name === "AbortError" || controller.signal.aborted;
    const chatStillExists = state.chats.some((c) => c.id === chatId);

    if (isAbort) {
      const partial = (job.displayedLen > 0 ? job.fullReply.slice(0, job.displayedLen) : job.fullReply).trim();
      if (partial && chatStillExists) {
        chat.messages.push({
          role: "assistant",
          content: partial,
          sources: job.sources,
          tools_used: job.toolsUsed,
          elapsed: null,
        });
        saveChats(chat);
      }
      if (job.dom && state.activeChatId === chatId) {
        job.dom.ragEl.innerHTML = "";
        job.dom.ragEl.classList.add("hidden");
        job.dom.mdEl.classList.remove("hidden");
        job.dom.mdEl.classList.remove("typing-cursor");
        if (partial) {
          job.dom.mdEl.innerHTML = renderMarkdown(partial) + `<div class="stopped-note">⏹️ Yanıt durduruldu</div>`;
          job.dom.actEl.classList.remove("hidden");
          wireBotActionButtons(job.dom.row, partial, job.botMsgIdx);
        } else {
          job.dom.mdEl.innerHTML = `<div class="stopped-note">⏹️ Yanıt kullanıcı tarafından durduruldu.</div>`;
        }
        showToast("⏹️ Yanıt durduruldu.", 2200);
      }
    } else if (job.dom && state.activeChatId === chatId) {
      job.dom.ragEl.innerHTML = "";
      job.dom.ragEl.classList.add("hidden");
      job.dom.mdEl.classList.remove("hidden");
      job.dom.mdEl.classList.remove("typing-cursor");
      const rawMsg = String(err?.message || "Bilinmeyen hata");
      const isNetErr = /failed to fetch|networkerror|load failed|http 502|http 504|network/i.test(rawMsg);
      const friendly = isNetErr
        ? "Sunucuya bağlanılamadı veya yanıt akışı sırasında bağlantı kesildi. Model yeniden yükleniyor olabilir."
        : rawMsg;
      job.dom.mdEl.innerHTML =
        `<p style="color:#f87171;margin-bottom:8px;">⚠️ ${escapeHtml(friendly)}</p>` +
        `<button type="button" class="act-btn retry-stream-btn">🔄 Yeniden Dene</button>`;
      const retryBtn = job.dom.mdEl.querySelector(".retry-stream-btn");
      if (retryBtn) {
        retryBtn.onclick = () => {
          if (isChatStreaming(chatId)) return;
          job.dom.row?.remove();
          streamAssistantReply(chat);
        };
      }
    }
  } finally {
    delete state.streams[chatId];
    renderHistoryList();
    syncSendButton();
    if (state.activeChatId === chatId) scrollToBottom();
  }
}

$("sendBtn").addEventListener("click", () => {
  if (isChatStreaming()) stopGeneration();
  else sendMessage();
});
$("promptInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    if (!isChatStreaming()) sendMessage();
  }
});
document.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    setSidebarOpen(true);
    setTimeout(() => {
      const inp = $("chatSearchInput");
      if (inp) {
        inp.focus();
        inp.select();
      }
    }, 60);
    return;
  }
  if (e.key === "Escape") {
    if (appearancePopover && !appearancePopover.classList.contains("hidden")) {
      setAppearanceOpen(false);
      return;
    }
    if (!$("aboutModal")?.classList.contains("hidden")) {
      closeAboutModal();
      return;
    }
    if (tplPopover && !tplPopover.classList.contains("hidden")) {
      tplPopover.classList.add("hidden");
      return;
    }
    if (isChatStreaming()) {
      stopGeneration();
    }
  }
});
$("promptInput").addEventListener("input", () => {
  const el = $("promptInput");
  el.style.height = "auto";
  el.style.height = Math.min(el.scrollHeight, 150) + "px";
});

// Yeni sohbet açarken eski sohbetteki motor KESİLMEZ, arka planda çalışmaya devam eder!
$("newChatBtn").addEventListener("click", () => {
  createNewChat(true);
});
$("clearChatBtn").addEventListener("click", () => {
  stopGeneration(state.activeChatId);
  const chat = getActiveChat();
  if (!chat) return;
  chat.messages = [];
  chat.title = "Yeni Sohbet";
  saveChats(chat);
  renderHistoryList();
  renderActiveChat();
});

/* ==================== PDF / TXT BELGE YÜKLEME ==================== */
$("uploadDocBtn").addEventListener("click", () => $("docFileInput").click());
$("docFileInput").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  e.target.value = "";
  if (!file) return;

  showToast(`📄 "${file.name}" okunuyor...`);
  const fd = new FormData();
  fd.append("file", file);
  try {
    const res = await fetch("/api/extract-doc", { method: "POST", body: fd });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Belge okunamadı");
    state.docText = data.text;
    state.docName = data.filename;
    $("docBannerText").textContent = `📄 Aktif Belge: ${data.filename} (${data.pages} sayfa • ${data.chars} karakter)`;
    $("docBanner").classList.remove("hidden");
    showToast("✅ Belge yüklendi! Artık belge hakkında soru sorabilirsin.");
  } catch (err) {
    showToast("❌ " + err.message, 4500);
  }
});

$("removeDocBtn").addEventListener("click", () => {
  state.docText = "";
  state.docName = "";
  $("docBanner").classList.add("hidden");
});

/* ==================== BONUS +10: SESLİ OKUMA (TTS) ==================== */
function stopCurrentAudio() {
  if (state.currentAudio) {
    state.currentAudio.pause();
    state.currentAudio = null;
  }
  if (state.currentAudioBtn) {
    state.currentAudioBtn.textContent = state.currentAudioBtn.dataset.origLabel || "🔊 Sesli Dinle";
    state.currentAudioBtn.classList.remove("playing");
    state.currentAudioBtn = null;
  }
}

async function playTTS(text, btn, lang = "auto") {
  if (state.currentAudioBtn === btn && state.currentAudio) {
    stopCurrentAudio();
    return;
  }
  stopCurrentAudio();

  if (!btn.dataset.origLabel) btn.dataset.origLabel = btn.textContent;
  const isMini = btn.classList.contains("tr-mini-btn");
  btn.textContent = isMini ? "⏳" : "⏳ Ses hazırlanıyor...";
  btn.classList.add("playing");
  try {
    const res = await fetch("/api/tts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, voice: $("voiceSelect").value, lang }),
    });
    if (!res.ok) throw new Error("Ses üretilemedi");
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const audio = new Audio(url);
    state.currentAudio = audio;
    state.currentAudioBtn = btn;
    btn.textContent = isMini ? "⏹️" : "⏹️ Durdur";

    audio.onended = () => {
      URL.revokeObjectURL(url);
      stopCurrentAudio();
    };
    audio.onerror = () => {
      URL.revokeObjectURL(url);
      stopCurrentAudio();
    };
    await audio.play();
  } catch (err) {
    stopCurrentAudio();
    showToast("❌ Sesli okuma hatası: " + err.message);
  }
}

/* ==================== BONUS +10: SESLİ SORU SORMA (STT) ==================== */
function getActiveSttLang() {
  const v = $("voiceSelect")?.value || "auto";
  return v.startsWith("en") ? "en" : "tr";
}

async function transcribeBlob(blob, filename = "voice.webm") {
  $("sttBanner").classList.remove("hidden");
  $("sttBannerText").textContent = "🧠 Ses yazıya çevriliyor (Whisper)...";

  const sttLang = getActiveSttLang();
  const fd = new FormData();
  fd.append("audio", blob, filename);
  fd.append("language", sttLang);

  try {
    const res = await fetch("/api/stt", { method: "POST", body: fd });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "STT hatası");
    if (!data.text) {
      showToast("⚠️ Ses içinde anlaşılır konuşma bulunamadı. Mikrofona yakın ve net konuşup tekrar dene.");
      return;
    }
    $("promptInput").value = data.text;
    $("promptInput").dispatchEvent(new Event("input"));
    showToast(`🎙️ Algılandı (${(data.language || sttLang).toUpperCase()}): "${data.text.slice(0, 60)}"`);
    // Otomatik gönder
    sendMessage();
  } catch (err) {
    showToast("❌ Ses çözülemedi: " + err.message, 4500);
  } finally {
    $("sttBanner").classList.add("hidden");
  }
}

async function startServerMediaRecorderStt() {
  try {
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
    state.recordedChunks = [];

    const preferredTypes = [
      "audio/webm;codecs=opus",
      "audio/webm",
      "audio/ogg;codecs=opus",
      "audio/mp4",
    ];
    let chosenMime = "";
    if (typeof MediaRecorder !== "undefined" && typeof MediaRecorder.isTypeSupported === "function") {
      chosenMime = preferredTypes.find((t) => MediaRecorder.isTypeSupported(t)) || "";
    }
    const mr = chosenMime ? new MediaRecorder(stream, { mimeType: chosenMime }) : new MediaRecorder(stream);
    state.mediaRecorder = mr;

    let audioCtx = null;
    let meterTimer = null;
    let peakRms = 0;
    const recStartMs = Date.now();
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (AC) {
        audioCtx = new AC();
        const srcNode = audioCtx.createMediaStreamSource(stream);
        const analyser = audioCtx.createAnalyser();
        analyser.fftSize = 512;
        srcNode.connect(analyser);
        const dataArr = new Uint8Array(analyser.fftSize);
        meterTimer = setInterval(() => {
          analyser.getByteTimeDomainData(dataArr);
          let sumSq = 0;
          for (let i = 0; i < dataArr.length; i++) {
            const v = (dataArr[i] - 128) / 128;
            sumSq += v * v;
          }
          const rms = Math.sqrt(sumSq / dataArr.length);
          if (rms > peakRms) peakRms = rms;
          const sec = Math.floor((Date.now() - recStartMs) / 1000);
          const bars = rms > 0.08 ? "🔊" : rms > 0.02 ? "🔉" : "🔈";
          $("sttBannerText").textContent = `${bars} Kayıt (${sec} sn) — Bitirmek için tekrar ⏹️ bas.`;
        }, 250);
      }
    } catch {}

    mr.ondataavailable = (ev) => {
      if (ev.data && ev.data.size > 0) state.recordedChunks.push(ev.data);
    };
    mr.onstop = () => {
      if (meterTimer) clearInterval(meterTimer);
      if (audioCtx) {
        try { audioCtx.close(); } catch {}
      }
      stream.getTracks().forEach((t) => t.stop());
      state.mediaRecorder = null;
      const elapsedMs = Date.now() - recStartMs;
      const finalType = mr.mimeType || chosenMime || "audio/webm";
      const ext = finalType.includes("mp4") ? "m4a" : finalType.includes("ogg") ? "ogg" : "webm";
      const blob = new Blob(state.recordedChunks, { type: finalType });
      if (elapsedMs < 500 || blob.size < 800) {
        $("sttBanner").classList.add("hidden");
        showToast("⚠️ Kayıt çok kısa (0.5 sn altı). Biraz daha uzun konuşup ⏹️ bas.", 4200);
        return;
      }
      if (audioCtx && peakRms < 0.005) {
        $("sttBanner").classList.add("hidden");
        showToast("⚠️ Mikrofondan ses algılanmadı — tarayıcı üst çubuğundan doğru mikrofonu kontrol et.", 5200);
        return;
      }
      transcribeBlob(blob, `mic_recording.${ext}`);
    };

    mr.start(250);
    $("micBtn").classList.add("recording");
    $("micBtn").textContent = "⏹️";
    $("sttBanner").classList.remove("hidden");
    $("sttBannerText").textContent = "🎙️ Kayıt (0 sn) — Konuş, bitirmek için tekrar ⏹️ bas.";
  } catch (err) {
    showToast(
      "⚠️ Mikrofon açılamadı (" + err.name + "). Yanındaki 📂 butonuyla ses dosyası yükleyerek STT kullanabilirsin!",
      5500
    );
  }
}

$("micBtn").addEventListener("click", async () => {
  // 1) Web Speech API aktifse durdur
  if (state.speechRec) {
    try { state.speechRec.stop(); } catch {}
    return;
  }
  // 2) MediaRecorder aktifse durdur ve Whisper'a gönder
  if (state.mediaRecorder && state.mediaRecorder.state === "recording") {
    state.mediaRecorder.stop();
    $("micBtn").classList.remove("recording");
    $("micBtn").textContent = "🎙️";
    return;
  }

  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    const isTouchMobile = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent || "");
    if (isTouchMobile && $("micCaptureInput")) {
      $("micCaptureInput").click();
      return;
    }
    $("micHttpBanner")?.classList.remove("hidden");
    return;
  }

  $("micHttpBanner")?.classList.add("hidden");

  // 3) Birincil canlı STT (Chrome/Edge/Safari): Yerleşik SpeechRecognition (tr-TR / en-US, yüksek Türkçe doğruluk)
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (SpeechRec) {
    try {
      const rec = new SpeechRec();
      const sttLang = getActiveSttLang();
      rec.lang = sttLang === "en" ? "en-US" : "tr-TR";
      rec.interimResults = false;
      rec.continuous = false;
      rec.maxAlternatives = 1;

      let gotResult = false;
      let fellBack = false;
      state.speechRec = rec;

      const resetMicUI = () => {
        state.speechRec = null;
        $("micBtn").classList.remove("recording");
        $("micBtn").textContent = "🎙️";
        $("sttBanner").classList.add("hidden");
      };

      rec.onstart = () => {
        $("micBtn").classList.add("recording");
        $("micBtn").textContent = "⏹️";
        $("sttBanner").classList.remove("hidden");
        $("sttBannerText").textContent = `🎙️ Dinleniyor (${rec.lang}) — Sorunu söyle, bitince otomatik gönderilir...`;
      };

      rec.onresult = (ev) => {
        const transcript = (ev.results?.[0]?.[0]?.transcript || "").trim();
        if (transcript) {
          gotResult = true;
          resetMicUI();
          $("promptInput").value = transcript;
          $("promptInput").dispatchEvent(new Event("input"));
          showToast(`🎙️ Algılandı: "${transcript.slice(0, 65)}"`);
          sendMessage();
        }
      };

      rec.onerror = (ev) => {
        const code = ev.error || "";
        resetMicUI();
        // Ağ / tarayıcı konuşma servisi kapalıysa (örn. Brave/offline) otomatik sunucu Whisper kaydına geç!
        if (code === "network" || code === "service-not-allowed" || code === "language-not-supported") {
          fellBack = true;
          startServerMediaRecorderStt();
        } else if (code === "no-speech") {
          showToast("⚠️ Ses algılanmadı. Mikrofona yakın ve net konuşup tekrar dene.", 4000);
        } else if (code === "not-allowed" || code === "audio-capture") {
          showToast("⚠️ Mikrofon izni verilmedi veya mikrofon bulunamadı.", 4500);
        }
      };

      rec.onend = () => {
        if (!gotResult && !fellBack && state.speechRec === rec) {
          resetMicUI();
        }
      };

      rec.start();
      return;
    } catch {
      state.speechRec = null;
    }
  }

  // 4) Yedek / Firefox: MediaRecorder -> 16kHz mono PCM WAV -> faster-whisper (/api/stt)
  await startServerMediaRecorderStt();
});

$("uploadAudioBtn").addEventListener("click", () => $("audioFileInput").click());
$("audioFileInput").addEventListener("change", (e) => {
  const file = e.target.files[0];
  e.target.value = "";
  if (file) transcribeBlob(file, file.name);
});
$("micCaptureInput")?.addEventListener("change", (e) => {
  const file = e.target.files[0];
  e.target.value = "";
  if (file) transcribeBlob(file, file.name || "mic_mobile.m4a");
});
function buildHttpsSyncHash() {
  try {
    // Sohbetler artık sunucu SQLite veritabanında ortak tutuluyor; hash ile yalnızca tema/görünüm + aktif sohbet ID taşınır
    const pack = {
      v: 1,
      activeChatId: state.activeChatId,
      theme: localStorage.getItem("aeromind_theme") || "dark",
      accent: localStorage.getItem("yekai_accent") || "indigo",
      brightness: localStorage.getItem("yekai_brightness") || "100",
      thinking: state.thinkingLevel,
    };
    const bytes = new TextEncoder().encode(JSON.stringify(pack));
    let bin = "";
    for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
    return "#sync=" + encodeURIComponent(btoa(bin));
  } catch {
    return "";
  }
}

function importHttpsSyncHash() {
  try {
    const h = window.location.hash || "";
    if (!h.startsWith("#sync=")) return null;
    const b64 = decodeURIComponent(h.slice(6));
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const pack = JSON.parse(new TextDecoder().decode(bytes));
    if (pack && pack.v === 1) {
      if (pack.theme) localStorage.setItem("aeromind_theme", pack.theme);
      if (pack.accent) localStorage.setItem("yekai_accent", pack.accent);
      if (pack.brightness) localStorage.setItem("yekai_brightness", String(pack.brightness));
      if (pack.thinking) setThinkingLevel(pack.thinking);
      if (Array.isArray(pack.chats) && pack.chats.length) {
        let existing = [];
        try {
          existing = JSON.parse(localStorage.getItem(STORAGE_KEY) || "[]");
        } catch {}
        const byId = new Map();
        pack.chats.forEach((c) => c && c.id && byId.set(c.id, c));
        existing.forEach((c) => {
          if (c && c.id && !byId.has(c.id)) byId.set(c.id, c);
        });
        const merged = Array.from(byId.values()).slice(0, 25);
        localStorage.setItem(STORAGE_KEY, JSON.stringify(merged));
      }
      history.replaceState(null, "", window.location.pathname + window.location.search);
      return pack.activeChatId || null;
    }
  } catch {}
  return null;
}

$("switchHttpsBtn")?.addEventListener("click", () => {
  const hash = buildHttpsSyncHash();
  window.location.href = `https://${window.location.host}${window.location.pathname}${window.location.search}${hash}`;
});
$("fallbackAudioBtn")?.addEventListener("click", () => {
  $("micHttpBanner")?.classList.add("hidden");
  $("audioFileInput")?.click();
});
$("closeMicHttpBtn")?.addEventListener("click", () => {
  $("micHttpBanner")?.classList.add("hidden");
});

/* ==================== FOTOĞRAF & VİDEO STÜDYOSU ==================== */
document.querySelectorAll(".subtab-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    const target = btn.dataset.studio;
    document.querySelectorAll(".subtab-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    $("studioPhoto").classList.toggle("active", target === "photo");
    $("studioVideo").classList.toggle("active", target === "video");
  });
});

// ---- FOTOĞRAF DÜZENLEYİCİ ----
const photoState = {
  img: null,
  rotation: 0,
  flipH: 1,
  flipV: 1,
  cropRatio: null, // null | 1 | 16/9 | 4/5
  brushActive: false,
  isDrawing: false,
  strokes: [], // { color, size, points: [{x,y}] } (0..1 normalize koordinat)
  currentStroke: null,
};

function loadPhotoFromSrc(src) {
  const img = new Image();
  img.onload = () => {
    photoState.img = img;
    photoState.rotation = 0;
    photoState.flipH = 1;
    photoState.flipV = 1;
    photoState.cropRatio = null;
    photoState.strokes = [];
    $("photoDropzone").classList.add("hidden");
    $("photoCanvas").classList.remove("hidden");
    renderPhotoCanvas();
  };
  img.src = src;
}

function getPhotoFilterString() {
  return (
    `brightness(${$("fBrightness").value}%) ` +
    `contrast(${$("fContrast").value}%) ` +
    `saturate(${$("fSaturate").value}%) ` +
    `blur(${$("fBlur").value}px) ` +
    `sepia(${$("fSepia").value}%) ` +
    `grayscale(${$("fGray").value}%) ` +
    `hue-rotate(${$("fHue").value}deg)`
  );
}

function renderPhotoCanvas() {
  if (!photoState.img) return;
  const img = photoState.img;
  const canvas = $("photoCanvas");
  const ctx = canvas.getContext("2d");

  // Kırpma dikdörtgeni hesapla
  let sx = 0, sy = 0, sw = img.width, sh = img.height;
  if (photoState.cropRatio) {
    const curRatio = sw / sh;
    if (curRatio > photoState.cropRatio) {
      sw = sh * photoState.cropRatio;
      sx = (img.width - sw) / 2;
    } else {
      sh = sw / photoState.cropRatio;
      sy = (img.height - sh) / 2;
    }
  }

  const rotated90 = Math.abs(photoState.rotation % 180) === 90;
  canvas.width = Math.round(rotated90 ? sh : sw);
  canvas.height = Math.round(rotated90 ? sw : sh);

  ctx.save();
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  ctx.filter = getPhotoFilterString();
  ctx.translate(canvas.width / 2, canvas.height / 2);
  ctx.rotate((photoState.rotation * Math.PI) / 180);
  ctx.scale(photoState.flipH, photoState.flipV);
  ctx.drawImage(img, sx, sy, sw, sh, -sw / 2, -sh / 2, sw, sh);
  ctx.restore();

  // Serbest çizim katmanı (normalize koordinatlar -> her çözünürlükte keskin!)
  if (photoState.strokes.length) {
    const scaleBase = Math.max(canvas.width, canvas.height) / 900;
    ctx.save();
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    photoState.strokes.forEach((st) => {
      if (!st.points || st.points.length < 2) return;
      ctx.beginPath();
      ctx.strokeStyle = st.color;
      ctx.lineWidth = Math.max(2, st.size * scaleBase);
      ctx.moveTo(st.points[0].x * canvas.width, st.points[0].y * canvas.height);
      for (let i = 1; i < st.points.length; i++) {
        ctx.lineTo(st.points[i].x * canvas.width, st.points[i].y * canvas.height);
      }
      ctx.stroke();
    });
    ctx.restore();
  }

  // Metin / Filigran katmanı (filtresiz, keskin!)
  const overlayText = $("photoText").value.trim();
  if (overlayText) {
    const size = Math.max(16, Math.round(($("photoTextSize").value / 800) * Math.max(canvas.width, canvas.height)));
    ctx.save();
    ctx.font = `700 ${size}px Inter, Segoe UI, sans-serif`;
    ctx.fillStyle = $("photoTextColor").value;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.shadowColor = "rgba(0,0,0,0.75)";
    ctx.shadowBlur = 10;
    const pos = $("photoTextPos").value;
    const y = pos === "top" ? size * 1.3 : pos === "center" ? canvas.height / 2 : canvas.height - size * 1.2;
    ctx.fillText(overlayText, canvas.width / 2, y);
    ctx.restore();
  }
}

$("photoDropzone").addEventListener("click", () => $("photoInput").click());
$("changePhotoBtn").addEventListener("click", () => $("photoInput").click());
$("photoDropzone").addEventListener("dragover", (e) => e.preventDefault());
$("photoDropzone").addEventListener("drop", (e) => {
  e.preventDefault();
  const f = e.dataTransfer.files[0];
  if (f && f.type.startsWith("image/")) loadPhotoFromSrc(URL.createObjectURL(f));
});
$("photoInput").addEventListener("change", (e) => {
  const f = e.target.files[0];
  if (f) loadPhotoFromSrc(URL.createObjectURL(f));
});

const photoSliders = [
  ["fBrightness", "valBrightness", "%"],
  ["fContrast", "valContrast", "%"],
  ["fSaturate", "valSaturate", "%"],
  ["fBlur", "valBlur", "px"],
  ["fSepia", "valSepia", "%"],
  ["fGray", "valGray", "%"],
  ["fHue", "valHue", "°"],
];

function syncPhotoSliderLabels() {
  photoSliders.forEach(([id, valId, unit]) => {
    $(valId).textContent = $(id).value + unit;
  });
}

photoSliders.forEach(([id]) => {
  $(id).addEventListener("input", () => {
    syncPhotoSliderLabels();
    renderPhotoCanvas();
  });
});

["photoText", "photoTextColor", "photoTextSize", "photoTextPos"].forEach((id) => {
  $(id).addEventListener("input", renderPhotoCanvas);
});

const PRESETS = {
  original: { fBrightness: 100, fContrast: 100, fSaturate: 100, fBlur: 0, fSepia: 0, fGray: 0, fHue: 0 },
  cinematic: { fBrightness: 95, fContrast: 122, fSaturate: 88, fBlur: 0, fSepia: 14, fGray: 0, fHue: 350 },
  bw: { fBrightness: 102, fContrast: 125, fSaturate: 0, fBlur: 0, fSepia: 0, fGray: 100, fHue: 0 },
  vintage: { fBrightness: 104, fContrast: 92, fSaturate: 75, fBlur: 0, fSepia: 58, fGray: 0, fHue: 0 },
  vivid: { fBrightness: 106, fContrast: 114, fSaturate: 165, fBlur: 0, fSepia: 0, fGray: 0, fHue: 0 },
  cool: { fBrightness: 100, fContrast: 108, fSaturate: 110, fBlur: 0, fSepia: 0, fGray: 0, fHue: 195 },
};

document.querySelectorAll(".preset-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    const p = PRESETS[btn.dataset.preset];
    if (!p) return;
    Object.entries(p).forEach(([k, v]) => ($(k).value = v));
    syncPhotoSliderLabels();
    renderPhotoCanvas();
  });
});

$("rotLeftBtn").addEventListener("click", () => { photoState.rotation -= 90; renderPhotoCanvas(); });
$("rotRightBtn").addEventListener("click", () => { photoState.rotation += 90; renderPhotoCanvas(); });
$("flipHBtn").addEventListener("click", () => { photoState.flipH *= -1; renderPhotoCanvas(); });
$("flipVBtn").addEventListener("click", () => { photoState.flipV *= -1; renderPhotoCanvas(); });
$("crop11Btn").addEventListener("click", () => { photoState.cropRatio = photoState.cropRatio === 1 ? null : 1; renderPhotoCanvas(); });
$("crop169Btn").addEventListener("click", () => { photoState.cropRatio = photoState.cropRatio === 16 / 9 ? null : 16 / 9; renderPhotoCanvas(); });
$("crop45Btn")?.addEventListener("click", () => { photoState.cropRatio = photoState.cropRatio === 4 / 5 ? null : 4 / 5; renderPhotoCanvas(); });

// Serbest Çizim Fırçası Olayları
function getCanvasNormPos(e) {
  const c = $("photoCanvas");
  const rect = c.getBoundingClientRect();
  return {
    x: Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width)),
    y: Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height)),
  };
}

$("brushToggleBtn")?.addEventListener("click", () => {
  photoState.brushActive = !photoState.brushActive;
  const btn = $("brushToggleBtn");
  btn.textContent = photoState.brushActive ? "🖌️ Çizim: Açık" : "🖌️ Çizim: Kapalı";
  btn.classList.toggle("active-tool", photoState.brushActive);
  $("photoCanvas").classList.toggle("drawing-active", photoState.brushActive);
});

$("brushUndoBtn")?.addEventListener("click", () => {
  if (photoState.strokes.length) {
    photoState.strokes.pop();
    renderPhotoCanvas();
  }
});

$("brushClearBtn")?.addEventListener("click", () => {
  photoState.strokes = [];
  renderPhotoCanvas();
});

const photoCanvasEl = $("photoCanvas");
photoCanvasEl.addEventListener("pointerdown", (e) => {
  if (!photoState.brushActive || !photoState.img) return;
  photoCanvasEl.setPointerCapture(e.pointerId);
  photoState.isDrawing = true;
  const pt = getCanvasNormPos(e);
  photoState.currentStroke = {
    color: $("brushColor").value,
    size: parseInt($("brushSize").value, 10) || 6,
    points: [pt, { x: pt.x + 0.0005, y: pt.y + 0.0005 }],
  };
  photoState.strokes.push(photoState.currentStroke);
  renderPhotoCanvas();
});
photoCanvasEl.addEventListener("pointermove", (e) => {
  if (!photoState.isDrawing || !photoState.currentStroke) return;
  photoState.currentStroke.points.push(getCanvasNormPos(e));
  renderPhotoCanvas();
});
const endBrushStroke = () => {
  photoState.isDrawing = false;
  photoState.currentStroke = null;
};
photoCanvasEl.addEventListener("pointerup", endBrushStroke);
photoCanvasEl.addEventListener("pointercancel", endBrushStroke);

$("resetPhotoBtn").addEventListener("click", () => {
  Object.entries(PRESETS.original).forEach(([k, v]) => ($(k).value = v));
  photoState.rotation = 0;
  photoState.flipH = 1;
  photoState.flipV = 1;
  photoState.cropRatio = null;
  photoState.strokes = [];
  $("photoText").value = "";
  syncPhotoSliderLabels();
  renderPhotoCanvas();
});

function downloadPhoto(mime, ext) {
  if (!photoState.img) return showToast("⚠️ Önce bir fotoğraf yükle!");
  const link = document.createElement("a");
  link.download = `yekai_duzenli_${Date.now()}.${ext}`;
  link.href = $("photoCanvas").toDataURL(mime, 0.94);
  link.click();
  showToast(`✅ Fotoğraf ${ext.toUpperCase()} olarak indirildi!`);
}
$("dlPngBtn").addEventListener("click", () => downloadPhoto("image/png", "png"));
$("dlJpgBtn").addEventListener("click", () => downloadPhoto("image/jpeg", "jpg"));

// ---- VİDEO DÜZENLEYİCİ ----
const videoEl = $("videoEl");

function getVideoFilterString() {
  return (
    `brightness(${$("vBright").value}%) ` +
    `contrast(${$("vContrast").value}%) ` +
    `saturate(${$("vSat").value}%) ` +
    `grayscale(${$("vGray").value}%) ` +
    `sepia(${$("vSepia").value}%)`
  );
}

function updateVideoFilters() {
  $("vValBright").textContent = $("vBright").value + "%";
  $("vValContrast").textContent = $("vContrast").value + "%";
  $("vValSat").textContent = $("vSat").value + "%";
  $("vValGray").textContent = $("vGray").value + "%";
  $("vValSepia").textContent = $("vSepia").value + "%";
  videoEl.style.filter = getVideoFilterString();
}

["vBright", "vContrast", "vSat", "vGray", "vSepia"].forEach((id) => {
  $(id).addEventListener("input", updateVideoFilters);
});

$("videoSpeed").addEventListener("change", () => {
  videoEl.playbackRate = parseFloat($("videoSpeed").value) || 1;
});

$("videoMuteBtn")?.addEventListener("click", () => {
  videoEl.muted = !videoEl.muted;
  $("videoMuteBtn").textContent = videoEl.muted ? "🔇 Sessiz" : "🔊 Ses Açık";
  $("videoMuteBtn").classList.toggle("active-tool", videoEl.muted);
});

$("resetVideoBtn")?.addEventListener("click", () => {
  $("vBright").value = 100;
  $("vContrast").value = 100;
  $("vSat").value = 100;
  $("vGray").value = 0;
  $("vSepia").value = 0;
  $("videoSpeed").value = "1";
  if ($("videoWatermark")) $("videoWatermark").value = "";
  videoEl.playbackRate = 1;
  videoEl.muted = false;
  if ($("videoMuteBtn")) {
    $("videoMuteBtn").textContent = "🔊 Ses Açık";
    $("videoMuteBtn").classList.remove("active-tool");
  }
  updateVideoFilters();
  showToast("♻️ Video ayarları sıfırlandı.");
});

function loadVideoFile(file) {
  const url = URL.createObjectURL(file);
  videoEl.src = url;
  videoEl.classList.remove("hidden");
  $("videoDropzone").classList.add("hidden");
  videoEl.onloadedmetadata = () => {
    $("trimStart").value = "0";
    $("trimEnd").value = Math.max(1, Math.floor(videoEl.duration * 10) / 10);
    $("trimEnd").max = videoEl.duration;
    updateVideoFilters();
    showToast(`🎬 Video yüklendi (${videoEl.duration.toFixed(1)} sn)`);
  };
}

$("videoDropzone").addEventListener("click", () => $("videoInput").click());
$("changeVideoBtn").addEventListener("click", () => $("videoInput").click());
$("videoDropzone").addEventListener("dragover", (e) => e.preventDefault());
$("videoDropzone").addEventListener("drop", (e) => {
  e.preventDefault();
  const f = e.dataTransfer.files[0];
  if (f && f.type.startsWith("video/")) loadVideoFile(f);
});
$("videoInput").addEventListener("change", (e) => {
  const f = e.target.files[0];
  if (f) loadVideoFile(f);
});

$("playTrimBtn").addEventListener("click", () => {
  if (!videoEl.src) return showToast("⚠️ Önce bir video yükle!");
  const s = parseFloat($("trimStart").value) || 0;
  const end = parseFloat($("trimEnd").value) || videoEl.duration;
  videoEl.currentTime = s;
  videoEl.playbackRate = parseFloat($("videoSpeed").value) || 1;
  videoEl.play();
  const stopCheck = () => {
    if (videoEl.currentTime >= end) {
      videoEl.pause();
      videoEl.removeEventListener("timeupdate", stopCheck);
    }
  };
  videoEl.addEventListener("timeupdate", stopCheck);
});

function drawVideoWatermark(ctx, width, height) {
  const wm = ($("videoWatermark")?.value || "").trim();
  if (!wm) return;
  const size = Math.max(18, Math.round(width * 0.036));
  ctx.save();
  ctx.filter = "none";
  ctx.font = `700 ${size}px Inter, Segoe UI, sans-serif`;
  ctx.fillStyle = "rgba(255,255,255,0.92)";
  ctx.textAlign = "right";
  ctx.textBaseline = "bottom";
  ctx.shadowColor = "rgba(0,0,0,0.8)";
  ctx.shadowBlur = 8;
  ctx.fillText(wm, width - 20, height - 18);
  ctx.restore();
}

function captureVideoFrameDataUrl() {
  if (!videoEl.src || !videoEl.videoWidth) return null;
  const c = $("videoExportCanvas");
  c.width = videoEl.videoWidth;
  c.height = videoEl.videoHeight;
  const ctx = c.getContext("2d");
  ctx.filter = getVideoFilterString();
  ctx.drawImage(videoEl, 0, 0, c.width, c.height);
  drawVideoWatermark(ctx, c.width, c.height);
  return c.toDataURL("image/png");
}

$("snapFrameBtn").addEventListener("click", () => {
  const dataUrl = captureVideoFrameDataUrl();
  if (!dataUrl) return showToast("⚠️ Önce bir video yükle!");
  const a = document.createElement("a");
  a.download = `yekai_kare_${Date.now()}.png`;
  a.href = dataUrl;
  a.click();
  showToast("📸 Video karesi PNG olarak indirildi!");
});

$("sendFrameToPhotoBtn").addEventListener("click", () => {
  const dataUrl = captureVideoFrameDataUrl();
  if (!dataUrl) return showToast("⚠️ Önce bir video yükle!");
  loadPhotoFromSrc(dataUrl);
  document.querySelector('.subtab-btn[data-studio="photo"]').click();
  showToast("🖼️ Kare Fotoğraf Düzenleyiciye aktarıldı!");
});

$("exportVideoBtn").addEventListener("click", async () => {
  if (!videoEl.src || !videoEl.videoWidth) return showToast("⚠️ Önce bir video yükle!");
  const startSec = Math.max(0, parseFloat($("trimStart").value) || 0);
  const endSec = Math.min(videoEl.duration || 10, parseFloat($("trimEnd").value) || videoEl.duration);
  if (endSec <= startSec) return showToast("⚠️ Bitiş saniyesi başlangıçtan büyük olmalı!");

  const canvas = $("videoExportCanvas");
  canvas.width = Math.min(videoEl.videoWidth, 1280);
  canvas.height = Math.round((videoEl.videoHeight / videoEl.videoWidth) * canvas.width);
  const ctx = canvas.getContext("2d");

  const statusEl = $("videoExportStatus");
  statusEl.textContent = "🎬 Klip işleniyor ve kaydediliyor... Lütfen bekle.";
  statusEl.classList.remove("hidden");
  $("exportVideoBtn").disabled = true;

  try {
    const stream = canvas.captureStream(30);
    // Video sessiz değilse ve sesi varsa ses kanalını da ekle
    if (!videoEl.muted && videoEl.captureStream) {
      const vStream = videoEl.captureStream();
      vStream.getAudioTracks().forEach((t) => stream.addTrack(t));
    }

    const chunks = [];
    const rec = new MediaRecorder(stream, { mimeType: "video/webm" });
    rec.ondataavailable = (e) => { if (e.data.size > 0) chunks.push(e.data); };

    const donePromise = new Promise((resolve) => {
      rec.onstop = () => resolve(new Blob(chunks, { type: "video/webm" }));
    });

    videoEl.currentTime = startSec;
    videoEl.playbackRate = parseFloat($("videoSpeed").value) || 1;
    await new Promise((r) => (videoEl.onseeked = r));

    rec.start();
    await videoEl.play();

    const drawLoop = () => {
      if (videoEl.paused || videoEl.ended || videoEl.currentTime >= endSec) {
        videoEl.pause();
        if (rec.state === "recording") rec.stop();
        return;
      }
      ctx.filter = getVideoFilterString();
      ctx.drawImage(videoEl, 0, 0, canvas.width, canvas.height);
      drawVideoWatermark(ctx, canvas.width, canvas.height);
      const pct = Math.min(100, Math.round(((videoEl.currentTime - startSec) / (endSec - startSec)) * 100));
      statusEl.textContent = `🎬 Klip kaydediliyor... %${pct}`;
      requestAnimationFrame(drawLoop);
    };
    requestAnimationFrame(drawLoop);

    const outBlob = await donePromise;
    const url = URL.createObjectURL(outBlob);
    const a = document.createElement("a");
    a.download = `yekai_klip_${Date.now()}.webm`;
    a.href = url;
    a.click();
    showToast("✅ Filtreli & kırpılmış video WebM olarak indirildi!");
  } catch (err) {
    showToast("❌ Video dışa aktarılamadı: " + err.message, 4500);
  } finally {
    statusEl.classList.add("hidden");
    $("exportVideoBtn").disabled = false;
  }
});

/* ==================== CANLI TARİH & SAAT (TSİ SENKRON) ==================== */
let liveClockOffsetMs = 0;

function formatLiveTrtParts(dateObj) {
  const trt = new Date(dateObj.getTime() + 3 * 3600 * 1000);
  const monthsShort = ["Oca", "Şub", "Mar", "Nis", "May", "Haz", "Tem", "Ağu", "Eyl", "Eki", "Kas", "Ara"];
  const monthsFull = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"];
  const daysShort = ["Paz", "Pzt", "Sal", "Çar", "Per", "Cum", "Cmt"];
  const daysFull = ["Pazar", "Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi"];
  const pad = (n) => String(n).padStart(2, "0");
  const d = trt.getUTCDate();
  const m = trt.getUTCMonth();
  const y = trt.getUTCFullYear();
  const w = trt.getUTCDay();
  return {
    dateShort: `${d} ${monthsShort[m]} ${y} ${daysShort[w]}`,
    dateFull: `${d} ${monthsFull[m]} ${y} ${daysFull[w]}`,
    time: `${pad(trt.getUTCHours())}:${pad(trt.getUTCMinutes())}:${pad(trt.getUTCSeconds())}`,
  };
}

function updateLiveClockUI() {
  const dateEl = $("liveClockDate");
  const timeEl = $("liveClockTime");
  const pillEl = $("liveClockPill");
  if (!dateEl || !timeEl) return;
  const now = new Date(Date.now() + liveClockOffsetMs);
  const parts = formatLiveTrtParts(now);
  dateEl.textContent = parts.dateShort;
  timeEl.textContent = parts.time;
  if (pillEl) {
    pillEl.title = `${parts.dateFull} • ${parts.time} (TSİ / UTC+3)`;
  }
}

async function syncLiveClockFromServer() {
  try {
    const t0 = Date.now();
    const res = await fetch("/api/time", { cache: "no-store" });
    if (!res.ok) return;
    const data = await res.json();
    if (typeof data.unix_ms === "number" && data.unix_ms > 0) {
      const rttHalf = Math.round((Date.now() - t0) / 2);
      liveClockOffsetMs = data.unix_ms + rttHalf - Date.now();
      updateLiveClockUI();
    }
  } catch {}
}

function initLiveClock() {
  updateLiveClockUI();
  syncLiveClockFromServer();
  setInterval(updateLiveClockUI, 1000);
  setInterval(syncLiveClockFromServer, 15 * 60 * 1000);
}

/* ==================== BAŞLAT ==================== */
const _syncedActiveId = importHttpsSyncHash();
initTheme();
initLiveClock();
loadSearchHistory();
loadChats(_syncedActiveId);
