import ast
import concurrent.futures
import html
import json
import math
import operator
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime
from html.parser import HTMLParser
from typing import Dict, List, Optional, Tuple

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36 YZO205-DeepRAG/5.1"
    ),
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
}

TR_MONTHS = [
    "", "Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
    "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık",
]

WMO_TR = {
    0: "Açık", 1: "Az bulutlu", 2: "Parçalı bulutlu", 3: "Kapalı",
    45: "Sisli", 48: "Kırağılı sis", 51: "Hafif çiseleme", 53: "Çiseleme",
    55: "Yoğun çiseleme", 61: "Hafif yağmurlu", 63: "Yağmurlu", 65: "Şiddetli yağmurlu",
    71: "Hafif kar yağışlı", 73: "Kar yağışlı", 75: "Yoğun kar yağışlı",
    80: "Hafif sağanak", 81: "Sağanak yağışlı", 82: "Şiddetli sağanak",
    95: "Gök gürültülü fırtına", 96: "Dolu ve fırtına", 99: "Şiddetli dolu ve fırtına",
}

WMO_EN = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Foggy", 48: "Depositing rime fog", 51: "Light drizzle", 53: "Drizzle",
    55: "Dense drizzle", 61: "Light rain", 63: "Rain", 65: "Heavy rain",
    71: "Light snow", 73: "Snow", 75: "Heavy snow",
    80: "Light rain showers", 81: "Rain showers", 82: "Violent rain showers",
    95: "Thunderstorm", 96: "Thunderstorm with hail", 99: "Severe thunderstorm with hail",
}

URL_PATTERN = re.compile(r"(https?://[^\s<>\"']+)", re.IGNORECASE)

CHAT_ONLY_PATTERNS = re.compile(
    r"\b(merhaba|selam|selamlar|selamünaleyküm|slm|hey|hi|hello|günaydın|tünaydın|iyi akşamlar|iyi geceler|hoş geldin|"
    r"nasılsın|nasilsin|naber|ne haber|ne yapıyorsun|napıyorsun|napiyorsun|keyfin nasıl|keyifler nasıl|"
    r"iyiyim|iyi misin|teşekkür|teşekkürler|sağ ol|sağol|eyvallah|rica ederim|"
    r"how are you|how's it going|what's up|wassup|good morning|good evening|good night|my old friend|"
    r"thanks|thank you|görüşürüz|bay|bye|hoşça kal|kendine iyi bak|"
    r"sen kimsin|kendini tanıt|adın ne|ismin ne|who are you|what is your name|introduce yourself|"
    r"sohbet|sohbet edelim|konuşalım|canım sıkıldı|canım sıkılıyor|yoruldum|moralim bozuk|mutluyum|"
    r"fıkra anlat|şaka yap|espri yap|tell me a joke|let's chat|talk to me|"
    r"sence|fikrin ne|fikrini|ne düşünüyorsun|yorumun ne|in your opinion|what do you think)\b",
    re.IGNORECASE,
)

FACTUAL_TRIGGERS = re.compile(
    r"\b(nedir|nelerdir|nerede|nerededir|kimdir|kimler|kaçtır|kaç metre|kaç km|kaç nüfus|"
    r"nasıldı|nasildi|bilir misin|biliyor musun|duydun mu|tanıyor musun|çıktı mı|yayınlandı mı|vizyona girdi|"
    r"ne zaman|hangi yılda|hangi ilde|hangi bölgede|hangi ülkede|tarihi|başkenti|yüksekliği|nüfusu|"
    r"anayasa|anayasalar|anayasası|parti|partiler|partileri|seçim|başkan|cumhurbaşkanı|bakan|"
    r"güncel|haber|haberler|son dakika|fiyat|dolar|euro|avro|sterlin|altın|borsa|puan durumu|maç|şampiyon|"
    r"asgari ücret|enflasyon|faiz|hava durumu|kaç derece|yağmur|"
    r"dağı|geçidi|suyu|çayı|kalesi|köprüsü|boğazı|adası|ovası|vadisi|nehri|gölü|denizi|ülkesi|şehri|"
    r"savaşı|antlaşması|fethi|devrimi|padişahı|sultanı|imparatorluğu|kuralı|teorisi|yasası|özellikleri|"
    r"202[0-9]|19[0-9]{2}|18[0-9]{2}|"
    r"what is|what are|where is|where are|who is|who was|when was|when did|how tall|how many|"
    r"do you know|have you heard|did .* release|"
    r"how much|how old|capital of|president of|latest|current|news|price|score|winner|history of|explain|weather)\b",
    re.IGNORECASE,
)

CODE_OR_CREATIVE_PATTERNS = re.compile(
    r"\b(kod yaz|kodu yaz|fonksiyon yaz|python kodu|javascript kodu|html kodu|c\+\+ kodu|sql kodu|"
    r"write a? ?\w* ?(python|js|javascript|c\+\+|java|sql|html)? ?(code|function|script|program)|translate this|"
    r"türkçeye çevir|ingilizceye çevir|şiir yaz|hikaye yaz|dilekçe yaz|kompozisyon yaz|"
    r"write a poem|write a story|write an essay)\b",
    re.IGNORECASE,
)

TURKISH_CHARS = re.compile(r"[çğıöşüÇĞİÖŞÜ]")
TURKISH_WORDS = re.compile(
    r"\b(merhaba|selam|selamlar|selamünaleyküm|günaydın|nasılsın|nasilsin|naber|iyiyim|evet|hayır|tamam|"
    r"nedir|nerede|nerededir|nasıl|neden|niçin|kimdir|hangi|kaç|kaçtır|kaçta|"
    r"bana|sana|ben|sen|biz|siz|benim|senin|söyler|misin|mısın|musun|müsün|değil|var|yok|"
    r"nelerdir|hakkında|ne zaman|başkenti|partileri|dağı|geçidi|gölü|şehri|ülkesi|anayasalar|anayasa|"
    r"bir|ve|ile|için|olan|neler|peki|kanka|dostum|hocam|abi|lütfen|anlat|açıkla|özetle|"
    r"güncel|şu an|bugün|yarın|dün|soğuk|sıcak|hava|derece|dolar|euro|asgari|ücret|sohbet|"
    r"güzel|harika|süper|çok|daha|ama|fakat|çünkü|olur|olmaz|oldu|yap|yaz|söyle|belge|dosya|pdf|link|makale)\b",
    re.IGNORECASE,
)
ENGLISH_WORDS = re.compile(
    r"\b(hello|hi|hey|my|your|his|her|our|their|friend|old|new|good|bad|nice|great|fine|well|okay|"
    r"thanks|thank|please|sorry|yes|no|yeah|maybe|sure|bro|dude|mate|"
    r"what|where|who|how|why|when|which|is|are|was|were|am|be|been|being|"
    r"the|of|and|in|to|for|from|with|without|on|at|by|as|or|but|so|if|then|because|not|"
    r"have|has|had|will|would|could|should|must|can|do|does|did|"
    r"i|you|he|she|it|we|they|me|him|us|them|this|that|these|those|here|there|"
    r"explain|tell|about|write|code|function|translate|summarize|summary|capital|president|briefly|latest|current|"
    r"weather|temperature|today|tomorrow|yesterday|time|day|night|morning|evening|"
    r"love|like|want|need|know|think|feel|make|get|give|take|come|go|see|look|help|"
    r"very|much|many|some|any|all|more|most|just|only|also|too|now|really|actually|doing|going|"
    r"i'm|don't|doesn't|can't|won't|it's|that's|what's|let's|you're|we're|they're|how's)\b",
    re.IGNORECASE,
)

FRESHNESS_HINTS = re.compile(
    r"\b(güncel|şu an|şu anki|son|bugün|2025|2026|yeni|haber|fiyat|dolar|euro|avro|sterlin|altın|"
    r"asgari ücret|enflasyon|puan durumu|maç|şampiyon|seçim|parti|partileri|başkan|lider|bakan|genel başkan|"
    r"current|latest|today|now|recent|news|price|president|leader|champion|score|election)\b",
    re.IGNORECASE,
)

WEATHER_TRIGGERS = re.compile(
    r"\b(hava durumu|hava nasıl|hava nasil|kaç derece|kac derece|yağmur yağ|kar yağ|hava sıcaklığı|"
    r"weather|temperature|forecast|is it raining|how cold|how hot)\b",
    re.IGNORECASE,
)

CURRENCY_TRIGGERS = re.compile(
    r"\b(dolar|usd|euro|avro|eur|sterlin|pound|gbp|döviz|kur|kuru|exchange rate)\b",
    re.IGNORECASE,
)

FOLLOWUP_HINTS = re.compile(
    r"^\s*(peki|ve|ya|onun|bunun|orası|orada|oranın|o |bu |kimin|kaçı|kaç|ne zaman|"
    r"neden|nasıl|kimdir|kim|nerede|yüksekliği|nüfusu|başkanı|lideri|yüzölçümü|"
    r"and |what about|how tall|how big|when was it|who is its|where is it|why is it|tell me more)",
    re.IGNORECASE,
)

TR_FILLER = re.compile(
    r"\b(bana|söyler\s+misin|söylermisin|anlatır\s+mısın|açıklar\s+mısın|"
    r"hakkında\s+bilgi\s+ver|hakkında|nerededir|nerede|nedir|nelerdir|"
    r"kimdir|kaçtır|lütfen|misin|mısın|musun|müsün|biraz|kısaca|listele|peki|kanka|hocam|yaz)\b",
    re.IGNORECASE,
)

EN_FILLER = re.compile(
    r"\b(can you tell me|tell me about|what is the|what are the|what is|"
    r"where is the|where is|who is the|who is|please|explain|briefly|list)\b",
    re.IGNORECASE,
)

STOPWORDS = {
    "bir", "ve", "ile", "için", "olan", "olarak", "daha", "çok", "gibi", "kadar",
    "nedir", "nelerdir", "nerede", "nerededir", "nasıl", "neden", "hangi", "kimdir",
    "bana", "söyler", "misin", "mısın", "hakkında", "lütfen", "şu", "an", "güncel",
    "the", "and", "for", "that", "this", "with", "from", "what", "where", "which", "who", "how", "are",
}

TRUSTED_DOMAINS = (
    "wikipedia.org", ".gov.tr", ".edu.tr", "britannica.com",
    "bbc.com", "aa.com.tr", "trthaber.com", "tbmm.gov.tr", "anayasa.gov.tr",
    "tdk.gov.tr", "tuik.gov.tr", "ibm.com", "docs.python.org", "reuters.com",
)

STOP_STRINGS = [
    "\n(Not:",
    "\n**(Not:",
    "\n**Not:",
    "\n*Not:",
    "\nNot:",
    "\n**Önemli Not:",
    "\nÖnemli Not:",
    "\n**Son Söz:",
    "\n**Ve Son",
    "\n**Ekstra Ek Bilgi:",
    "\n(Note:",
    "\n**Note:",
    "\n*Note:",
    "\n**Important Note:",
]

_SAFE_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}
_SAFE_FUNCS = {
    "sqrt": math.sqrt,
    "abs": abs,
    "round": round,
    "pow": pow,
    "log": math.log,
    "log10": math.log10,
    "sin": math.sin,
    "cos": math.cos,
    "pi": math.pi,
}


class _WikiTableExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self._in_table = 0
        self._in_row = False
        self._in_cell = False
        self._skip_sup = 0
        self._cell_buf: List[str] = []
        self._row_cells: List[str] = []
        self.rows: List[List[str]] = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        attr_dict = dict(attrs)
        if t == "table":
            cls = (attr_dict.get("class") or "").lower()
            if self._in_table > 0 or "wikitable" in cls:
                self._in_table += 1
        elif self._in_table == 1:
            if t == "tr":
                self._in_row = True
                self._row_cells = []
            elif t in ("td", "th") and self._in_row:
                self._in_cell = True
                self._cell_buf = []
            elif t == "sup":
                self._skip_sup += 1

    def handle_endtag(self, tag):
        t = tag.lower()
        if t == "table" and self._in_table > 0:
            self._in_table -= 1
        elif self._in_table == 1:
            if t == "sup" and self._skip_sup > 0:
                self._skip_sup -= 1
            elif t in ("td", "th") and self._in_cell:
                txt = re.sub(r"\s+", " ", html.unescape(" ".join(self._cell_buf))).strip()
                self._row_cells.append(txt)
                self._in_cell = False
            elif t == "tr" and self._in_row:
                non_empty = [c for c in self._row_cells if c and c != "—"]
                if len(non_empty) >= 2:
                    self.rows.append(non_empty)
                self._in_row = False

    def handle_data(self, data):
        if self._in_table == 1 and self._in_cell and self._skip_sup == 0:
            self._cell_buf.append(data)


class _TextExtractor(HTMLParser):
    SKIP_TAGS = {"script", "style", "noscript", "nav", "header", "footer", "aside", "svg", "form", "button"}
    BLOCK_TAGS = {"p", "li", "h1", "h2", "h3", "h4", "tr", "div", "article", "section"}

    def __init__(self):
        super().__init__()
        self._skip_depth = 0
        self._chunks: List[str] = []
        self._buf: List[str] = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t in self.SKIP_TAGS:
            self._skip_depth += 1
        elif t in self.BLOCK_TAGS and self._skip_depth == 0:
            self._flush()

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in self.SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif t in self.BLOCK_TAGS and self._skip_depth == 0:
            self._flush()

    def handle_data(self, data):
        if self._skip_depth == 0:
            self._buf.append(data)

    def _flush(self):
        text = re.sub(r"\s+", " ", html.unescape(" ".join(self._buf))).strip()
        self._buf.clear()
        if len(text) >= 40:
            self._chunks.append(text)

    def get_paragraphs(self) -> List[str]:
        self._flush()
        seen = set()
        out = []
        for c in self._chunks:
            if re.search(
                r"(ana sayfa:|e-?mail:|editör:|twitter\.com|facebook\.com|instagram\.com|"
                r"tüm hakları saklıdır|gizlilik politikası|çerez politikası|cookie policy|abone ol)",
                c,
                re.I,
            ):
                continue
            key = c[:80].lower()
            if key not in seen:
                seen.add(key)
                out.append(c)
        return out


# ===================== CANLI ARAÇLAR =====================

def _safe_eval_node(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.Name) and node.id in _SAFE_FUNCS and isinstance(_SAFE_FUNCS[node.id], float):
        return _SAFE_FUNCS[node.id]
    if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_OPS:
        return _SAFE_OPS[type(node.op)](_safe_eval_node(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_OPS:
        left = _safe_eval_node(node.left)
        right = _safe_eval_node(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 1000:
            raise ValueError("Üs çok büyük")
        return _SAFE_OPS[type(node.op)](left, right)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _SAFE_FUNCS:
        fn = _SAFE_FUNCS[node.func.id]
        if callable(fn):
            args = [_safe_eval_node(a) for a in node.args]
            return float(fn(*args))
    raise ValueError("Desteklenmeyen ifade")


def try_calculator_tool(query: str) -> Optional[Dict[str, str]]:
    if URL_PATTERN.search(query):
        return None
    m = re.search(
        r"((?:sqrt|abs|log10|log|sin|cos)\(\s*[\d.,\s\+\-\*\/\^×÷\(\)]+\)|[\(\d][\d\s.,\+\-\*\/\^×÷\(\)]*[\+\-\*\/\^×÷][\d\s.,\+\-\*\/\^×÷\(\)]*[\d\)])",
        query,
        re.IGNORECASE,
    )
    if not m:
        return None
    expr_raw = m.group(1).strip()
    if re.fullmatch(r"\d{1,2}-\d{1,2}(-\d{2,4})?", expr_raw):
        return None
    expr = expr_raw.replace("×", "*").replace("÷", "/").replace("^", "**").replace(",", ".")
    try:
        tree = ast.parse(expr, mode="eval")
        val = _safe_eval_node(tree.body)
        formatted = str(int(val)) if abs(val - round(val)) < 1e-9 else f"{val:,.6f}".rstrip("0").rstrip(".")
        return {
            "tool": "Hesap Makinesi",
            "title": "Kesin Matematik Hesaplayıcı",
            "body": f"İfade: {expr_raw} | Kesin Sonuç: {formatted}",
            "url": "",
            "standalone": len(query.split()) <= 8,
        }
    except Exception:
        return None


def _extract_city_for_weather(query: str) -> str:
    m_tr = re.search(
        r"\b([A-ZÇĞİÖŞÜa-zçğıöşü]{3,20})(?:'?[dt][ae]ki?|'?[dt][ae]|'?n?[ıiuü]n)?\s+(?:bugün\s+|yarın\s+|şu\s+an\s+)?(?:hava|kaç\s+derece|kac\s+derece|yağmur|kar|sıcaklık)",
        query,
        re.IGNORECASE,
    )
    if m_tr:
        cand = m_tr.group(1)
        if cand.lower() not in ("bugün", "yarın", "şu", "an", "şuan", "şimdi", "peki", "acaba", "türkiye"):
            return cand
    m_en = re.search(r"\b(?:in|for|at)\s+([A-Za-zÇĞİÖŞÜçğıöşü\s]{3,24}?)(?:\?|$|\s+today|\s+tomorrow|\s+now)", query, re.IGNORECASE)
    if m_en:
        return m_en.group(1).strip()
    for city in ("Ankara", "İstanbul", "İzmir", "Bursa", "Antalya", "Adana", "Konya", "Kayseri", "Trabzon", "Eskişehir", "Gaziantep", "London", "Paris", "New York", "Berlin", "Tokyo"):
        if city.lower() in query.lower():
            return city
    return "Ankara"


def try_weather_tool(query: str, lang: str = "tr") -> Optional[Dict[str, str]]:
    if not WEATHER_TRIGGERS.search(query):
        return None
    city = _extract_city_for_weather(query)
    try:
        g_url = "https://geocoding-api.open-meteo.com/v1/search?" + urllib.parse.urlencode(
            {"name": city, "count": 1, "language": lang, "format": "json"}
        )
        geo_data = json.loads(urllib.request.urlopen(urllib.request.Request(g_url, headers={"User-Agent": "YZO205/5.1"}), timeout=4).read().decode("utf-8"))
        if not geo_data.get("results"):
            return None
        loc = geo_data["results"][0]
        w_url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(
            {
                "latitude": loc["latitude"],
                "longitude": loc["longitude"],
                "current": "temperature_2m,apparent_temperature,relative_humidity_2m,wind_speed_10m,weather_code",
                "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                "timezone": "auto",
                "forecast_days": 2,
            }
        )
        w = json.loads(urllib.request.urlopen(urllib.request.Request(w_url, headers={"User-Agent": "YZO205/5.1"}), timeout=4).read().decode("utf-8"))
        cur = w["current"]
        daily = w["daily"]
        wcode = int(cur.get("weather_code", 0))
        desc = (WMO_TR if lang == "tr" else WMO_EN).get(wcode, "Bilinmiyor")
        city_label = f"{loc['name']}, {loc.get('country', '')}".strip(", ")

        if lang == "tr":
            body = (
                f"{city_label} Anlık Canlı Hava Durumu ({cur.get('time', '')}): "
                f"Durum: {desc} | Sıcaklık: {cur['temperature_2m']}°C (Hissedilen: {cur['apparent_temperature']}°C) | "
                f"Nem: %{cur['relative_humidity_2m']} | Rüzgar: {cur['wind_speed_10m']} km/s. "
                f"Bugün: en düşük {daily['temperature_2m_min'][0]}°C, en yüksek {daily['temperature_2m_max'][0]}°C "
                f"(yağış olasılığı %{daily['precipitation_probability_max'][0]}). "
                f"Yarın: en düşük {daily['temperature_2m_min'][1]}°C, en yüksek {daily['temperature_2m_max'][1]}°C "
                f"(yağış olasılığı %{daily['precipitation_probability_max'][1]})."
            )
        else:
            body = (
                f"Live Weather for {city_label} ({cur.get('time', '')}): "
                f"Condition: {desc} | Temp: {cur['temperature_2m']}°C (Feels like: {cur['apparent_temperature']}°C) | "
                f"Humidity: {cur['relative_humidity_2m']}% | Wind: {cur['wind_speed_10m']} km/h. "
                f"Today: {daily['temperature_2m_min'][0]}°C to {daily['temperature_2m_max'][0]}°C "
                f"(precip {daily['precipitation_probability_max'][0]}%). "
                f"Tomorrow: {daily['temperature_2m_min'][1]}°C to {daily['temperature_2m_max'][1]}°C "
                f"(precip {daily['precipitation_probability_max'][1]}%)."
            )
        return {
            "tool": "Canlı Hava Durumu",
            "title": f"Open-Meteo Canlı Hava Durumu ({city_label})",
            "body": body,
            "url": "https://open-meteo.com/",
            "standalone": not bool(re.search(r"\b(asgari|dolar|parti|anayasa|tarihi|nüfusu)\b", query, re.I)),
        }
    except Exception:
        return None


def try_currency_tool(query: str, lang: str = "tr") -> Optional[Dict[str, str]]:
    if not CURRENCY_TRIGGERS.search(query):
        return None
    try:
        req = urllib.request.Request("https://open.er-api.com/v6/latest/USD", headers={"User-Agent": "YZO205/5.1"})
        fx = json.loads(urllib.request.urlopen(req, timeout=4).read().decode("utf-8"))
        rates = fx.get("rates", {})
        usd_try = float(rates["TRY"])
        eur_try = usd_try / float(rates["EUR"])
        gbp_try = usd_try / float(rates["GBP"])
        updated = (fx.get("time_last_update_utc") or "")[:16]

        extra_calc = ""
        m_conv = re.search(r"(\d+(?:[.,]\d+)?)\s*(dolar|usd|euro|avro|eur|sterlin|pound|gbp|tl|try)", query, re.I)
        if m_conv:
            amt = float(m_conv.group(1).replace(",", "."))
            unit = m_conv.group(2).lower()
            if unit in ("dolar", "usd"):
                extra_calc = f" | Hesaplanan: {amt:g} USD = {amt * usd_try:,.2f} TL"
            elif unit in ("euro", "avro", "eur"):
                extra_calc = f" | Hesaplanan: {amt:g} EUR = {amt * eur_try:,.2f} TL"
            elif unit in ("sterlin", "pound", "gbp"):
                extra_calc = f" | Hesaplanan: {amt:g} GBP = {amt * gbp_try:,.2f} TL"
            elif unit in ("tl", "try"):
                extra_calc = f" | Hesaplanan: {amt:g} TL = {amt / usd_try:,.2f} USD | {amt / eur_try:,.2f} EUR"

        body = (
            f"Anlık Güncel Döviz Kurları (Güncelleme: {updated}): "
            f"1 USD (Dolar) = {usd_try:.2f} TL | 1 EUR (Euro) = {eur_try:.2f} TL | 1 GBP (Sterlin) = {gbp_try:.2f} TL"
            f"{extra_calc}"
        )
        has_extra_topic = bool(re.search(r"\b(asgari|ücret|altın|gram|çeyrek|borsa|enflasyon|faiz|haber|hava|parti)\b", query, re.I))
        return {
            "tool": "Anlık Döviz Kuru",
            "title": "ExchangeRate-API Canlı Döviz Kuru",
            "body": body,
            "url": "https://open.er-api.com/",
            "standalone": not has_extra_topic,
        }
    except Exception:
        return None


def try_url_reader_tool(query: str) -> Optional[Dict[str, str]]:
    """Sohbete yapıştırılan bir https:// linkinin içeriğini doğrudan okur ve özet/soru-cevap için modele verir."""
    m = URL_PATTERN.search(query)
    if not m:
        return None
    url = m.group(1).rstrip(".,);]")
    wiki_info = _extract_wiki_title_from_url(url)
    if wiki_info:
        w_lang, w_title = wiki_info
        passages = _fetch_full_wiki_passages(w_title, lang=w_lang)
        if passages:
            body = "\n".join(f"[{h}] {p}" for h, p in passages[:5])[:2600]
            return {
                "tool": "Link Okuyucu",
                "title": f"Wikipedia: {w_title}",
                "body": body,
                "url": url,
                "standalone": True,
            }
    paras = _fetch_web_page_passages(url)
    if paras:
        body = "\n".join(paras[:10])[:2600]
        return {
            "tool": "Link Okuyucu",
            "title": f"Web Sayfası ({_get_domain(url)})",
            "body": body,
            "url": url,
            "standalone": True,
        }
    return None


def extract_document_context(doc_text: str, doc_name: str, query: str, max_chars: int = 2600) -> str:
    """Yüklenen PDF/TXT belgesinden soruya en alakalı bölümleri BM25 ile seçer (0 ekstra RAM!)."""
    raw = (doc_text or "").strip()
    if not raw:
        return ""
    if len(raw) <= max_chars:
        return f"[Yüklenen Belge: {doc_name}]\n{raw}"

    # Paragraf veya 550 karakterlik bloklara böl
    paras = [p.strip() for p in re.split(r"\n\s*\n+", raw) if len(p.strip()) >= 40]
    if len(paras) < 4:
        paras = [raw[i : i + 550].strip() for i in range(0, len(raw), 500) if raw[i : i + 550].strip()]

    q_tokens = _tokenize_for_score(query)
    intro = paras[0][:550]
    scored = [(_score_passage(p, doc_name, q_tokens), idx, p[:600]) for idx, p in enumerate(paras[1:], start=1)]
    scored.sort(key=lambda x: x[0], reverse=True)

    chosen = [f"(Giriş) {intro}"]
    total = len(chosen[0])
    for _, _, p in scored:
        if total + len(p) > max_chars:
            continue
        chosen.append(p)
        total += len(p)
        if len(chosen) >= 5:
            break

    return f"[Yüklenen Belge: {doc_name}]\n" + "\n\n".join(chosen)


# ===================== DİL & NİYET ALGILAMA =====================

def get_today_str(lang: str = "tr") -> str:
    now = datetime.now()
    if lang == "tr":
        return f"{now.day} {TR_MONTHS[now.month]} {now.year}"
    return now.strftime("%B %d, %Y")


def detect_language(text: str) -> str:
    cleaned = URL_PATTERN.sub(" ", text or "")
    en_score = len(ENGLISH_WORDS.findall(cleaned))
    tr_word_score = len(TURKISH_WORDS.findall(cleaned))
    stripped = re.sub(
        r"\b(türkiye|i̇stanbul|istanbul|i̇zmir|izmir|ataturk|atatürk|erdoğan|erdogan)\b",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    tr_char_score = len(TURKISH_CHARS.findall(stripped))

    if tr_char_score > 0 and tr_word_score >= en_score:
        return "tr"
    if en_score > tr_word_score and tr_char_score == 0:
        return "en"
    if tr_word_score > en_score:
        return "tr"
    if en_score >= 2 and tr_word_score == 0:
        return "en"
    return "tr"


def should_use_rag(query: str) -> bool:
    q = (query or "").strip()
    if len(q) < 4:
        return False
    if CODE_OR_CREATIVE_PATTERNS.search(q):
        return False
    if re.search(r"%\s*\d+|\d+\s*[\+\-\*\/]\s*\d+", q) and not FRESHNESS_HINTS.search(q):
        return False
    if CHAT_ONLY_PATTERNS.search(q) and not FACTUAL_TRIGGERS.search(q):
        return False
    if FACTUAL_TRIGGERS.search(q):
        return True
    words = q.split()
    if len(words) <= 4 and "?" not in q:
        return False
    has_proper_noun = bool(re.search(r"(?<!^)\b[A-ZÇĞİÖŞÜ][a-zçğıöşü]{2,}", q))
    return has_proper_noun or ("?" in q and len(words) >= 4)


def _clean_query(query: str, lang: str) -> str:
    q = TR_FILLER.sub(" ", query) if lang == "tr" else EN_FILLER.sub(" ", query)
    q = re.sub(r"[?!.,;:]", " ", q)
    q = re.sub(r"\s+", " ", q).strip()
    return q if len(q) >= 2 else query.strip()


def _tokenize_for_score(text: str) -> List[str]:
    words = re.findall(r"[a-zA-ZçğıöşüÇĞİÖŞÜ0-9]{3,}", (text or "").lower())
    return [w for w in words if w not in STOPWORDS]


def _extract_bigrams(tokens: List[str]) -> List[str]:
    return [f"{tokens[i]} {tokens[i + 1]}" for i in range(len(tokens) - 1)]


def _normalize_url(url: str) -> str:
    u = urllib.parse.unquote(url or "").strip().rstrip("/").lower()
    u = re.sub(r"^https?://(www\.)?", "", u)
    return u


def _get_domain(url: str) -> str:
    try:
        host = urllib.parse.urlparse(url).netloc.lower()
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return ""


def _authority_boost(url: str) -> float:
    u = (url or "").lower()
    if ".gov.tr" in u or ".edu.tr" in u or "wikipedia.org" in u:
        return 1.35
    if any(d in u for d in TRUSTED_DOMAINS):
        return 1.2
    return 1.0


def _score_passage(text: str, title: str, query_tokens: List[str], url: str = "") -> float:
    if not query_tokens or len(text) < 35:
        return 0.0
    combined_low = title.lower() + " " + text.lower()
    p_words = _tokenize_for_score(text)
    t_words = _tokenize_for_score(title)
    if not p_words:
        return 0.0

    score = 0.0
    matched_unique = 0
    for qt in query_tokens:
        stem = qt[:5] if len(qt) >= 5 else qt
        exact_cnt = p_words.count(qt)
        stem_cnt = sum(1 for w in p_words if w.startswith(stem))
        title_hit = any(w.startswith(stem) for w in t_words)

        if exact_cnt > 0:
            score += 2.6 * (1.0 + math.log1p(exact_cnt))
            matched_unique += 1
        elif stem_cnt > 0:
            score += 1.7 * (1.0 + math.log1p(stem_cnt))
            matched_unique += 1
        if title_hit:
            score += 1.4

    if matched_unique == 0:
        return 0.0

    coverage = matched_unique / max(1, len(set(query_tokens)))
    score *= (0.4 + 1.1 * coverage)

    bigrams = _extract_bigrams(query_tokens)
    if bigrams:
        bigram_hits = sum(1 for bg in bigrams if bg in combined_low)
        if bigram_hits > 0:
            score += 6.5 * bigram_hits
        elif len(query_tokens) == 2 and matched_unique == 1:
            score *= 0.3

    q_years = set(re.findall(r"\b(18\d{2}|19\d{2}|20[0-2]\d)\b", " ".join(query_tokens)))
    p_years = set(re.findall(r"\b(18\d{2}|19\d{2}|20[0-2]\d)\b", combined_low))
    if q_years:
        if q_years & p_years:
            score += 5.0
        elif p_years:
            score *= 0.35
    else:
        if len(p_years) >= 3:
            score += 3.5
        elif len(p_years) >= 1:
            score += 1.0

    score *= _authority_boost(url)
    length_norm = 1.0 + 0.0004 * max(0, len(text) - 500)
    return score / length_norm


def expand_followup_query(query: str, history: Optional[List[Dict[str, str]]], lang: str) -> str:
    if not history or not FOLLOWUP_HINTS.match(query):
        return query
    prev_users = [m["content"] for m in history if m.get("role") == "user"]
    if not prev_users:
        return query
    last_user = prev_users[-1]
    if not should_use_rag(last_user):
        return query

    prev_topic = _clean_query(last_user, lang)
    cur_clean = _clean_query(query, lang)
    if prev_topic and prev_topic.lower() not in cur_clean.lower():
        topic_short = " ".join(prev_topic.split()[:5])
        return f"{topic_short} {cur_clean}".strip()
    return query


def split_subquestions(query: str) -> List[str]:
    parts = re.split(
        r"(?:\?\s+|\b(?:ayrıca|bir de|and also)\b|\s+ve\s+(?=(?:türkiye|güncel|hangi|kim|nerede|kaç|ne|202\d)))",
        query,
        flags=re.IGNORECASE,
    )
    cleaned = [p.strip(" ?.,;") for p in parts if len(p.strip(" ?.,;")) >= 10]
    return cleaned[:2] if len(cleaned) >= 2 else [query]


def _extract_wiki_title_from_url(url: str) -> Optional[Tuple[str, str]]:
    m = re.match(r"^https?://(tr|en)\.wikipedia\.org/wiki/([^#?]+)", url or "")
    if not m:
        return None
    lang, raw_title = m.group(1), m.group(2)
    title = urllib.parse.unquote(raw_title).replace("_", " ")
    if title.lower().startswith(("kategori:", "category:", "özel:", "special:", "dosya:", "file:")):
        return None
    return lang, title


def _fetch_full_wiki_passages(title: str, lang: str = "tr") -> List[Tuple[str, str]]:
    passages: List[Tuple[str, str]] = []
    try:
        url = f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
            {"action": "query", "prop": "extracts", "explaintext": 1, "redirects": 1, "titles": title, "format": "json", "utf8": 1}
        )
        req = urllib.request.Request(url, headers={"User-Agent": "YZO205-DeepRAG/5.1"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            pages = json.loads(resp.read().decode("utf-8")).get("query", {}).get("pages", {})

        full_text = ""
        for p in pages.values():
            full_text = (p.get("extract") or "").strip()
            if full_text:
                break
        if not full_text:
            return passages

        current_heading = "Özet"
        headings_list = []
        for ln in full_text.splitlines():
            s = ln.strip()
            if not s:
                continue
            if s.startswith("==") and s.endswith("=="):
                h = s.strip("= ").strip()
                if h.lower() in ("kaynakça", "dış bağlantılar", "ayrıca bakınız", "notlar", "references", "external links", "see also"):
                    break
                current_heading = h
                headings_list.append(h)
            elif len(s) >= 40:
                if len(s) > 1050:
                    cut = s[:1050]
                    last_dot = cut.rfind(". ")
                    s = cut[: last_dot + 1] if last_dot > 400 else cut
                passages.append((current_heading, s))

        if headings_list:
            toc_text = f"{title} ana başlıkları: " + ", ".join(headings_list[:20])
            passages.insert(0, ("İçindekiler", toc_text))

        is_list_page = bool(re.search(r"(listesi|list of|partiler|anayasalar|cumhurbaşkan|başbakan|illeri|nüfus|puan)", title, re.I))
        if is_list_page or len(passages) < 5:
            parse_url = f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
                {"action": "parse", "page": title, "prop": "text", "redirects": 1, "format": "json"}
            )
            req_p = urllib.request.Request(parse_url, headers={"User-Agent": "YZO205-DeepRAG/5.1"})
            with urllib.request.urlopen(req_p, timeout=5) as resp_p:
                p_html = json.loads(resp_p.read().decode("utf-8")).get("parse", {}).get("text", {}).get("*", "")
            if p_html:
                tbl = _WikiTableExtractor()
                tbl.feed(p_html)
                clean_entries = []
                for row in tbl.rows[1:22]:
                    cols = [c for c in row if len(c) >= 2 and (not c.isdigit() or len(c) == 4)]
                    if not cols:
                        continue
                    name = cols[0]
                    if len(name) < 3 or name.lower() in ("siyasi parti", "parti", "kısaltma", "sıra", "no"):
                        continue
                    extra = [c for c in cols[1:5] if len(c) <= 40]
                    entry = f"{name} ({', '.join(extra[:2])})" if extra else name
                    if entry not in clean_entries:
                        clean_entries.append(entry)
                if clean_entries:
                    summary = f"{title} (her satır ayrı bir kayıttır, komşu satırları karıştırma):\n" + "\n".join(
                        f"- {e}" for e in clean_entries[:15]
                    )
                    passages.insert(0, ("Ana Tablo", summary[:1300]))
    except Exception:
        pass
    return passages


def _fetch_web_page_passages(url: str) -> List[str]:
    if not url or not url.startswith(("http://", "https://")):
        return []
    if url.lower().endswith((".pdf", ".doc", ".docx", ".jpg", ".png", ".zip", ".mp4")):
        return []
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=3.5) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" not in ctype:
                return []
            raw_bytes = resp.read(200_000)
            charset = (resp.headers.get_content_charset() or "").lower()
            if charset:
                page_html = raw_bytes.decode(charset, errors="ignore")
            else:
                try:
                    page_html = raw_bytes.decode("utf-8")
                except UnicodeDecodeError:
                    page_html = raw_bytes.decode("cp1254", errors="ignore")

        parser = _TextExtractor()
        parser.feed(page_html)
        return [p[:650] for p in parser.get_paragraphs()[:30]]
    except Exception:
        return []


def _query_single_engine(engine: str, query: str, region: str, max_results: int) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    try:
        from ddgs import DDGS

        hits = DDGS(timeout=7).text(query, region=region, backend=engine, max_results=max_results)
        for h in hits or []:
            title = (h.get("title") or "").strip()
            body = re.sub(r"\s+", " ", (h.get("body") or "")).strip()
            url = (h.get("href") or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            if body or title:
                out.append({"title": title or _get_domain(url), "snippet": body[:500], "url": url, "source_type": engine})
    except Exception:
        pass
    return out


def _query_news_engine(query: str, region: str, lang: str, max_results: int = 4) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    try:
        from ddgs import DDGS

        hits = DDGS(timeout=7).news(query, region=region, max_results=max_results)
        for h in hits or []:
            title = (h.get("title") or "").strip()
            body = re.sub(r"\s+", " ", (h.get("body") or "")).strip()
            url = (h.get("url") or h.get("href") or "").strip()
            date = (h.get("date") or "")[:10]
            if not url.startswith(("http://", "https://")):
                url = ""
            if body:
                prefix = f"[{date}] " if date else ""
                out.append(
                    {
                        "title": f"{'Haber' if lang == 'tr' else 'News'}: {title}",
                        "snippet": f"{prefix}{body[:480]}",
                        "url": url,
                        "source_type": "news",
                    }
                )
    except Exception:
        pass
    return out


def _query_wikipedia_titles(query: str, lang: str, limit: int = 3) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    cleaned = _clean_query(query, lang)
    keywords = _tokenize_for_score(cleaned)
    if not keywords:
        return out
    try:
        search_url = f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
            {"action": "query", "list": "search", "srsearch": cleaned, "srlimit": limit + 2, "format": "json", "utf8": 1}
        )
        req = urllib.request.Request(search_url, headers={"User-Agent": "YZO205-DeepRAG/5.1"})
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        for item in data.get("query", {}).get("search", []):
            title = item["title"]
            t_low = title.lower()
            if not any((kw[:4] if len(kw) >= 4 else kw) in t_low for kw in keywords):
                continue
            url = f"https://{lang}.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}"
            out.append({"title": f"Wikipedia: {title}", "snippet": "", "url": url, "source_type": "wikipedia"})
            if len(out) >= limit:
                break
    except Exception:
        pass
    return out


def _run_web_rag_for_query(
    search_q: str,
    lang: str,
    max_chunks: int = 5,
    max_chars: int = 2600,
) -> Tuple[List[str], List[Dict[str, str]], int, float]:
    region = "tr-tr" if lang == "tr" else "us-en"
    needs_fresh = bool(FRESHNESS_HINTS.search(search_q))
    web_q = search_q
    if needs_fresh:
        year = datetime.now().year
        if str(year) not in web_q:
            web_q = f"{search_q} {year}"

    cleaned_q = _clean_query(search_q, lang)
    candidates: List[Dict[str, str]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=7) as pool:
        futs = [
            pool.submit(_query_single_engine, "google", web_q, region, 8),
            pool.submit(_query_single_engine, "bing", web_q, region, 8),
            pool.submit(_query_single_engine, "yahoo", web_q, region, 8),
            pool.submit(_query_wikipedia_titles, search_q, lang, 3),
        ]
        if cleaned_q.lower() != web_q.lower():
            futs.append(pool.submit(_query_single_engine, "google", cleaned_q, region, 6))
            futs.append(pool.submit(_query_single_engine, "bing", cleaned_q, region, 6))
        if needs_fresh:
            futs.insert(0, pool.submit(_query_news_engine, search_q, region, lang, 4))
        for fut in futs:
            candidates.extend(fut.result() or [])

    unique_sources: List[Dict[str, str]] = []
    seen_norm = set()
    stale_pattern = re.compile(r"(eski[_ -]|kapatılan|former[_ -]|defunct|historical)", re.I)
    for c in candidates:
        u = c.get("url", "")
        t = c.get("title", "")
        if needs_fresh and (stale_pattern.search(urllib.parse.unquote(u)) or stale_pattern.search(t)):
            continue
        norm = _normalize_url(u)
        if norm and norm in seen_norm:
            continue
        if norm:
            seen_norm.add(norm)
        unique_sources.append(c)

    if not unique_sources:
        return [], [], 0, 0.0

    q_tokens = _tokenize_for_score(_clean_query(search_q, lang))
    evidence_pool: List[Dict[str, object]] = []

    def _deep_read(src: Dict[str, str]) -> List[Dict[str, object]]:
        url = src.get("url", "")
        title = src.get("title", "Kaynak")
        snippet = src.get("snippet", "")
        domain = _get_domain(url)
        items = []

        if len(snippet) >= 55 and snippet.lower().strip() != title.lower().strip():
            sc = _score_passage(snippet, title, q_tokens, url)
            if src.get("source_type") == "news":
                sc += 2.5
            items.append({"score": sc, "title": title, "url": url, "domain": domain, "text": snippet})

        wiki_info = _extract_wiki_title_from_url(url)
        if wiki_info:
            w_lang, w_title = wiki_info
            for heading, para in _fetch_full_wiki_passages(w_title, lang=w_lang):
                labeled = f"[{heading}] {para}"
                sc = _score_passage(labeled, w_title, q_tokens, url)
                if heading in ("Özet", "İçindekiler", "Ana Tablo") and sc >= 2.0:
                    sc += 5.0
                items.append({"score": sc, "title": f"Wikipedia: {w_title}", "url": url, "domain": domain, "text": labeled})
        elif url and src.get("source_type") != "news":
            for para in _fetch_web_page_passages(url):
                if len(para) >= 60 and para.lower().strip() != title.lower().strip():
                    sc = _score_passage(para, title, q_tokens, url)
                    items.append({"score": sc, "title": title, "url": url, "domain": domain, "text": para})
        return items

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        for batch in pool.map(_deep_read, unique_sources[:12]):
            evidence_pool.extend(batch)

    for src in unique_sources[12:]:
        snippet = src.get("snippet", "")
        if len(snippet) >= 55:
            url = src.get("url", "")
            title = src.get("title", "Kaynak")
            sc = _score_passage(snippet, title, q_tokens, url)
            evidence_pool.append({"score": sc, "title": title, "url": url, "domain": _get_domain(url), "text": snippet})

    evidence_pool.sort(key=lambda x: x["score"], reverse=True)
    top_score = float(evidence_pool[0]["score"]) if evidence_pool else 0.0

    selected_chunks: List[str] = []
    selected_sources: List[Dict[str, str]] = []
    seen_source_urls = set()
    seen_texts = set()
    url_counts: Dict[str, int] = {}
    domain_counts: Dict[str, int] = {}
    total_chars = 0

    for item in evidence_pool:
        if item["score"] <= 0.1 and selected_chunks:
            break
        u = str(item["url"])
        norm_u = _normalize_url(u)
        dom = item["domain"] or "other"
        if norm_u and url_counts.get(norm_u, 0) >= 2:
            continue
        dom_cap = 3 if "wikipedia.org" in dom else 2
        if domain_counts.get(dom, 0) >= dom_cap:
            continue
        txt_key = str(item["text"])[:75].lower()
        if txt_key in seen_texts:
            continue
        piece = f"{item['title']}: {item['text']}"
        if total_chars + len(piece) > max_chars and selected_chunks:
            continue

        selected_chunks.append(piece)
        seen_texts.add(txt_key)
        if norm_u:
            url_counts[norm_u] = url_counts.get(norm_u, 0) + 1
        domain_counts[dom] = domain_counts.get(dom, 0) + 1
        total_chars += len(piece)

        if u and norm_u not in seen_source_urls:
            seen_source_urls.add(norm_u)
            selected_sources.append({"title": str(item["title"]), "url": u})
        if len(selected_chunks) >= max_chunks:
            break

    return selected_chunks, selected_sources, len(unique_sources), top_score


def retrieve_context(
    query: str,
    history: Optional[List[Dict[str, str]]] = None,
    use_rag: bool = True,
    doc_text: str = "",
    doc_name: str = "",
    max_chars: int = 2800,
) -> Tuple[str, List[Dict[str, str]], Dict[str, object]]:
    t0 = time.time()
    lang = detect_language(query)
    tools_used: List[str] = []
    tool_chunks: List[str] = []
    sources: List[Dict[str, str]] = []
    skip_web_rag = False

    # 0) Yüklenmiş PDF/TXT belgesi varsa öncelikle belgeden kanıt çek!
    if doc_text and doc_text.strip():
        doc_ctx = extract_document_context(doc_text, doc_name or "Belge", query, max_chars=2400)
        if doc_ctx:
            tools_used.append(f"Belge: {doc_name or 'PDF/TXT'}")
            tool_chunks.append(doc_ctx)
            skip_web_rag = True

    # 1) Canlı araçları paralel kontrol et (URL okuyucu, Hesap Makinesi, Döviz, Hava Durumu)
    if not skip_web_rag:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            f_url = pool.submit(try_url_reader_tool, query) if use_rag else None
            f_calc = pool.submit(try_calculator_tool, query)
            f_fx = pool.submit(try_currency_tool, query, lang) if use_rag else None
            f_wx = pool.submit(try_weather_tool, query, lang) if use_rag else None
            for fut in (f_url, f_calc, f_fx, f_wx):
                if fut is None:
                    continue
                res = fut.result()
                if res:
                    tools_used.append(res["tool"])
                    tool_chunks.append(f"{res['title']}: {res['body']}")
                    if res.get("url"):
                        sources.append({"title": res["title"], "url": res["url"]})
                    if res.get("standalone"):
                        skip_web_rag = True

    if skip_web_rag and tool_chunks:
        numbered = [f"[{i}] {c}" for i, c in enumerate(tool_chunks, start=1)]
        meta = {
            "search_query": query,
            "tools_used": tools_used,
            "scanned_count": len(tool_chunks),
            "selected_count": len(tool_chunks),
            "unique_domains": len(sources),
            "elapsed_s": round(time.time() - t0, 2),
        }
        return "\n\n".join(numbered), sources, meta

    if not use_rag or (not should_use_rag(query) and not tool_chunks):
        return "", [], {"search_query": "", "tools_used": tools_used, "scanned_count": 0, "selected_count": 0, "unique_domains": 0, "elapsed_s": 0.0}

    # 2) Çoklu kaynak Web + Wikipedia Derin Araştırma
    search_q = expand_followup_query(query, history, lang)
    sub_qs = split_subquestions(search_q)
    web_chunks: List[str] = []
    total_scanned = 0
    best_top_score = 0.0

    if len(sub_qs) == 2:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_run_web_rag_for_query, sub_qs[0], lang, 3, max_chars // 2)
            f2 = pool.submit(_run_web_rag_for_query, sub_qs[1], lang, 3, max_chars // 2)
            for chunks, srcs, sc_cnt, top_sc in (f1.result(), f2.result()):
                web_chunks.extend(chunks)
                sources.extend(srcs)
                total_scanned += sc_cnt
                best_top_score = max(best_top_score, top_sc)
    else:
        chunks, srcs, sc_cnt, top_sc = _run_web_rag_for_query(search_q, lang, 5, max_chars)
        web_chunks.extend(chunks)
        sources.extend(srcs)
        total_scanned += sc_cnt
        best_top_score = top_sc

        if lang == "tr" and (len(web_chunks) < 2 or best_top_score < 6.0):
            en_chunks, en_srcs, en_cnt, _ = _run_web_rag_for_query(search_q, "en", 3, 1400)
            if en_chunks:
                tools_used.append("TR→EN Global Köprü")
                web_chunks.extend(en_chunks)
                sources.extend(en_srcs)
                total_scanned += en_cnt

    all_chunks = tool_chunks + web_chunks
    if not all_chunks:
        return "", [], {"search_query": search_q, "tools_used": tools_used, "scanned_count": total_scanned, "selected_count": 0, "unique_domains": 0, "elapsed_s": round(time.time() - t0, 2)}

    numbered = [f"[{i}] {c}" for i, c in enumerate(all_chunks[:6], start=1)]
    dedup_sources: List[Dict[str, str]] = []
    seen_u = set()
    domains = set()
    for s in sources:
        nu = _normalize_url(s.get("url", ""))
        if nu and nu not in seen_u:
            seen_u.add(nu)
            dedup_sources.append(s)
            domains.add(_get_domain(s.get("url", "")))

    meta = {
        "search_query": " | ".join(sub_qs),
        "tools_used": tools_used,
        "scanned_count": total_scanned + len(tool_chunks),
        "selected_count": len(numbered),
        "unique_domains": len(domains),
        "elapsed_s": round(time.time() - t0, 2),
    }
    return "\n\n".join(numbered), dedup_sources, meta


# ===================== CEVAP TEMİZLİĞİ & PROMPT =====================

EMOJI_SPAM_RE = re.compile(r"(?:[\U0001F300-\U0001FAFF\u2600-\u27BF][\uFE0F\u200D]?){4,}")


def has_emoji_spam(text: str) -> bool:
    return bool(EMOJI_SPAM_RE.search(text or ""))


def clean_model_reply(reply: str) -> str:
    text = (reply or "").strip()
    for marker in STOP_STRINGS:
        idx = text.find(marker.strip())
        if idx > 15:
            text = text[:idx].strip()
    m_em = EMOJI_SPAM_RE.search(text)
    if m_em:
        text = text[: m_em.start()].strip()
    text = re.sub(r"(\n\s*\*\*\s*)+$", "", text).strip()
    return text


def sanitize_chat_messages(
    system_prompt: str,
    history: List[Dict[str, str]],
    max_messages: int = 9,
) -> List[Dict[str, str]]:
    cleaned: List[Dict[str, str]] = []
    for m in history[-max_messages:]:
        role = m.get("role")
        content = (m.get("content") or "").strip()
        if role not in ("user", "assistant") or not content:
            continue
        if not cleaned and role != "user":
            continue
        if cleaned and cleaned[-1]["role"] == role:
            cleaned[-1]["content"] += "\n" + content
        else:
            cleaned.append({"role": role, "content": content})
    return [{"role": "system", "content": system_prompt}] + cleaned


def build_gemma2_prompt(messages: List[Dict[str, str]]) -> str:
    """YTÜ COSMOS Turkish-Gemma-9b-v0.1 ile birebir uyumlu Gemma-2 chat şablonu."""
    parts = []
    for m in messages:
        role = m["role"]
        gemma_role = "model" if role == "assistant" else role
        parts.append(f"<start_of_turn>{gemma_role}\n{m['content']}<end_of_turn>\n")
    parts.append("<start_of_turn>model\n")
    return "".join(parts)


MODE_INSTRUCTIONS_TR = {
    "normal": "",
    "academic": " Üslup: Ciddi, nesnel, akademik ve kaynak odaklı bir dil kullan.",
    "coder": " Üslup: Kıdemli yazılım mühendisi gibi net, temiz, çalışır kod örnekleri ve kısa teknik açıklamalar ver.",
    "concise": " Üslup: Son derece kısa, öz ve doğrudan (en fazla 2-3 cümle veya kısa madde) cevap ver.",
}

MODE_INSTRUCTIONS_EN = {
    "normal": "",
    "academic": " Style: Use a formal, rigorous, academic tone.",
    "coder": " Style: Act as a senior software engineer—provide clean, working code and crisp explanations.",
    "concise": " Style: Keep answers ultra-brief and direct (2-3 sentences max).",
}


def build_system_prompt(lang: str, context: str = "", mode: str = "normal") -> str:
    today = get_today_str(lang)
    mode_hint = (MODE_INSTRUCTIONS_TR if lang == "tr" else MODE_INSTRUCTIONS_EN).get(mode, "")
    if lang == "tr":
        if context:
            return (
                f"Arka plan tarih bilgisi: {today} (kullanıcı sormadıkça 'Bugün ... tarihidir' diyerek söze başlama). "
                "Sen hem Türkçe hem İngilizceyi kusursuz, doğal ve akıcı konuşan zeki ve güvenilir bir yapay zeka asistanısın."
                f"{mode_hint}\n"
                "KURALLAR:\n"
                "1. YALNIZCA doğal, dil bilgisi ve hal ekleri hatasız, kusursuz Türkçe ile cevap ver.\n"
                "2. Kullanıcının üslubuna ve hitabına birebir uyum sağla: kullanıcı 'sen / abi / kanka / cano' gibi samimi "
                "konuşuyorsa sen de 'sen' diliyle samimi yanıtla, 'siz' derse 'siz' kullan; 'tek cümlede', '3 maddede', 'kısaca' "
                "gibi biçim isteklerini harfiyen uygula.\n"
                "3. Aşağıda canlı araçlardan (hava durumu, anlık döviz, hesap makinesi, link/belge okuyucu) ve çoklu web/Wikipedia "
                "taramasından elde edilmiş doğrulanmış kanıtlar yer alıyor. Önce sorunun EN ÖNEMLİ ve ANA yanıtını eksiksiz ver; "
                "tüm kaynakları çapraz kontrol et; farklı yer, dönem veya olayları karıştırma; kaynaklarda geçmeyen sayı veya tarih uydurma!\n"
                "4. Tek mesajda art arda 3-4 soru yığma (en fazla 1 doğal soru sor), emojiyi abartma (en fazla 1-2 emoji) ve "
                "cevabın bitince ekstra dipnot eklemeden doğrudan dur.\n\n"
                "### Doğrulanmış Canlı Veriler ve Kanıtlar:\n"
                + context
            )
        return (
            f"Arka plan tarih bilgisi: {today} (kullanıcı sormadıkça tarihi cümle başında söyleme). "
            "Sen sıcakkanlı, zeki, esprili ve kusursuz Türkçe konuşan bir yapay zeka sohbet asistanısın."
            f"{mode_hint}\n"
            "KURALLAR:\n"
            "1. YALNIZCA doğal, dil bilgisi ve hal ekleri hatasız Türkçe ile cevap ver.\n"
            "2. Kullanıcının hitabına birebir uyum sağla: kullanıcı 'sen / abi / kanka / cano' gibi samimi konuşuyorsa "
            "sen de 'sen' diliyle samimi ve içten konuş ('siz' diye resmiyete kaçma); kullanıcı resmiyse resmi ol.\n"
            "3. Tek mesajda 3-4 soru birden sorma (en fazla 1 doğal takip sorusu sor), emojiyi abartma (en fazla 1-2 emoji) "
            "ve cevabın bitince doğal biçimde dur."
        )
    else:
        if context:
            return (
                f"Background date: {today} (do not announce today's date unless asked). "
                "IMPORTANT: The user's latest message is in ENGLISH. You MUST respond strictly in natural, fluent ENGLISH ONLY "
                f"(never reply in Turkish even if earlier messages were in Turkish).{mode_hint}\n"
                "RULES:\n"
                "1. Match the user's tone and strictly obey all format/length instructions.\n"
                "2. Rely strictly on the verified live tool outputs, documents, and multi-source evidence below; never mix up eras, "
                "places, or numbers, and never fabricate details.\n"
                "3. Keep answers clear, well-structured, and stop cleanly once finished.\n\n"
                "### Verified Live Data & Evidence:\n"
                + context
            )
        return (
            f"Background date: {today} (do not announce the date unless asked). "
            "IMPORTANT: The user's latest message is in ENGLISH. You MUST respond strictly in natural, fluent ENGLISH ONLY "
            f"(do NOT reply in Turkish even if earlier turns were in Turkish).{mode_hint}\n"
            "Be genuinely warm, conversational, adapt smoothly to the user's tone and instructions, and stop cleanly once finished."
        )
