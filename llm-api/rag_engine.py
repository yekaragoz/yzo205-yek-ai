import ast
import concurrent.futures
import html
import json
import logging
import math
import operator
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from decimal import Decimal, getcontext
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Dict, List, Optional, Tuple

_rag_log = logging.getLogger("yekai.rag")
if not _rag_log.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(levelname)s [%(name)s] %(message)s"))
    _rag_log.addHandler(_h)
    _rag_log.setLevel(logging.INFO)


def _load_dotenv_keys() -> None:
    """Opsiyonel .env dosyasından API anahtarlarını (TAVILY_API_KEY, SERPER_API_KEY, BRAVE_API_KEY) sessizce yükler."""
    candidates = [
        os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"),
        os.path.join(os.getcwd(), ".env"),
    ]
    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for raw_line in fh:
                    ln = raw_line.strip()
                    if not ln or ln.startswith("#") or "=" not in ln:
                        continue
                    k, v = ln.split("=", 1)
                    k = k.strip()
                    v = v.strip().strip('"').strip("'")
                    if k in ("TAVILY_API_KEY", "SERPER_API_KEY", "BRAVE_API_KEY") and v:
                        os.environ.setdefault(k, v)
        except Exception:
            pass


_load_dotenv_keys()


def get_rag_init_banner() -> str:
    """Aktif RAG arama motorlarını tek satır teşhis logu olarak döndürür."""
    tavily_on = bool(os.getenv("TAVILY_API_KEY", "").strip())
    serper_on = bool(os.getenv("SERPER_API_KEY", "").strip())
    return (
        f"[RAG INIT] Tavily: {'AKTİF' if tavily_on else 'PASİF'} | "
        f"Serper: {'AKTİF' if serper_on else 'PASİF'} | RSS+Wiki: AKTİF"
    )

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None

TRT_TZ = timezone(timedelta(hours=3))

TR_MONTHS = [
    "", "Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
    "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık",
]
TR_MONTHS_SHORT = [
    "", "Oca", "Şub", "Mar", "Nis", "May", "Haz",
    "Tem", "Ağu", "Eyl", "Eki", "Kas", "Ara",
]
TR_WEEKDAYS = [
    "Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar",
]
TR_WEEKDAYS_SHORT = ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"]
EN_WEEKDAYS = [
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
]

_LIVE_TIME_LOCK = threading.Lock()
_LIVE_TIME_OFFSET_S: float = 0.0
_LIVE_TIME_LAST_SYNC: float = 0.0
_LIVE_TIME_SYNCED: bool = False
_LIVE_TIME_SOURCE: str = "Sistem Saati"
_LIVE_TIME_TTL_S: float = 1800.0


def _fetch_online_utc_timestamp() -> Tuple[Optional[float], str]:
    """İnternetten gerçek zamanlı UTC zaman damgası çeker (WSL2/konteyner saat kaymalarını sıfırlar)."""
    # 1) Google HTTP Date başlığı (~40 ms, ultra güvenilir)
    try:
        req = urllib.request.Request(
            "https://www.google.com/generate_204",
            method="HEAD",
            headers={"User-Agent": "YEK-AI-TimeSync/1.0"},
        )
        t_req = time.time()
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            date_hdr = resp.headers.get("Date")
            if date_hdr:
                dt = parsedate_to_datetime(date_hdr)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                rtt_half = (time.time() - t_req) / 2.0
                return dt.timestamp() + rtt_half, "Canlı İnternet Saati (UTC/TSİ)"
    except Exception:
        pass

    # 2) Cloudflare trace (~50 ms, saniyenin binde biri hassasiyetinde)
    try:
        req = urllib.request.Request(
            "https://cloudflare.com/cdn-cgi/trace",
            headers={"User-Agent": "YEK-AI-TimeSync/1.0"},
        )
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            body = resp.read().decode("utf-8", errors="ignore")
            m = re.search(r"^ts=([0-9]+(?:\.[0-9]+)?)", body, re.MULTILINE)
            if m:
                return float(m.group(1)), "Canlı İnternet Saati (Cloudflare)"
    except Exception:
        pass

    # 3) TimeAPI JSON yedeği
    try:
        req = urllib.request.Request(
            "https://timeapi.io/api/time/current/zone?timeZone=UTC",
            headers={"User-Agent": "YEK-AI-TimeSync/1.0"},
        )
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            dt_s = data.get("dateTime")
            if dt_s:
                dt = datetime.fromisoformat(dt_s.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.timestamp(), "Canlı İnternet Saati (TimeAPI)"
    except Exception:
        pass

    return None, "Sistem Saati"


def _ensure_live_time_synced(force: bool = False) -> None:
    global _LIVE_TIME_OFFSET_S, _LIVE_TIME_LAST_SYNC, _LIVE_TIME_SYNCED, _LIVE_TIME_SOURCE
    now_mono = time.monotonic()
    if not force and _LIVE_TIME_LAST_SYNC > 0 and (now_mono - _LIVE_TIME_LAST_SYNC) < _LIVE_TIME_TTL_S:
        return
    with _LIVE_TIME_LOCK:
        now_mono = time.monotonic()
        if not force and _LIVE_TIME_LAST_SYNC > 0 and (now_mono - _LIVE_TIME_LAST_SYNC) < _LIVE_TIME_TTL_S:
            return
        remote_ts, src = _fetch_online_utc_timestamp()
        _LIVE_TIME_LAST_SYNC = time.monotonic()
        if remote_ts is not None:
            _LIVE_TIME_OFFSET_S = remote_ts - time.time()
            _LIVE_TIME_SYNCED = True
            _LIVE_TIME_SOURCE = src


def get_live_now(tz=TRT_TZ, sync_if_stale: bool = True) -> datetime:
    if sync_if_stale:
        _ensure_live_time_synced(force=False)
    live_utc_ts = time.time() + (_LIVE_TIME_OFFSET_S if _LIVE_TIME_SYNCED else 0.0)
    return datetime.fromtimestamp(live_utc_ts, tz=tz)


def get_live_time_payload(force_sync: bool = False) -> Dict[str, object]:
    if force_sync:
        _ensure_live_time_synced(force=True)
    now = get_live_now(TRT_TZ, sync_if_stale=True)
    return {
        "unix_ms": int(now.timestamp() * 1000),
        "iso": now.isoformat(),
        "date_tr": f"{now.day} {TR_MONTHS[now.month]} {now.year}",
        "date_short_tr": f"{now.day} {TR_MONTHS_SHORT[now.month]} {now.year}",
        "weekday_tr": TR_WEEKDAYS[now.weekday()],
        "weekday_short_tr": TR_WEEKDAYS_SHORT[now.weekday()],
        "time_tr": now.strftime("%H:%M:%S"),
        "time_hm": now.strftime("%H:%M"),
        "tz": "TSİ (UTC+3)",
        "synced": bool(_LIVE_TIME_SYNCED),
        "source": _LIVE_TIME_SOURCE,
    }

getcontext().prec = 60
if hasattr(sys, "set_int_max_str_digits"):
    sys.set_int_max_str_digits(25000)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36 YZO205-DeepRAG/5.1"
    ),
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
}
WIKI_USER_AGENT = "YEK-AI-YZO205/2.0 (https://huggingface.co/yekaragoz; university-project)"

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

SELF_OR_META_CHAT_RE = re.compile(
    r"\b(sen\s+kimsin|kendini\s+tanıt|adın\s+ne(?:dir)?|ismin\s+ne(?:dir)?|senin\s+adın|senin\s+ismin|"
    r"hangi\s+model\w*|hangi\s+yapay\s+zeka|seni\s+kim\s+(?:yaptı|yapti|geliştirdi|gelistirdi|eğitti|egitti)|"
    r"who\s+are\s+you|what\s+is\s+your\s+name|which\s+model|what\s+model|introduce\s+yourself|"
    r"seni\s+sev\w*|seni\s+likel\w*|seni\s+beğen\w*|seni\s+begen\w*|"
    r"atıyorsun|atiyorsun|yazıyorsun|yaziyorsun|gönderiyorsun|gonderiyorsun|söylüyorsun|soyluyorsun|"
    r"konuşuyorsun|konusuyorsun|saçmalıyorsun|sacmaliyorsun|kafayı\s+yedin|kafayi\s+yedin)\b",
    re.IGNORECASE,
)

CHAT_ONLY_PATTERNS = re.compile(
    r"\b(merhaba|selam|selamlar|selamünaleyküm|selam[üu]n?\s*aleyk[üu]m|esselam\w*|aleyk[üu]m\s*selam|berekat\w*|"
    r"slm|hey|hi|hello|günaydın|tünaydın|iyi akşamlar|iyi geceler|hoş geldin|"
    r"nasılsın|nasilsin|naber|ne haber|ne yapıyorsun|napıyorsun|napiyorsun|keyfin nasıl|keyifler nasıl|"
    r"iyiyim|iyi misin|teşekkür|teşekkürler|sağ ol|sağol|eyvallah|rica ederim|"
    r"how are you|how's it going|what's up|wassup|good morning|good evening|good night|my old friend|"
    r"thanks|thank you|görüşürüz|bay|bye|hoşça kal|kendine iyi bak|"
    r"sen kimsin|kendini tanıt|adın ne|adın nedir|ismin ne|ismin nedir|who are you|what is your name|introduce yourself|"
    r"sohbet|sohbet edelim|konuşalım|canım sıkıldı|canım sıkılıyor|yoruldum|moralim bozuk|mutluyum|"
    r"fıkra anlat|şaka yap|espri yap|tell me a joke|let's chat|talk to me|"
    r"sence|fikrin ne|fikrini|ne düşünüyorsun|yorumun ne|in your opinion|what do you think|"
    r"aferin|helal|tebrik|tebrikler|bravo|doğru cevap|yanlış cevap|neden türkçe|neden ingilizce|"
    r"niye türkçe|niye ingilizce|türkçe konuş|ingilizce konuş|türkçe cevap|ingilizce cevap|"
    r"devam ediyorsun|cevap veriyorsun|correct reply|good job|well done|congrats|congratulations|"
    r"speak english|speak turkish|reply in english|answer in english)\b",
    re.IGNORECASE,
)

FACTUAL_TRIGGERS = re.compile(
    r"\b(nedir|nelerdir|nerede|nerededir|nerde|nerdedir|neresi|nerelidir|kimdir|kimler\w*|kimmiş|kimmis|"
    r"kaçtır|kaç\s+lira|kaç\s+tl|kaç\s+dolar|ne\s+kadar|ne\s+işe\s+yarar|ne\s+ise\s+yarar|ne\s+demek|ne\s+anlama\s+gelir|"
    r"nasıl\s+(?:çalışır|calisir|yapılır|yapilir|oluşur|olusur|kurulur|oldu)|"
    r"kaç\s+(?:metre|km|nüfus|tane|adet|yıl|yil|gün|gun|ay|saat|kişi|kisi|il|ilçe|ilce|bölge|bolge|ülke|ulke|oyuncu|bölüm|bolum|sezon|kat|yaş\w*)|"
    r"ne\s+oldu|neler\s+oldu|ne\s+var|ne\s+dedi|kim\s+kazandı|kim\s+oldu|kim\s+kurdu|kim\s+yazdı|kim\s+yaptı|kim\s+buldu|"
    r"nasıldı|nasildi|bilir\s+misin|biliyor\s+musun|duydun\s+mu|tanıyor\s+musun|çıktı\s+mı|yayınlandı\s+mı|vizyona\s+girdi|"
    r"ne\s+zaman|hangi\s+(?:yılda|yilda|yıl|yil|ilde|bölgede|bolgede|ülkede|ulkede|şehirde|sehirde|takımda|takimda|tarihte)|"
    r"tarihi|tarihçe\w*|biyografi\w*|başkenti|yüksekliği|yüzölçümü|nüfus\w*|plaka\w*|servet\w*|nereli|yaşıyor\s+mu|öldü\s+mü|"
    r"en\s+(?:büyük|buyuk|küçük|kucuk|uzun|yüksek|yuksek|hızlı|hizli|zengin|kalabalık|kalabalik|eski|yeni|derin|soğuk|sıcak)|"
    r"karakter\w*|oyuncu\w*|yönetmen\w*|yonetmen\w*|yazar\w*|şair\w*|kurucu\w*|ceo|meşhur|meshur|yemekleri|gezilecek|hakkında\s+bilgi|bilgi\s+ver|"
    r"anayasa\w*|parti\w*|seçim\w*|başkan\w*|cumhurbaşkan\w*|bakan\w*|rektör\w*|teknik\s+direktör\w*|"
    r"güncel\w*|haber\w*|son\s+dakika|az\s+önce|gündem\w*|fiyat\w*|dolar\w*|euro|avro|sterlin|altın\w*|gümüş\w*|"
    r"bitcoin|btc|ethereum|eth|kripto\w*|borsa\w*|deprem\w*|sarsıntı\w*|puan\s+durumu|maç\w*|skor\w*|kadro\w*|ilk\s*11\w*|gol\w*|transfer\w*|şampiyon\w*|"
    r"asgari\s+ücret|enflasyon\w*|faiz\w*|hava\s+durumu|hava\s+nasıl|hava\s+nasil|kaç\s+derece|kac\s+derece|yağmur\w*|"
    r"dağı|geçidi|suyu|çayı|kalesi|türbesi|kümbet\w*|camii|camisi|müzesi|sarayı|üniversitesi|köprüsü|boğazı|adası|ovası|vadisi|nehri|gölü|denizi|ülkesi|şehri|ilçesi|köyü|"
    r"savaşı|antlaşması|fethi|devrimi|padişahı|sultanı|imparatorluğu|kuralı|teorisi|yasası|özellikleri|"
    r"202[0-9]|19[0-9]{2}|18[0-9]{2}|"
    r"what\s+is|what\s+are|where\s+is|where\s+are|who\s+is|who\s+was|when\s+was|when\s+did|how\s+tall|how\s+many|how\s+does|"
    r"do\s+you\s+know|have\s+you\s+heard|did\s+.*\s+release|what\s+happened|"
    r"how\s+much|how\s+old|capital\s+of|president\s+of|latest|current|breaking|news|price|score|winner|history\s+of|explain|weather|earthquake|bitcoin|crypto|gold\s+price)\b",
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
    r"\b(merhaba|selam|selamlar|selamünaleyküm|esselam\w*|aleyk[üu]m|berekat\w*|günaydın|gunaydin|nasılsın|nasilsin|naber|iyiyim|evet|hayır|hayir|tamam|"
    r"nedir|nerede|nerededir|nerde|nerdedir|nasıl|nasil|neden|niçin|nicin|niye|kimdir|kim|hangi|kaç|kac|kaçtır|kactir|kaçta|"
    r"bana|sana|ona|ben|sen|biz|siz|bize|size|benim|senin|bizim|sizin|bunu|şunu|sunu|onu|"
    r"söyler|misin|mısın|musun|müsün|misiniz|mısınız|değil|degil|var|yok|"
    r"nelerdir|hakkında|hakkinda|ne zaman|başkenti|baskenti|partileri|dağı|dagi|geçidi|gölü|şehri|ülkesi|anayasalar|anayasa|"
    r"bir|ve|ile|için|icin|olan|neler|peki|kanka|dostum|hocam|hoca|abi|abla|kardeş|kardes|olm|lan|ya|be|"
    r"lütfen|lutfen|anlat|açıkla|acikla|özetle|ozetle|güncel|guncel|şu an|su an|bugün|bugun|yarın|yarin|dün|dun|"
    r"soğuk|soguk|sıcak|sicak|hava|derece|dolar|euro|asgari|ücret|ucret|sohbet|saat|tarih|kuru|altin|deprem|puan|durumu|kadro\w*|mac|maci|maclar|maclari|maç\w*|skor\w*|"
    r"güzel|guzel|harika|süper|super|çok|cok|daha|ama|fakat|çünkü|cunku|olur|olmaz|oldu|yap|yaz|söyle|soyle|"
    r"bence|mesela|zaten|falan|filan|yani|şimdi|simdi|sonra|önce|once|burda|burada|orda|orada|"
    r"böyle|boyle|şöyle|soyle|öyle|oyle|şey|sey|bişey|bisey|kadar|hâlâ|hala|gene|yine|başka|baska|"
    r"belge|dosya|makale|proje|ödev|odev|ders|sınav|sinav|soru|cevap|hata|sorun|çözüm|cozum|bu|şu|su)\b",
    re.IGNORECASE,
)
TURKISH_SUFFIXES = re.compile(
    r"\b[a-zçğıöşü]{3,}(?:yorum|yorsun|yoruz|iyor|ıyor|uyor|üyor|ecek|acak|eceğim|acağım|ecegim|acagim|"
    r"leri|ları|lere|lara|lerin|ların|mıyor|miyor|muyor|müyor|medim|madım|mısın|misin|musun|müsün|"
    r"misiniz|mısınız|siniz|sınız|sunuz|sünüz|dım|dim|dum|düm|tım|tim|tum|tüm)\b",
    re.IGNORECASE,
)
ENGLISH_WORDS = re.compile(
    r"\b(hello|hi|hey|greetings|bro|dude|mate|buddy|sir|man|guy|my|your|his|her|our|their|friend|old|new|good|bad|great|fine|well|"
    r"thanks|thank|please|sorry|yes|no|yeah|yep|nope|maybe|sure|cool|nice|chill|funny|crazy|wild|tired|bored|happy|sad|cheers|"
    r"correct|right|wrong|true|false|reply|answer|response|congrats|congratulations|congrulations|"
    r"awesome|amazing|perfect|excellent|wonderful|fantastic|brilliant|interesting|totally|honestly|basically|literally|"
    r"english|turkish|speak|language|question|problem|mistake|change|switch|stop|continue|again|"
    r"try|check|work|working|broken|fixed|best|worst|big|small|long|short|easy|hard|wait|hold|listen|"
    r"first|last|next|back|world|people|life|movie|music|game|book|food|water|city|country|history|story|dream|"
    r"science|math|computer|software|learning|artificial|intelligence|message|goodbye|bye|welcome|football|soccer|match|team|goal|win|lost|cup|"
    r"what|where|who|how|why|when|which|is|are|was|were|am|be|been|being|"
    r"the|of|and|in|to|for|from|with|without|on|at|by|as|or|but|so|if|then|because|not|between|during|before|after|under|over|through|"
    r"have|has|had|will|would|could|should|must|can|do|does|did|"
    r"i|you|he|she|it|we|they|me|him|us|them|this|that|these|those|here|there|"
    r"explain|tell|about|write|function|translate|summarize|summary|define|describe|compare|calculate|compute|solve|convert|"
    r"capital|president|rector|university|founder|author|director|briefly|detail|details|example|examples|list|step|steps|poem|essay|meaning|difference|"
    r"latest|current|breaking|news|headlines|price|cost|rate|exchange|dollar|dollars|gold|earthquake|earthquakes|standings|scores|fixtures|lineup|"
    r"height|population|location|distance|mountain|river|ocean|sea|island|strait|"
    r"weather|temperature|today|tomorrow|yesterday|time|day|night|morning|afternoon|evening|tonight|"
    r"love|like|want|need|know|think|feel|make|get|give|take|come|go|see|look|help|ask|say|talk|use|show|find|"
    r"very|much|many|some|any|all|more|most|just|only|also|too|now|really|actually|doing|going|job|done|"
    r"i'm|don't|doesn't|can't|won't|it's|that's|what's|where's|who's|let's|you're|we're|they're|how's)\b",
    re.IGNORECASE,
)

_EN_SENTENCE_LEAD_RE = re.compile(
    r"^\s*(?:what(?:'s|\s+is|\s+are)|where(?:'s|\s+is|\s+are)|who(?:'s|\s+is|\s+was)|"
    r"when\s+(?:was|did|is)|why\s+(?:is|are|do|did)|"
    r"how\s+(?:tall|many|much|old|far|do|does|did|is|are|to)|"
    r"can\s+you|could\s+you|would\s+you|do\s+you|tell\s+me|explain|describe|define|summarize|compare|calculate|solve|write\s+a)\b",
    re.IGNORECASE,
)
_TR_CORE_GRAMMAR_RE = re.compile(
    r"\b(nedir|nerede|nerededir|nerde|nerdedir|kimdir|nasıl|nasil|neden|niye|kaç|kac|"
    r"misin|mısın|musun|müsün|bana|sana|bir|için|icin|ile|ve|mı|mi|mu|mü|selam\w*|merhaba|kanka|hocam|abi)\b",
    re.IGNORECASE,
)

ENGLISH_PATTERN_HINT = re.compile(
    r"\b\w+(?:tion|tions|sion|ment|ness|able|ible|ful|less|ous)\b|\b(?:th|wh)\w{2,}",
    re.IGNORECASE,
)

FRESHNESS_HINTS = re.compile(
    r"\b(güncel\w*|guncel\w*|şu\s+an\w*|su\s+an\w*|son\s+dakika|az\s+önce|az\s+once|şimdi|simdi|"
    r"son|son\s+maç\w*|son\s+mac\w*|ilk\s*11|ilk\s*onbir|kadro\w*|gündem\w*|ne\s+oldu|neler\s+oldu|"
    r"bugün\w*|bugun\w*|dün\w*|dun\w*|bu\s+hafta|sezon\w*|2025|2026|yeni|haber\w*|fiyat\w*|dolar\w*|euro|avro|sterlin|altın\w*|deprem\w*|"
    r"bitcoin|btc|ethereum|eth|kripto\w*|asgari\s+ücret|enflasyon\w*|puan\s+durumu|maç\w*|skor\w*|transfer\w*|şampiyon\w*|"
    r"seçim\w*|parti\w*|başkan\w*|lider\w*|bakan\w*|teknik\s+direktör\w*|hocası|rektör\w*|çıktı|yayınlandı|"
    r"current|latest|breaking|just\s+now|today|yesterday|now|recent|news|price|president|leader|champion|score|election|"
    r"lineup|starting\s+xi|last\s+match|coach|manager|ceo|earthquake|bitcoin|crypto)\b",
    re.IGNORECASE,
)

ULTRA_FRESH_HINTS = re.compile(
    r"\b(son\s+dakika|az\s+önce|az\s+once|bugün|bugun|dün|dun|gündem|ne\s+oldu|neler\s+oldu|şimdi|breaking|just\s+now|today|live)\b",
    re.IGNORECASE,
)

GENERAL_NEWS_ONLY = re.compile(
    r"^(?:bugün\s+ne\s+oldu|bugun\s+ne\s+oldu|son\s+dakika(?:\s+haber\w*)?|gündemde\s+ne\s+var|gundemde\s+ne\s+var|"
    r"güncel\s+haber\w*|haberler\s+neler|neler\s+oluyor|dünyada\s+ne\s+oluyor|türkiye'?de\s+ne\s+oluyor|"
    r"breaking\s+news|latest\s+news|what\s+happened\s+today|today'?s\s+news)[?!.\s]*$",
    re.IGNORECASE,
)

EARTHQUAKE_TRIGGERS = re.compile(
    r"\b(deprem\w*|sarsıntı\w*|sarsinti\w*|kandilli|afad|earthquake\w*)\b",
    re.IGNORECASE,
)

CRYPTO_GOLD_TRIGGERS = re.compile(
    r"\b(bitcoin|btc|ethereum|eth|solana|xrp|ripple|bnb|dogecoin|doge|kripto\w*|crypto\w*|"
    r"gram\s*altın|gram\s*altin|çeyrek\s*altın|ceyrek\s*altin|yarım\s*altın|tam\s*altın|ons\s*altın|altın\s*fiyat\w*|altin\s*fiyat\w*|gold\s+price)\b",
    re.IGNORECASE,
)

SPORTS_LINEUP_TRIGGERS = re.compile(
    r"\b(ilk\s*11\w*|ilk\s*on\s*bir\w*|ilk\s*onbir\w*|starting\s*xi|starting\s*11|lineup\w*|"
    r"son\s*maç\w*|son\s*mac\w*|son\s*11\w*|last\s*match|kadro\w*|"
    r"golleri\s+kim|golü\s+kim|golu\s+kim|gol\s+atan\w*|kimler\s+gol|who\s+scored|goal\s*scorers?)\b",
    re.IGNORECASE,
)

WEATHER_TRIGGERS = re.compile(
    r"\b(hava durumu|hava nasıl|hava nasil|kaç derece|kac derece|yağmur yağ|kar yağ|hava sıcaklığı|"
    r"weather|temperature|forecast|is it raining|how cold|how hot)\b",
    re.IGNORECASE,
)

CURRENCY_TRIGGERS = re.compile(
    r"\b(dolar|dollars?|usd|euro|euros?|avro|eur|sterlin|pounds?|gbp|döviz|kur|kuru|exchange\s+rate|currency\s+rate)\b",
    re.IGNORECASE,
)

SPORTS_STANDINGS_TRIGGERS = re.compile(
    r"\b(puan durumu|puan cetveli|puan tablosu|lig sıralaması|lig tablosu|sıralaması|sıralama|"
    r"standings|league table|lider kim|kaçıncı sırada|kacinci sirada|kaç puan|kac puan)\b",
    re.IGNORECASE,
)

SPORTS_SCORES_TRIGGERS = re.compile(
    r"\b(maç sonuçları|mac sonuclari|son maçlar|son maclar|bugünkü maçlar|bugunku maclar|"
    r"fikstür|fikstur|skorlar|scoreboard|fixtures|latest scores|maç kaç kaç|mac kac kac)\b",
    re.IGNORECASE,
)

CORRECTION_TRIGGERS = re.compile(
    r"\b(yanlış|yanlis|hatalı|hatali|güncel değil|guncel degil|eski bu|doğrusu ne|tekrar bak|yeniden bak|emin misin)\b",
    re.IGNORECASE,
)

FOLLOWUP_HINTS = re.compile(
    r"^\s*(peki|ve|ya|onun|bunun|orası|orada|oranın|o |bu |kimin|kaçı|kaç|ne zaman|"
    r"neden|nasıl|kimdir|kim|nerede|yüksekliği|nüfusu|başkanı|lideri|yüzölçümü|"
    r"and |what about|how tall|how big|when was it|who is its|where is it|why is it|tell me more)",
    re.IGNORECASE,
)

_TR_SEARCH_CHAT_OPENERS_RE = re.compile(
    r"\b("
    r"o\s+zaman(?:\s+sana(?:\s+(?:bir|bi))?\s+soru(?:m)?(?:\s+(?:var|olacak|sora(?:cağım|cagim|cam|yım|yim)))?)?|"
    r"sana(?:\s+(?:bir|bi))?\s+soru(?:m)?(?:\s+(?:var|olacak|sora(?:cağım|cagim|cam|yım|yim)))?|"
    r"(?:bir|bi)\s+soru(?:m)?\s+(?:var|olacak|sora(?:cağım|cagim|cam|yım|yim|bilir\s+miyim))|"
    r"(?:bir|bi)\s+(?:şey|sey)\s+sora(?:cağım|cagim|cam|yım|yim|bilir\s+miyim)|"
    r"sorum\s+(?:var|olacak|şu|su)|sorabilir\s+miyim|"
    r"merak\s+(?:ettim|ediyorum|ettiğim|ettigim)|"
    r"sormak\s+istedi(?:ğim|gim)|öğrenmek\s+istedi(?:ğim|gim)|ogrenmek\s+istedi(?:ğim|gim)|"
    r"öğrenmek\s+istiyorum|ogrenmek\s+istiyorum|"
    r"(?:bana\s+)?(?:söyler\s+misin|soyler\s+misin|söylermisin|soylermisin|"
    r"anlatır\s+mısın|anlatir\s+misin|anlatırmısın|açıklar\s+mısın|aciklar\s+misin|"
    r"bakar\s+mısın|bakar\s+misin|bakarmısın|bulur\s+musun|bulurmusun|"
    r"biliyor\s+musun|biliyormusun|bilir\s+misin|bilirmisin|duydun\s+mu|"
    r"tanıyor\s+musun|taniyor\s+musun|yazar\s+mısın|yazar\s+misin)|"
    r"hakkında\s+(?:kısa\s+|kisa\s+|detaylı\s+|detayli\s+|biraz\s+)?bilgi\s+(?:ver(?:ir\s+misin|ebilir\s+misin)?|alabilir\s+miyim)|"
    r"hakkında\s+bilgi\s+ver|"
    r"(?:es)?selam(?:[üu]n|[üu])?\s*aleyk[üu]m(?:\s+ve\s+rahmetullah[iı]?(?:\s+ve\s+berekatuh[uü]?)?|\s+ve\s+berekatuh[uü]?)?|"
    r"aleyk[üu]m\s*selam|"
    r"iyi\s+(?:günler|gunler|akşamlar|aksamlar|geceler|sabahlar)|"
    r"hayırlı\s+(?:sabahlar|günler|akşamlar|geceler)|hoş\s*geldin(?:iz)?|"
    r"her\s+neyse|bu\s+arada|yek\s*a[ıi]"
    r")\b",
    re.IGNORECASE,
)

_TR_SEARCH_CHAT_WORDS_RE = re.compile(
    r"(?:"
    r"(?<!\bda\s)\bya\b(?!\s+da\b)|"
    r"\b(?:acaba|peki|neyse|boşver|bosver|aslında|aslinda|mesela|şimdi|simdi|"
    r"bugün|bugun|dün|dun|konu|konusu|"
    r"kanka|kanki|kardeşim|kardesim|hocam|dostum|canım|canim|cano|abi|abim|abla|ablam|"
    r"reis|üstad|ustad|arkadaşım|arkadasim|moruk|bro|aga|olm|lan|"
    r"selamlar|selam|slm|merhabalar|merhaba|mrb|günaydın|gunaydin|tünaydın|tunaydin|"
    r"lütfen|lutfen|yahu|hani|işte|iste|şey|sey|bana|sana|biraz|kısaca|kisaca|bakalım|bakalim|hadi|haydi)\b"
    r")",
    re.IGNORECASE,
)

_TR_TRAILING_POLITE_RE = re.compile(
    r"(?:\s+\b(?:söylesene|soylesene|baksana|söyle|soyle|anlat|açıkla|acikla|yaz)\b)+\s*$",
    re.IGNORECASE,
)

_EN_SEARCH_CHAT_FILLERS_RE = re.compile(
    r"\b(anyway|by\s+the\s+way|btw|well|hey|hi|hello|please|bro|buddy|my\s+friend|"
    r"can\s+you\s+tell\s+me|could\s+you\s+tell\s+me|tell\s+me\s+about|tell\s+me|do\s+you\s+know)\b",
    re.IGNORECASE,
)

_WIKI_QUESTION_WORDS_RE = re.compile(
    r"\b("
    r"nerededir|nerdedir|nerede|nerde|neresi|nerelidir|nereli|"
    r"hangi\s+(?:ilde|ilçede|ilcede|bölgede|bolgede|ülkede|ulkede|şehirde|sehirde|yılda|yilda|tarihte)(?:dir)?|"
    r"nedir|nelerdir|ne\s+demek(?:tir)?|ne\s+işe\s+yarar|ne\s+ise\s+yarar|ne\s+anlama\s+gelir|"
    r"kimdir|kimlerdir|kimmiş|kimmis|"
    r"ne\s+zaman(?:\s+(?:kuruldu|yapıldı|yapildi|inşa\s+edildi|insa\s+edildi|doğdu|dogdu|öldü|oldu|açıldı|acildi|fethedildi))?|"
    r"kaçtır|kactir|kaç\s+(?:metre(?:dir)?|km(?:dir)?|yılında|yilinda|yaşında|yasinda|kişi(?:dir)?|tane|adet)|"
    r"nasıl(?:\s+(?:yapılır|yapilir|çalışır|calisir|oluşur|olusur|gidilir))?|nasil|"
    r"hakkında|hakkinda|ne\s+kadar(?:dır|dir)?|listele|misin|mısın|musun|müsün|"
    r"where\s+(?:is|are|was|were)(?:\s+the)?|what\s+(?:is|are|was|were)(?:\s+the)?|"
    r"who\s+(?:is|are|was|were)(?:\s+the)?|when\s+(?:was|were|did)(?:\s+the)?|"
    r"how\s+(?:tall|high|big|old|far|many|much|does|do)(?:\s+(?:is|are|was|the))?|explain|briefly|list"
    r")\b",
    re.IGNORECASE,
)

TR_FILLER = _TR_SEARCH_CHAT_OPENERS_RE
EN_FILLER = _EN_SEARCH_CHAT_FILLERS_RE

STOPWORDS = {
    "bir", "ve", "ile", "için", "olan", "olarak", "daha", "çok", "gibi", "kadar", "neyse", "boşver",
    "nedir", "nelerdir", "nerede", "nerededir", "nasıl", "neden", "hangi", "kimdir", "biliyorsan", "bilir",
    "bana", "söyler", "misin", "mısın", "hakkında", "lütfen", "şu", "an", "güncel", "bakalım", "anlat",
    "the", "and", "for", "that", "this", "with", "from", "what", "where", "which", "who", "how", "are", "anyway",
}

TIER1_AUTHORITY_DOMAINS = (
    "wikipedia.org", ".gov.tr", ".edu.tr", ".bel.tr", ".gov", ".edu", "britannica.com", "trt.net.tr", "trtcocuk.net.tr",
    "tff.org", "tbmm.gov.tr", "anayasa.gov.tr", "tdk.gov.tr", "tuik.gov.tr",
    "islamansiklopedisi.org.tr", "kulturenvanteri.com", "kulturportali.gov.tr", "mgm.gov.tr",
    "reuters.com", "aa.com.tr", "bbc.com", "trthaber.com", "apnews.com", "afp.com",
    "docs.python.org", "developer.mozilla.org", "nature.com", "ieee.org", "who.int", "un.org",
)

TIER2_TRUSTED_DOMAINS = (
    "ntv.com.tr", "hurriyet.com.tr", "milliyet.com.tr", "sabah.com.tr", "bloomberght.com",
    "ekonomim.com", "cnnturk.com", "haberturk.com", "beinsports.com.tr", "mackolik.com",
    "biyografya.com", "turkiyeturizm.com", "gezinomi.com", "izpesinde.org",
    "espn.com", "ibm.com", "microsoft.com", "openai.com", "google.com", "imdb.com",
)

LOW_QUALITY_MAP_DIR_DOMAINS = (
    "haritatr.com", "haritamap.com", "mapcarta.com", "geoview.info", "getamap.net",
    "maplandia.com", "geonames.org", "distance.to", "nerede.com", "neredekal.com",
    "koylerim.com", "yerelnet.org.tr", "nufusu.com", "bulurum.com", "rehberim.net",
    "tripadvisor.", "foursquare.com", "yandex.com.tr/harita", "google.com/maps",
    "kitaplimani.com", "kitapyurdu.com", "bkmkitap.com", "idefix.com", "dr.com.tr",
    "trendyol.com", "hepsiburada.com", "n11.com", "amazon.com.tr", "ciceksepeti.com",
)

_THIN_MAP_SEO_RE = re.compile(
    r"(?:çevresinde\s+bulunan\s+çeşitli\s+yerler|arasındaki\s+mesafeler|enlem\s+ve\s+[\d.,]+\s*boylam\s+olarak\s+haritada|"
    r"gps\s+koordinatlarıdır|haritası\s+nerede\s+ve\s+nereye\s+bağlı|yol\s+tarifi\s+al|"
    r"sepetteki\s+son\s+fiyat|sepete\s+ekle|kdv\s+dahil|taksit\s+seçenekleri|"
    r"nearby\s+places|distances\s+from|driving\s+directions)",
    re.IGNORECASE,
)

_BOILERPLATE_LINE_RE = re.compile(
    r"(?:çerez\s+politikası|cerez\s+politikasi|gizlilik\s+politikası|tüm\s+hakları\s+saklıdır|"
    r"abone\s+olun|bizi\s+takip\s+edin|reklam\s+verin|künye|iletişim\s+bilgileri|"
    r"accept\s+cookies|privacy\s+policy|all\s+rights\s+reserved|subscribe\s+now|sign\s+in|log\s+in)",
    re.IGNORECASE,
)

_INCIDENT_NEWS_NOISE_RE = re.compile(
    r"\b(yakalandı|yakalandi|gözaltına|gozaltina|tutuklandı|tutuklandi|kurtarıldı|kurtarildi|"
    r"lastik\s+bot|botla\s+kaç|cinayet\w*|bıçak\w*|bicak\w*|silahlı|silahli|trafik\s+kazası|"
    r"feci\s+kaza|magazin|boşandı|bosandi|ifşa|ifsa|şok\s+eden)\b",
    re.IGNORECASE,
)

_DEFINITIONAL_GEO_RE = re.compile(
    r"\b(neresidir|nerededir|nedir|arasında\s+yer\s+al|arasinda\s+yer\s+al|arasındaki\s+deniz|"
    r"arasindaki\s+deniz|deniz\s+geçidi|deniz\s+gecidi|boğazıdır|bogazidir|adası\s+arasında|"
    r"adasi\s+arasinda|ilçesi\s+ile|ilcesi\s+ile|su\s+yoludur|geçididir|gecididir|"
    r"located\s+in|situated\s+in|strait\s+between|channel\s+between)\b",
    re.IGNORECASE,
)

_GEO_DESC_HINTS_RE = re.compile(
    r"\b(ilçesi|ilcesi|ilinde|ili\b|arasında|arasinda|kıyısında|kiyisinda|kıyıları|kiyilari|"
    r"deniz\s+geçidi|deniz\s+gecidi|boğaz\w*|bogaz\w*|ege\s+denizi|akdeniz|karadeniz|marmara|"
    r"anadolu|adası|adasi|yakınında|yakininda|güneybatı\w*|guneybati\w*|kuzeybatı\w*|kuzeybati\w*|"
    r"güneydoğu\w*|guneydogu\w*|kuzeydoğu\w*|kuzeydogu\w*|rakım\w*|rakim\w*|yüksekliğ\w*|yukseklig\w*|"
    r"located\s+in|situated\s+in|between\s+\S+(?:\s+\S+){0,5}\s+and|strait|channel)\b",
    re.IGNORECASE,
)

LOW_AUTHORITY_DOMAINS = (
    "eksisozluk.com", "kizlarsoruyor.com", "tiktok.com", "instagram.com", "facebook.com",
    "pinterest.com", "eodev.com", "sorumatik.co", "donanimhaber.com", "reddit.com", "quora.com",
)

NOISE_SEARCH_DOMAINS = (
    "youtube.com", "youtu.be", "tiktok.com", "instagram.com", "facebook.com",
    "pinterest.com", "dailymotion.com",
)

CLOSING_STOP_PHRASES = (
    "Başka bir konuda",
    "Başka nelerde yardımcı",
    "Yardımcı olabileceğim başka",
    "Başka bir sorunuz",
    "Başka bir sorun var mı",
    "Başka sorun var mı",
    "Başka nasıl yardımcı",
    "Başka merak ettiğin",
    "Merak ettiğin başka",
    "Sana başka nasıl",
    "Size başka nasıl",
    "Ne yapıyorsun",
    "Bugün nasıl geç",
    "Anything I can help",
    "Anything else I can",
    "Is there anything else",
    "How else can I help",
    "Can I help you with anything",
    "Would you like to know more",
    "Do you have any other questions",
    "What are you up to",
    "How is your day",
    "How's your day",
)

STOP_STRINGS = [
    "[KAYNAKLAR]",
    "\n[KAYNAKLAR]",
    "[BAĞLAM]",
    "\n[BAĞLAM]",
    "[SOURCES]",
    "\n[SOURCES]",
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
    "\n*Note",
    "\nNote:",
    "\n**Important Note:",
    "\nPlease note",
    "\n*Please note",
    "\n**Please note",
    "\n(Please note",
    "\nDisclaimer",
    "\n*Disclaimer",
    "\n**Disclaimer",
    "\nLütfen unutma",
    "\n(Kaynak:",
    "\n**Kaynak",
    "\nKaynak:",
    "\n(Source:",
    "\n**Source",
    "\nSource:",
    "\n(Doğrulama:",
    "\nDoğrulama:",
    "\n(Bu bilgi",
    "\n(Kullanıcı",
    "\n(Bu yanıt",
    "\n(Bu cevap",
    "\n(Samimi",
    "\n(Resmi",
    "\n(Ton",
    "\n**EKSPER",
    "\nEKSPER",
    "\n**MODÜL",
    "\nMODÜL",
    "\n[EK",
    "\n**[EK",
    "\n---",
    "\n\n(",
    "\n**YEK AI",
    "\nYEK AI -",
    "\nYEK AI —",
    "\nYEK AI –",
    "\nYEK AI:",
    "\n*YEK AI",
    "\n— YEK AI",
    "\n- YEK AI",
    "\nBugünün tarihi:",
    "\nToday is ",
    "\n[Reply",
    "\n[Yalnızca",
    "\nPeki, senin hakkında",
    "\nBiraz daha muhabbet edelim mi",
    *CLOSING_STOP_PHRASES,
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


def _exact_factorial(n):
    if isinstance(n, Decimal):
        if n != int(n):
            raise ValueError("Faktöriyel yalnızca tam sayılar içindir")
        n = int(n)
    if not isinstance(n, int) or n < 0:
        raise ValueError("Faktöriyel yalnızca negatif olmayan tam sayılar içindir")
    if n > 3000:
        raise ValueError("OVER_FACT_LIMIT")
    return math.factorial(n)


def _exact_comb(n, k):
    n, k = int(n), int(k)
    if n < 0 or k < 0 or n > 5000:
        raise ValueError("Kombinasyon sınırı aşıldı")
    return math.comb(n, k)


def _exact_perm(n, k=None):
    n = int(n)
    if n < 0 or n > 3000:
        raise ValueError("Permütasyon sınırı aşıldı")
    return math.perm(n) if k is None else math.perm(n, int(k))


def _exact_gcd(*args):
    return math.gcd(*(int(a) for a in args))


def _exact_lcm(*args):
    return math.lcm(*(int(a) for a in args))


def _safe_float_fn(fn):
    def _wrap(*args):
        res = fn(*(float(a) for a in args))
        if abs(res - round(res)) < 1e-12:
            return int(round(res))
        return Decimal(f"{res:.15g}")
    return _wrap


def _deg_fn(fn):
    def _wrap(deg):
        res = fn(math.radians(float(deg)))
        if abs(res - round(res)) < 1e-12:
            return int(round(res))
        return Decimal(f"{res:.15g}")
    return _wrap


def _exact_sqrt(x):
    if isinstance(x, int) and x >= 0:
        r = math.isqrt(x)
        if r * r == x:
            return r
    d = Decimal(x) if isinstance(x, (int, Decimal)) else Decimal(str(x))
    if d < 0:
        raise ValueError("Negatif sayının reel karekökü yoktur")
    return d.sqrt()


def _exact_cbrt(x):
    fx = float(x)
    r = math.copysign(abs(fx) ** (1.0 / 3.0), fx)
    if abs(r - round(r)) < 1e-11:
        ri = int(round(r))
        if isinstance(x, int) and ri ** 3 == x:
            return ri
    return Decimal(f"{r:.15g}")


_SAFE_FUNCS = {
    "factorial": _exact_factorial,
    "comb": _exact_comb,
    "perm": _exact_perm,
    "gcd": _exact_gcd,
    "ebob": _exact_gcd,
    "lcm": _exact_lcm,
    "ekok": _exact_lcm,
    "sqrt": _exact_sqrt,
    "cbrt": _exact_cbrt,
    "abs": abs,
    "round": round,
    "pow": pow,
    "log": _safe_float_fn(math.log),
    "ln": _safe_float_fn(math.log),
    "log10": _safe_float_fn(math.log10),
    "log2": _safe_float_fn(math.log2),
    "exp": _safe_float_fn(math.exp),
    "sin": _safe_float_fn(math.sin),
    "cos": _safe_float_fn(math.cos),
    "tan": _safe_float_fn(math.tan),
    "asin": _safe_float_fn(math.asin),
    "acos": _safe_float_fn(math.acos),
    "atan": _safe_float_fn(math.atan),
    "sind": _deg_fn(math.sin),
    "cosd": _deg_fn(math.cos),
    "tand": _deg_fn(math.tan),
    "pi": Decimal("3.14159265358979323846264338327950288419716939937510"),
    "e": Decimal("2.71828182845904523536028747135266249775724709369995"),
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

_SUPERSCRIPT_MAP = str.maketrans("0123456789-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁻")


def _to_superscript(n: int) -> str:
    return str(n).translate(_SUPERSCRIPT_MAP)


def _trailing_zeros_factorial(n: int) -> int:
    zeros = 0
    p = 5
    while p <= n:
        zeros += n // p
        p *= 5
    return zeros


def _format_scientific_int(val: int) -> str:
    sign = "-" if val < 0 else ""
    s = str(abs(val))
    if len(s) <= 1:
        return f"{sign}{s}"
    exp = len(s) - 1
    mant = f"{s[0]}.{s[1:11]}".rstrip("0").rstrip(".")
    return f"{sign}{mant} × 10{_to_superscript(exp)}"


def _format_decimal_clean(val: Decimal) -> str:
    if val == int(val) and abs(val) < Decimal("1e30"):
        return str(int(val))
    s = format(val.normalize(), "f")
    if "." in s:
        int_p, frac_p = s.split(".", 1)
        frac_p = frac_p[:15].rstrip("0")
        return f"{int_p}.{frac_p}" if frac_p else int_p
    return s


def _wants_math_explanation(query: str) -> bool:
    return bool(
        re.search(
            r"\b(neden|niçin|niye|açıkla|acikla|anlat|kanıtla|ispatla|adım adım|adim adim|"
            r"nasıl bulunur|nasıl hesaplanır|why|explain|prove|step by step|how do you)\b",
            query,
            re.IGNORECASE,
        )
    )


def _safe_eval_node(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        if isinstance(node.value, bool):
            raise ValueError("Boolean desteklenmez")
        return node.value if isinstance(node.value, int) else Decimal(str(node.value))
    if isinstance(node, ast.Name) and node.id in _SAFE_FUNCS and isinstance(_SAFE_FUNCS[node.id], (int, float, Decimal)):
        return _SAFE_FUNCS[node.id]
    if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_OPS:
        return _SAFE_OPS[type(node.op)](_safe_eval_node(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_OPS:
        left = _safe_eval_node(node.left)
        right = _safe_eval_node(node.right)
        if isinstance(node.op, ast.Pow):
            if abs(float(right)) > 5000:
                raise ValueError("Üs çok büyük")
            if isinstance(left, int) and isinstance(right, int) and right >= 0:
                if abs(left) > 1 and right * math.log10(abs(left)) > 5000:
                    raise ValueError("Sonuç basamak sınırı aşıldı")
                return left ** right
            return Decimal(left) ** Decimal(right)
        if isinstance(node.op, ast.Div):
            if right == 0:
                raise ZeroDivisionError("Sıfıra bölme")
            if isinstance(left, int) and isinstance(right, int) and left % right == 0:
                return left // right
            return Decimal(left) / Decimal(right)
        if isinstance(node.op, (ast.FloorDiv, ast.Mod)):
            if right == 0:
                raise ZeroDivisionError("Sıfıra bölme")
            if isinstance(left, int) and isinstance(right, int):
                return _SAFE_OPS[type(node.op)](left, right)
            return _SAFE_OPS[type(node.op)](Decimal(left), Decimal(right))
        if isinstance(left, int) and isinstance(right, int):
            return _SAFE_OPS[type(node.op)](left, right)
        return _SAFE_OPS[type(node.op)](Decimal(left), Decimal(right))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _SAFE_FUNCS:
        fn = _SAFE_FUNCS[node.func.id]
        if callable(fn):
            args = [_safe_eval_node(a) for a in node.args]
            return fn(*args)
    raise ValueError("Desteklenmeyen ifade")


def _try_prime_tool(query: str, lang: str) -> Optional[Dict[str, object]]:
    m_prime = re.search(
        r"(?:\b(\d{1,12})\b\s*(?:sayısı\s+)?asal\s*(?:sayı\s*)?m[ıi]|\bis\s+(\d{1,12})\s+(?:a\s+)?prime\b)",
        query,
        re.IGNORECASE,
    )
    m_factors = re.search(
        r"(?:\b(\d{1,12})(?:'?[ıiuü]n|'?(?:n)?[ıiuü]n)?\s+asal\s+çarpan|\bprime\s+factors?\s+(?:of\s+)?(\d{1,12})\b)",
        query,
        re.IGNORECASE,
    )
    if not m_prime and not m_factors:
        return None

    n = int((m_prime.group(1) or m_prime.group(2)) if m_prime else (m_factors.group(1) or m_factors.group(2)))
    if n < 2 or n > 10**12:
        return None

    factors: List[int] = []
    temp = n
    d = 2
    while d * d <= temp:
        while temp % d == 0:
            factors.append(d)
            temp //= d
        d = 3 if d == 2 else d + 2
    if temp > 1:
        factors.append(temp)

    is_prime = len(factors) == 1 and factors[0] == n
    counts: Dict[int, int] = {}
    for f in factors:
        counts[f] = counts.get(f, 0) + 1
    fac_str = " × ".join(f"{p}{_to_superscript(c)}" if c > 1 else str(p) for p, c in counts.items())

    if lang == "en":
        direct = (
            f"**{n:,}** is a **prime number**."
            if is_prime
            else f"**{n:,}** is **not prime**. Prime factorization: `{fac_str}`"
        )
    else:
        direct = (
            f"**{n:,}** bir **asal sayıdır** (yalnızca 1 ve kendisine bölünür)."
            if is_prime
            else f"**{n:,}** asal sayı **değildir**. Asal çarpanlarına ayrılışı: **`{fac_str}`**"
        )
    return {
        "tool": "Kesin Matematik Motoru",
        "title": "Asallık & Çarpan Analizi",
        "body": direct,
        "url": "",
        "standalone": True,
        "direct_reply": direct,
        "needs_llm_explain": _wants_math_explanation(query),
    }


def _try_equation_tool(query: str, lang: str) -> Optional[Dict[str, object]]:
    # 1. ve 2. derece denklemler: 3x + 7 = 22, x^2 - 5x + 6 = 0, 2x² + 3x - 2 = 0
    m = re.search(
        r"([+-]?\s*(?:\d*(?:\.\d+)?\s*\*?\s*x(?:\s*(?:\^|\*\*)\s*2|²)?|\d+(?:\.\d+)?)(?:\s*[+-]\s*(?:\d*(?:\.\d+)?\s*\*?\s*x(?:\s*(?:\^|\*\*)\s*2|²)?|\d+(?:\.\d+)?))*\s*=\s*[+-]?\s*(?:\d*(?:\.\d+)?\s*\*?\s*x(?:\s*(?:\^|\*\*)\s*2|²)?|\d+(?:\.\d+)?)(?:\s*[+-]\s*(?:\d*(?:\.\d+)?\s*\*?\s*x(?:\s*(?:\^|\*\*)\s*2|²)?|\d+(?:\.\d+)?))*)",
        query,
        re.IGNORECASE,
    )
    if not m or "x" not in m.group(1).lower():
        return None

    eq_raw = m.group(1).strip()
    eq = eq_raw.replace("²", "^2").replace("**", "^").replace("*", "").replace(" ", "").lower()
    if "=" not in eq:
        return None
    lhs_s, rhs_s = eq.split("=", 1)

    def _parse_poly(side: str) -> Tuple[float, float, float]:
        a = b = c = 0.0
        terms = re.findall(r"[+-]?[^+-]+", side)
        for t in terms:
            if not t:
                continue
            if "x^2" in t:
                coef = t.replace("x^2", "")
                a += 1.0 if coef in ("", "+") else (-1.0 if coef == "-" else float(coef))
            elif "x" in t:
                coef = t.replace("x", "")
                b += 1.0 if coef in ("", "+") else (-1.0 if coef == "-" else float(coef))
            else:
                c += float(t)
        return a, b, c

    try:
        la, lb, lc = _parse_poly(lhs_s)
        ra, rb, rc = _parse_poly(rhs_s)
    except Exception:
        return None

    a, b, c = la - ra, lb - rb, lc - rc

    def _fmt(v: float) -> str:
        return str(int(round(v))) if abs(v - round(v)) < 1e-10 else f"{v:.6f}".rstrip("0").rstrip(".")

    if abs(a) < 1e-12:
        if abs(b) < 1e-12:
            return None
        x = -c / b
        if lang == "en":
            direct = f"Solution for **`{eq_raw}`**:\n\n- **`x = {_fmt(x)}`**"
        else:
            direct = f"**`{eq_raw}`** denkleminin kesin çözümü:\n\n- **`x = {_fmt(x)}`**"
    else:
        disc = b * b - 4 * a * c
        if disc > 1e-12:
            s = math.sqrt(disc)
            x1 = (-b + s) / (2 * a)
            x2 = (-b - s) / (2 * a)
            if lang == "en":
                direct = f"Solutions for **`{eq_raw}`** (Δ = {_fmt(disc)}):\n\n- **`x₁ = {_fmt(x1)}`**\n- **`x₂ = {_fmt(x2)}`**"
            else:
                direct = f"**`{eq_raw}`** denkleminin kesin kökleri (Δ = {_fmt(disc)}):\n\n- **`x₁ = {_fmt(x1)}`**\n- **`x₂ = {_fmt(x2)}`**"
        elif abs(disc) <= 1e-12:
            x0 = -b / (2 * a)
            if lang == "en":
                direct = f"Double root for **`{eq_raw}`** (Δ = 0):\n\n- **`x = {_fmt(x0)}`**"
            else:
                direct = f"**`{eq_raw}`** denkleminin çakışık kökü (Δ = 0):\n\n- **`x = {_fmt(x0)}`**"
        else:
            real_p = -b / (2 * a)
            imag_p = math.sqrt(-disc) / (2 * a)
            if lang == "en":
                direct = (
                    f"No real roots for **`{eq_raw}`** (Δ = {_fmt(disc)} < 0).\n"
                    f"Complex roots: **`x = {_fmt(real_p)} ± {_fmt(imag_p)}i`**"
                )
            else:
                direct = (
                    f"**`{eq_raw}`** denkleminin reel kökü yoktur (Δ = {_fmt(disc)} < 0).\n"
                    f"Karmaşık kökler: **`x = {_fmt(real_p)} ± {_fmt(imag_p)}i`**"
                )

    return {
        "tool": "Kesin Matematik Motoru",
        "title": "Denklem Çözücü",
        "body": direct,
        "url": "",
        "standalone": True,
        "direct_reply": direct,
        "needs_llm_explain": _wants_math_explanation(query),
    }


def _rewrite_math_text(query: str) -> Tuple[str, str]:
    """Doğal Türkçe/İngilizce matematik ifadelerini ve faktöriyelleri kesin Python AST ifadesine dönüştürür."""
    q = query.strip()
    display = ""

    # 1) Derece destekli trigonometri: sin(30°), sin(30 derece)
    q = re.sub(r"\b(sin|cos|tan)\s*\(\s*([\d.,+\-*/\s]+?)\s*(?:°|derece|deg)\s*\)", r"\1d(\2)", q, flags=re.IGNORECASE)

    # 2) Türkçe/İngilizce kombinasyon, permütasyon, ebob, ekok, kök, üs, faktöriyel
    q = re.sub(r"\bC\s*\(\s*(\d+)\s*,\s*(\d+)\s*\)", r"comb(\1,\2)", q)
    q = re.sub(r"\bP\s*\(\s*(\d+)\s*,\s*(\d+)\s*\)", r"perm(\1,\2)", q)
    q = re.sub(r"\b(\d+)(?:'?[ıiuü]n|'?(?:n)?[ıiuü]n)?\s+(\d+)(?:'?l[ıiuü])?\s+kombinasyon\w*", r"comb(\1,\2)", q, flags=re.IGNORECASE)
    q = re.sub(r"\b(\d+)(?:'?[ıiuü]n|'?(?:n)?[ıiuü]n)?\s+(\d+)(?:'?l[ıiuü])?\s+permütasyon\w*", r"perm(\1,\2)", q, flags=re.IGNORECASE)
    q = re.sub(r"\b(\d+)\s*(?:ve|ile)\s*(\d+)(?:'?[ıiuü]n|'?(?:n)?[ıiuü]n)?\s+ebob\w*", r"gcd(\1,\2)", q, flags=re.IGNORECASE)
    q = re.sub(r"\b(\d+)\s*(?:ve|ile)\s*(\d+)(?:'?[ıiuü]n|'?(?:n)?[ıiuü]n)?\s+ekok\w*", r"lcm(\1,\2)", q, flags=re.IGNORECASE)
    q = re.sub(r"\b(\d+)\s*(?:faktöriyel|faktoriyel)\b", r"\1!", q, flags=re.IGNORECASE)
    q = re.sub(r"\bfactorial\s+(?:of\s+)?(\d+)\b", r"\1!", q, flags=re.IGNORECASE)
    q = re.sub(r"\b(\d+(?:[.,]\d+)?)\s*(?:üssü|ussu|üzeri|uzeri|to the power of)\s*(\d+)\b", r"(\1)**(\2)", q, flags=re.IGNORECASE)
    q = re.sub(r"\b(\d+(?:[.,]\d+)?)(?:'?[ıiuü]n|'?(?:n)?[ıiuü]n)?\s*(?:karekökü|karekoku|karekök|karekok)\b", r"sqrt(\1)", q, flags=re.IGNORECASE)
    q = re.sub(r"\b(?:karekök|karekok)\s*\(?(\d+(?:[.,]\d+)?)\)?", r"sqrt(\1)", q, flags=re.IGNORECASE)
    q = re.sub(r"\b(\d+(?:[.,]\d+)?)(?:'?[ıiuü]n|'?(?:n)?[ıiuü]n)?\s*(?:küpkökü|kupkoku|küpkök|kupkok)\b", r"cbrt(\1)", q, flags=re.IGNORECASE)

    # Tek adımlı basit yüzde (çok adımlı indirim/KDV hikaye sorularına dokunma!)
    if not re.search(r"\b(indirim|kdv|zam|faiz|sonra|önce|ceket|mağaza|ürün|kar|zarar|discount|tax)\b", q, re.IGNORECASE):
        q = re.sub(r"\b(\d+(?:[.,]\d+)?)(?:'?[ıiuü]n|'?(?:n)?[ıiuü]n)?\s*%\s*(\d+(?:[.,]\d+)?)(?:'?[ıiuü])?", r"(\1*\2/100)", q)

    # 3) Matematik ifadesini yakala
    q_unquoted = q.strip(" \"'“”`")
    is_pure_expr = bool(re.fullmatch(r"[\d\s.,()+\-*/^×÷!]+[\s?=]*", q_unquoted))
    has_math_intent = is_pure_expr or bool(
        re.search(
            r"\b(kaç|kaçtır|kactir|kaça|kaca|ne|nedir|sonuç|sonucu|hesapla|cevap|cevabı|basamak|sıfır|"
            r"faktöriyel|faktoriyel|say|söyle|soyle|bul|yaz|ver|eder|eşit|esit|çöz|coz|"
            r"factorial|calculate|compute|what is|equals|result|comb|perm|gcd|lcm|ebob|ekok|sqrt|cbrt|log|sin|cos|tan)\b|[=+\-*/^×÷]",
            query,
            re.IGNORECASE,
        )
    )

    # Fonksiyon çağrısı, faktöriyel veya aritmetik ifade bul
    expr_pat = (
        r"(\b(?:factorial|comb|perm|gcd|ebob|lcm|ekok|sqrt|cbrt|abs|round|pow|log10|log2|log|ln|exp|sind|cosd|tand|sin|cos|tan|asin|acos|atan)"
        r"\s*\([\d.,\s+\-*/^×÷!()a-zA-Z]+\)(?:\s*[+\-*/^×÷]\s*[\d.,()!a-zA-Z]+)*"
        r"|(?:\(\s*[\d.,\s+\-*/^×÷!()]+\s*\)|\d+)\s*!(?:\s*[+\-*/^×÷]\s*(?:\(\s*[\d.,\s+\-*/^×÷!()]+\s*\)|\d+\s*!?))*"
        r"|[\(\d][\d\s.,+\-*/^×÷!()]*[+\-*/^×÷][\d\s.,+\-*/^×÷!()]*[\d)!])"
    )
    m = re.search(expr_pat, q, re.IGNORECASE)
    if not m:
        return "", ""

    expr_raw = m.group(1).strip()
    if re.fullmatch(r"\d{1,2}-\d{1,2}(-\d{2,4})?", expr_raw):
        return "", ""
    # "Mutlu yıllar 2026!" gibi yıl/kutlama ünlemlerini faktöriyel sanma; ama "200!", "200! söyle" gibi gerçek faktöriyelleri her zaman yakala!
    if "!" in expr_raw and not has_math_intent:
        m_single_fact = re.fullmatch(r"(\d+)\s*!", expr_raw)
        is_year_exclam = bool(m_single_fact and 1800 <= int(m_single_fact.group(1)) <= 2100)
        is_celebration = bool(re.search(r"\b(mutlu\s+yıllar|yeni\s+yıl|yaşasın|tebrik\w*|hoş\s+geldin|happy\s+new\s+year|congrats)\b", query, re.I))
        if is_year_exclam or is_celebration:
            return "", ""

    display = expr_raw
    expr = expr_raw.replace("×", "*").replace("÷", "/").replace("^", "**")
    if not any(fn in expr.lower() for fn in ("comb(", "perm(", "gcd(", "lcm(", "ebob(", "ekok(", "pow(")):
        expr = expr.replace(",", ".")

    # Faktöriyel dönüşümü: 200! -> factorial(200), (10+5)! -> factorial(10+5)
    for _ in range(5):
        new_expr = re.sub(r"(\d+)\s*!(?!=)", r"factorial(\1)", expr)
        new_expr = re.sub(r"(\([^()]+\))\s*!(?!=)", r"factorial\1", new_expr)
        if new_expr == expr:
            break
        expr = new_expr

    return display, expr


def try_calculator_tool(
    query: str,
    lang: str = "tr",
    history: Optional[List[Dict[str, str]]] = None,
) -> Optional[Dict[str, object]]:
    if URL_PATTERN.search(query):
        return None

    # Kullanıcı bir önceki turda "200!" yazıp bu turda sadece "faktöriyel" dediyse önceki sayıyı yakala!
    if history and re.fullmatch(r"\s*(?:faktöriyel|faktoriyel|factorial)(?:\s+(?:hesapla|nedir|kaç))?\s*[?!.]*\s*", query, re.I):
        prev_users = [m.get("content") or "" for m in history if m.get("role") == "user"]
        if prev_users:
            m_prev_num = re.search(r"\b(\d{1,9})\s*!?", prev_users[-1])
            if m_prev_num:
                query = f"{m_prev_num.group(1)}!"

    # 1) Asallık & asal çarpan aracı
    prime_res = _try_prime_tool(query, lang)
    if prime_res:
        return prime_res

    # 2) 1. ve 2. derece denklem çözücü
    eq_res = _try_equation_tool(query, lang)
    if eq_res:
        return eq_res

    # 3) 3000!'den büyük dev faktöriyeller (Stirling + Legendre kesin basamak & sıfır hesabı!)
    m_huge = re.search(r"\b(\d{4,9})\s*(?:!|faktöriyel|faktoriyel)\b", query, re.IGNORECASE)
    if m_huge and not re.search(r"[+\-*/^]", query):
        n_big = int(m_huge.group(1))
        if 3000 < n_big <= 10**8:
            log10_val = math.lgamma(n_big + 1) / math.log(10)
            exp = int(math.floor(log10_val))
            mant = 10 ** (log10_val - exp)
            digits = exp + 1
            zeros = _trailing_zeros_factorial(n_big)
            if lang == "en":
                direct = (
                    f"**`{n_big:,}!`** is too large to print in full (**{digits:,} digits**), here are its exact mathematical properties:\n\n"
                    f"- **Exact digit count:** {digits:,} digits\n"
                    f"- **Scientific notation:** ≈ `{mant:.10f} × 10{_to_superscript(exp)}`\n"
                    f"- **Exact trailing zeros:** {zeros:,} zeros"
                )
            else:
                direct = (
                    f"**`{n_big:,}!`** tam olarak **{digits:,} basamaklı** dev bir sayıdır (tamamı ekrana sığmayacak kadar uzundur):\n\n"
                    f"- **Kesin basamak sayısı:** {digits:,} basamak\n"
                    f"- **Bilimsel gösterim:** ≈ `{mant:.10f} × 10{_to_superscript(exp)}`\n"
                    f"- **Sondaki kesin sıfır sayısı:** {zeros:,} adet sıfır"
                )
            return {
                "tool": "Kesin Matematik Motoru",
                "title": "Yüksek Hassasiyetli Matematik Motoru",
                "body": direct,
                "url": "",
                "standalone": True,
                "direct_reply": direct,
                "needs_llm_explain": _wants_math_explanation(query),
            }

    # 4) Kesin keyfi-hassasiyetli (Arbitrary-Precision) AST Hesaplama
    display, expr = _rewrite_math_text(query)
    if not expr:
        return None

    try:
        tree = ast.parse(expr, mode="eval")
        val = _safe_eval_node(tree.body)
    except Exception:
        return None

    if isinstance(val, int):
        exact_str = str(val)
        digits = len(exact_str.lstrip("-"))
    elif isinstance(val, Decimal):
        exact_str = _format_decimal_clean(val)
        digits = len(exact_str.replace("-", "").replace(".", ""))
    else:
        exact_str = str(val)
        digits = len(exact_str)

    # Eğer tek bir n! ifadesiyse sondaki sıfır sayısını da ekle
    fact_match = re.fullmatch(r"\s*factorial\((\d+)\)\s*", expr)
    fact_zeros = _trailing_zeros_factorial(int(fact_match.group(1))) if fact_match else None

    wants_explain = _wants_math_explanation(query)
    # Kısa/doğrudan hesap veya 15+ basamaklı kesin sonuç -> 0 halüsinasyon için doğrudan Python çıktısı!
    if isinstance(val, int) and digits > 18:
        sci = _format_scientific_int(val)
        if lang == "en":
            lines = [
                f"Exact result of **`{display}`**:",
                "",
                f"```text\n{exact_str}\n```",
                f"- **Digit count:** {digits:,} digits",
                f"- **Scientific notation:** ≈ `{sci}`",
            ]
            if fact_zeros is not None:
                lines.append(f"- **Trailing zeros:** {fact_zeros:,}")
        else:
            lines = [
                f"**`{display}`** işleminin kesin sonucu:",
                "",
                f"```text\n{exact_str}\n```",
                f"- **Basamak sayısı:** {digits:,} basamak",
                f"- **Bilimsel gösterim:** ≈ `{sci}`",
            ]
            if fact_zeros is not None:
                lines.append(f"- **Sondaki sıfır sayısı:** {fact_zeros:,} adet sıfır")
        direct = "\n".join(lines)
    else:
        pretty = f"{val:,}".replace(",", ".") if isinstance(val, int) and abs(val) >= 10000 else exact_str
        if lang == "en":
            direct = f"**`{display}`** = **`{exact_str}`**"
        else:
            direct = f"**`{display}`** = **`{pretty}`**" + (f" (`{exact_str}`)" if pretty != exact_str else "")

    is_pure_math_q = len(query.split()) <= 12 and not re.search(
        r"\b(indirim|kdv|mağaza|ceket|tl'lik|dolar|euro|hava|derece|ülke|şehir|tarih|kim|nerede)\b",
        query,
        re.IGNORECASE,
    )

    return {
        "tool": "Kesin Matematik Motoru",
        "title": "Kesin Matematik Hesaplayıcı",
        "body": f"İfade: {display} | Kesin Sonuç: {exact_str[:500]}" + (f" ({digits} basamak)" if digits > 18 else ""),
        "url": "",
        "standalone": is_pure_math_q or (isinstance(val, int) and digits > 18),
        "direct_reply": direct if (is_pure_math_q or (isinstance(val, int) and digits > 18)) else "",
        "needs_llm_explain": wants_explain,
    }


_WEATHER_CITY_SUFFIX_EXCEPTIONS = frozenset({
    "isparta", "niğde", "nigde", "kanada", "canada", "florida", "nevada", "grenada",
    "adelaide", "belgrade", "luanda", "kampala", "malta", "jakarta", "kolkata",
    "bogota", "atlanta", "osaka", "sparta", "granada", "merida", "verona", "roda",
})


def _strip_tr_city_suffix(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    if "'" in s or "’" in s:
        s = re.split(r"['’]", s, maxsplit=1)[0].strip()
        return s
    low = s.lower()
    if low in _WEATHER_CITY_SUFFIX_EXCEPTIONS:
        return s
    # Türkçe hal ekleri: Ankarada -> Ankara, Kayseride -> Kayseri, Pariste -> Paris, İzmirden -> İzmir, Ankaradaki -> Ankara
    m = re.match(r"^([A-Za-zÇĞİÖŞÜçğıöşü]{3,20}?)(?:daki|deki|taki|teki|nda|nde|da|de|ta|te|dan|den|tan|ten|nın|nin|nun|nün)$", s, re.IGNORECASE)
    if m and len(m.group(1)) >= 3:
        return m.group(1)
    return s


def _weather_city_candidates(query: str) -> List[str]:
    cands: List[str] = []

    def _add(val: str) -> None:
        v = (val or "").strip(" ,.?!")
        if len(v) >= 3 and v.lower() not in {x.lower() for x in cands}:
            cands.append(v)

    m_tr = re.search(
        r"\b([A-ZÇĞİÖŞÜa-zçğıöşü]{3,24}(?:['’][a-zçğıöşü]{1,5})?)\s+(?:bugün\s+|bugun\s+|yarın\s+|yarin\s+|şu\s+an\s+|su\s+an\s+|şuan\s+|suan\s+)?(?:hava|kaç\s+derece|kac\s+derece|yağmur|yagmur|kar\s+yağ|sıcaklık|sicaklik)",
        query,
        re.IGNORECASE,
    )
    if m_tr:
        raw_tok = m_tr.group(1).strip()
        stripped = _strip_tr_city_suffix(raw_tok)
        skip_words = {
            "bugün", "bugun", "yarın", "yarin", "şu", "su", "an", "şuan", "suan",
            "şimdi", "simdi", "peki", "acaba", "türkiye", "turkiye", "burada", "orada",
            "dışarıda", "disarida", "dışarda", "disarda", "ve", "ile", "için", "icin",
        }
        if stripped.lower() not in skip_words:
            _add(stripped)
        if raw_tok.lower() not in skip_words and "'" not in raw_tok and "’" not in raw_tok:
            _add(raw_tok)

    m_en = re.search(r"\b(?:in|for|at)\s+([A-Za-zÇĞİÖŞÜçğıöşü\s]{3,24}?)(?:\?|$|\s+today|\s+tomorrow|\s+now)", query, re.IGNORECASE)
    if m_en:
        _add(m_en.group(1).strip())
    m_en_pre = re.search(r"^\s*([A-Za-zÇĞİÖŞÜçğıöşü]{3,20})\s+(?:weather|temperature|forecast)\b", query, re.IGNORECASE)
    if m_en_pre and m_en_pre.group(1).lower() not in ("the", "today", "tomorrow", "current", "live", "local"):
        _add(m_en_pre.group(1).strip())

    q_norm = _norm_ascii(query)
    for city in (
        "Ankara", "İstanbul", "İzmir", "Bursa", "Antalya", "Adana", "Konya", "Kayseri",
        "Trabzon", "Eskişehir", "Gaziantep", "Samsun", "Mersin", "Diyarbakır", "Kocaeli",
        "Şanlıurfa", "Malatya", "Erzurum", "Van", "Denizli", "Sakarya", "Muğla", "Aydın",
        "Manisa", "Balıkesir", "Tekirdağ", "Hatay", "Kahramanmaraş", "Sivas", "Elazığ",
        "Çanakkale", "Edirne", "Isparta", "Niğde", "Bolu", "Rize", "Ordu", "Giresun",
        "Mardin", "Kars", "Ağrı", "London", "Paris", "New York", "Berlin", "Tokyo",
    ):
        if _norm_ascii(city) in q_norm:
            _add(city)

    if not cands:
        cands.append("Ankara")
    return cands


def _extract_city_for_weather(query: str) -> str:
    return _weather_city_candidates(query)[0]


def try_weather_tool(query: str, lang: str = "tr") -> Optional[Dict[str, str]]:
    if not WEATHER_TRIGGERS.search(query):
        return None
    try:
        loc = None
        for city in _weather_city_candidates(query)[:4]:
            g_url = "https://geocoding-api.open-meteo.com/v1/search?" + urllib.parse.urlencode(
                {"name": city, "count": 1, "language": lang, "format": "json"}
            )
            geo_data = json.loads(urllib.request.urlopen(urllib.request.Request(g_url, headers={"User-Agent": "YZO205/5.1"}), timeout=4).read().decode("utf-8"))
            if geo_data.get("results"):
                loc = geo_data["results"][0]
                break
        if not loc:
            return None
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

        if lang == "en":
            body = (
                f"Live Exchange Rates (Updated: {updated}): "
                f"1 USD = {usd_try:.2f} TRY | 1 EUR = {eur_try:.2f} TRY | 1 GBP = {gbp_try:.2f} TRY"
                f"{extra_calc.replace('Hesaplanan:', 'Converted:').replace(' TL', ' TRY')}"
            )
        else:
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


def _format_trt_age(dt_utc: datetime, lang: str = "tr") -> str:
    now_trt = datetime.now(TRT_TZ)
    dt_trt = dt_utc.astimezone(TRT_TZ)
    diff_s = max(0, int((now_trt - dt_trt).total_seconds()))
    if diff_s < 120:
        age = "az önce" if lang == "tr" else "just now"
    elif diff_s < 3600:
        mins = diff_s // 60
        age = f"{mins} dk önce" if lang == "tr" else f"{mins}m ago"
    elif diff_s < 86400:
        hrs = diff_s // 3600
        age = f"{hrs} saat önce" if lang == "tr" else f"{hrs}h ago"
    else:
        days = diff_s // 86400
        age = f"{days} gün önce" if lang == "tr" else f"{days}d ago"
    if lang == "tr":
        stamp = f"{dt_trt.day} {TR_MONTHS[dt_trt.month]} {dt_trt.year} {dt_trt.strftime('%H:%M')}"
    else:
        stamp = dt_trt.strftime("%b %d, %Y %H:%M TRT")
    return f"{stamp} ({age})"


def try_earthquake_tool(query: str, lang: str = "tr") -> Optional[Dict[str, object]]:
    """Canlı EMSC/Sismoloji API ile Türkiye ve Dünya son depremlerini anlık (~10 sn gecikmeyle) çeker."""
    if not EARTHQUAKE_TRIGGERS.search(query):
        return None
    # Tarihi büyük depremler soruluyorsa (1999 Gölcük, 2023 Maraş vb.) canlı listeye zorlama!
    if re.search(r"\b(19\d{2}|20[01]\d|202[0-4]|gölcük|marmara\s+depremi|maraş\s+depremi|6\s+şubat|tarihi|nedir|nasıl\s+oluşur)\b", query, re.I):
        return None

    is_global = bool(re.search(r"\b(dünya|dunya|world|global|japonya|japan|amerika|california)\b", query, re.I))
    params = {"format": "json", "limit": 8}
    if is_global:
        params["minmag"] = 4.5
    else:
        params.update({"minmag": 2.0, "minlat": 35.0, "maxlat": 42.5, "minlon": 25.5, "maxlon": 45.0})

    try:
        url = "https://www.seismicportal.eu/fdsnws/event/1/query?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"User-Agent": "YZO205-YEKAI/5.4"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        feats = data.get("features") or []
        if not feats:
            return None

        title_h = (
            ("### 🌍 Dünya Son Depremler (Canlı)" if is_global else "### 📍 Türkiye Son Depremler (Canlı)")
            if lang == "tr"
            else ("### 🌍 Latest Global Earthquakes (Live)" if is_global else "### 📍 Latest Earthquakes in Türkiye (Live)")
        )
        if lang == "en":
            lines = [title_h, "", "| Time (TRT) | Mag | Depth | Location |", "|---|---:|---:|---|"]
        else:
            lines = [title_h, "", "| Zaman (TSİ) | Büyüklük | Derinlik | Bölge |", "|---|---:|---:|---|"]

        for f in feats[:8]:
            props = f.get("properties") or {}
            t_raw = props.get("time") or ""
            try:
                dt_u = datetime.fromisoformat(t_raw.replace("Z", "+00:00"))
                t_disp = _format_trt_age(dt_u, lang)
            except Exception:
                t_disp = t_raw[:16]
            mag = props.get("mag")
            mag_s = f"**{float(mag):.1f}**" if mag is not None else "-"
            depth = props.get("depth")
            depth_s = f"{float(depth):.1f} km" if depth is not None else "-"
            loc = (props.get("flynn_region") or "-").title()
            lines.append(f"| {t_disp} | {mag_s} | {depth_s} | {loc} |")

        direct = "\n".join(lines)
        return {
            "tool": "Canlı Deprem Takibi",
            "title": "Anlık Deprem Verileri",
            "body": direct,
            "url": "",
            "standalone": True,
            "direct_reply": direct,
            "needs_llm_explain": False,
        }
    except Exception:
        return None


def try_crypto_gold_tool(query: str, lang: str = "tr") -> Optional[Dict[str, object]]:
    """Binance canlı ticker + anlık USD/TRY kuruyla saniyelik kripto (BTC/ETH/SOL/XRP/BNB/DOGE) ve Altın (Ons/Gram/Çeyrek) fiyatları."""
    if not CRYPTO_GOLD_TRIGGERS.search(query):
        return None
    if re.search(r"\b(nedir|nasıl\s+çalışır|tarihi|kim\s+kurdu|what\s+is)\b", query, re.I):
        return None

    try:
        symbols = '["BTCUSDT","ETHUSDT","SOLUSDT","XRPUSDT","BNBUSDT","DOGEUSDT","PAXGUSDT"]'
        b_url = "https://api.binance.com/api/v3/ticker/24hr?symbols=" + urllib.parse.quote(symbols)
        fx_url = "https://open.er-api.com/v6/latest/USD"
        res_pair = _run_pool_bounded(
            [(_http_get_json, (b_url, 3.0)), (_http_get_json, (fx_url, 3.0))],
            timeout=3.5,
            max_workers=2,
        )
        tickers = next((x for x in res_pair if isinstance(x, list)), None)
        fx_data = next((x for x in res_pair if isinstance(x, dict)), None)
        if not tickers or not fx_data:
            return None

        usd_try = float((fx_data.get("rates") or {}).get("TRY", 0))
        tmap = {item["symbol"]: item for item in tickers if isinstance(item, dict) and "symbol" in item}
        if not tmap or usd_try <= 0:
            return None

        q_low = _norm_ascii(query)
        wants_gold = bool(re.search(r"(altin|gold|ons|gram|ceyrek)", q_low))
        wants_crypto = bool(re.search(r"(bitcoin|btc|ethereum|eth|solana|xrp|ripple|bnb|doge|kripto|crypto)", q_low))

        now_s = datetime.now(TRT_TZ).strftime("%H:%M TRT" if lang == "en" else "%H:%M TSİ")
        sections: List[str] = []

        if wants_gold and "PAXGUSDT" in tmap:
            ons_usd = float(tmap["PAXGUSDT"]["lastPrice"])
            chg = float(tmap["PAXGUSDT"]["priceChangePercent"])
            gram_tl = (ons_usd * usd_try) / 31.1034768
            ceyrek_tl = gram_tl * 1.632
            yarim_tl = ceyrek_tl * 2
            tam_tl = ceyrek_tl * 4
            sign = "+" if chg >= 0 else ""
            if lang == "en":
                sections.append(
                    f"### 🥇 Live Gold Prices ({now_s})\n\n"
                    f"| Type | Price | 24h |\n|---|---:|---:|\n"
                    f"| Spot Gold (1 oz) | **${ons_usd:,.2f}** | {sign}{chg:.2f}% |\n"
                    f"| Gram Gold (TRY) | **{gram_tl:,.2f} TL** | {sign}{chg:.2f}% |"
                )
            else:
                sections.append(
                    f"### 🥇 Canlı Altın Fiyatları ({now_s})\n\n"
                    f"| Tür | Anlık Fiyat | 24s Değişim |\n|---|---:|---:|\n"
                    f"| **Gram Altın** | **{gram_tl:,.2f} TL** | {sign}{chg:.2f}% |\n"
                    f"| **Çeyrek Altın** (yaklaşık) | **{ceyrek_tl:,.2f} TL** | {sign}{chg:.2f}% |\n"
                    f"| **Yarım Altın** (yaklaşık) | **{yarim_tl:,.2f} TL** | {sign}{chg:.2f}% |\n"
                    f"| **Tam Altın** (yaklaşık) | **{tam_tl:,.2f} TL** | {sign}{chg:.2f}% |\n"
                    f"| **Ons Altın** | **${ons_usd:,.2f}** | {sign}{chg:.2f}% |"
                )

        if wants_crypto or not wants_gold:
            coin_defs = [
                ("BTCUSDT", "Bitcoin (BTC)", ("bitcoin", "btc")),
                ("ETHUSDT", "Ethereum (ETH)", ("ethereum", "eth")),
                ("SOLUSDT", "Solana (SOL)", ("solana", "sol")),
                ("XRPUSDT", "XRP", ("xrp", "ripple")),
                ("BNBUSDT", "BNB", ("bnb",)),
                ("DOGEUSDT", "Dogecoin (DOGE)", ("doge",)),
            ]
            mentioned = [c for c in coin_defs if any(k in q_low for k in c[2])]
            show_coins = mentioned if mentioned else coin_defs
            if lang == "en":
                c_lines = [f"### 🪙 Live Crypto Prices ({now_s})", "", "| Coin | USD | TRY | 24h |", "|---|---:|---:|---:|"]
            else:
                c_lines = [f"### 🪙 Canlı Kripto Fiyatları ({now_s})", "", "| Kripto | Dolar (USD) | Türk Lirası (TL) | 24s |", "|---|---:|---:|---:|"]
            for sym, label, _ in show_coins:
                if sym not in tmap:
                    continue
                p_usd = float(tmap[sym]["lastPrice"])
                p_try = p_usd * usd_try
                chg = float(tmap[sym]["priceChangePercent"])
                sign = "+" if chg >= 0 else ""
                usd_fmt = f"${p_usd:,.4f}" if p_usd < 2 else f"${p_usd:,.2f}"
                try_fmt = f"{p_try:,.2f} TL"
                c_lines.append(f"| **{label}** | **{usd_fmt}** | {try_fmt} | {sign}{chg:.2f}% |")
            sections.append("\n".join(c_lines))

        direct = "\n\n".join(sections)
        return {
            "tool": "Anlık Piyasa & Altın/Kripto",
            "title": "Canlı Piyasa Verileri",
            "body": direct,
            "url": "",
            "standalone": True,
            "direct_reply": direct,
            "needs_llm_explain": False,
        }
    except Exception:
        return None


_LEAGUE_MAP = [
    (re.compile(r"\b(premier\s*lig|premier\s*league|ingiltere\s*ligi|epl)\b", re.I), "eng.1", "Premier League"),
    (re.compile(r"\b(la\s*liga|ispanya\s*ligi)\b", re.I), "esp.1", "La Liga"),
    (re.compile(r"\b(bundesliga|almanya\s*ligi)\b", re.I), "ger.1", "Bundesliga"),
    (re.compile(r"\b(serie\s*a|italya\s*ligi)\b", re.I), "ita.1", "Serie A"),
    (re.compile(r"\b(ligue\s*1|fransa\s*ligi)\b", re.I), "fra.1", "Ligue 1"),
    (re.compile(r"\b(şampiyonlar\s*ligi|sampiyonlar\s*ligi|champions\s*league|ucl)\b", re.I), "uefa.champions", "UEFA Şampiyonlar Ligi"),
    (re.compile(r"\b(avrupa\s*ligi|europa\s*league|uel)\b", re.I), "uefa.europa", "UEFA Avrupa Ligi"),
    (re.compile(r"\b(konferans\s*ligi|conference\s*league|uecl)\b", re.I), "uefa.europa.conf", "UEFA Konferans Ligi"),
    (
        re.compile(
            r"\b(süper\s*lig|super\s*lig|türkiye\s*ligi|tff|galatasaray|fenerbahçe|fenerbahce|"
            r"beşiktaş|besiktas|trabzonspor|samsunspor|göztepe|goztepe|başakşehir|basaksehir|"
            r"eyüpspor|eyupspor|konyaspor|kayserispor|antalyaspor|alanyaspor|kasımpaşa|kasimpasa|"
            r"gaziantep|rizespor|sivasspor|kocaelispor|gençlerbirliği|bodrum|hatayspor)\b",
            re.I,
        ),
        "tur.1",
        "Trendyol Süper Lig",
    ),
]


def _detect_sports_league(query: str) -> Tuple[str, str]:
    for pat, code, name in _LEAGUE_MAP:
        if pat.search(query):
            return code, name
    return "tur.1", "Trendyol Süper Lig"


def _fetch_espn_standings(league_code: str) -> List[Dict[str, str]]:
    url = f"https://site.api.espn.com/apis/v2/sports/soccer/{league_code}/standings"
    req = urllib.request.Request(url, headers={"User-Agent": "YZO205-YEKAI/5.2"})
    with urllib.request.urlopen(req, timeout=5.5) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    entries = []
    if data.get("children"):
        for ch in data["children"]:
            entries.extend(ch.get("standings", {}).get("entries", []) or [])
    elif data.get("standings"):
        entries = data["standings"].get("entries", []) or []

    rows: List[Dict[str, str]] = []
    for idx, e in enumerate(entries, start=1):
        team_obj = e.get("team") or {}
        team_name = team_obj.get("displayName") or team_obj.get("shortDisplayName") or team_obj.get("name") or "?"
        smap: Dict[str, str] = {}
        for st in e.get("stats") or []:
            val = st.get("displayValue")
            if val is None and st.get("value") is not None:
                fv = float(st["value"])
                val = str(int(fv)) if fv.is_integer() else str(fv)
            vstr = str(val if val is not None else "-")
            if st.get("name"):
                smap[st["name"].lower()] = vstr
            if st.get("abbreviation"):
                smap[st["abbreviation"].lower()] = vstr

        rank_str = smap.get("rank") or smap.get("rk") or str(idx)
        try:
            rank_num = int(float(rank_str))
        except Exception:
            rank_num = idx
        rows.append(
            {
                "rank_num": str(rank_num),
                "rank": str(rank_num),
                "team": team_name,
                "played": smap.get("gamesplayed") or smap.get("gp") or "-",
                "wins": smap.get("wins") or smap.get("w") or "-",
                "draws": smap.get("ties") or smap.get("draws") or smap.get("d") or "-",
                "losses": smap.get("losses") or smap.get("l") or "-",
                "gd": smap.get("pointdifferential") or smap.get("gd") or "-",
                "pts": smap.get("points") or smap.get("pts") or smap.get("p") or "-",
            }
        )

    rows.sort(key=lambda r: int(r["rank_num"]))
    return rows


def _fetch_wiki_superlig_standings() -> List[Dict[str, str]]:
    """ESPN erişilemezse Wikipedia 2026-27 Süper Lig tablosundan yedek canlı puan durumu çeker."""
    now = datetime.now()
    season = f"{now.year}-{str(now.year + 1)[2:]}" if now.month >= 7 else f"{now.year - 1}-{str(now.year)[2:]}"
    page = f"{season}_Süper_Lig"
    url = "https://tr.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
        {"action": "parse", "page": page, "prop": "text", "redirects": 1, "format": "json"}
    )
    req = urllib.request.Request(url, headers={"User-Agent": "YZO205-YEKAI/5.2"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        p_html = json.loads(resp.read().decode("utf-8")).get("parse", {}).get("text", {}).get("*", "")
    if not p_html:
        return []
    tbl = _WikiTableExtractor()
    tbl.feed(p_html)
    out: List[Dict[str, str]] = []
    for r in tbl.rows:
        # Puan durumu satırı: [Sıra, Takım, O, G, B, M, A, Y, Av, P]
        if len(r) >= 9 and r[0].isdigit() and not r[1].isdigit():
            out.append(
                {
                    "rank": r[0],
                    "team": r[1],
                    "played": r[2],
                    "wins": r[3],
                    "draws": r[4],
                    "losses": r[5],
                    "gd": r[8] if len(r) >= 10 else r[-2],
                    "pts": r[9] if len(r) >= 10 else r[-1],
                }
            )
    return out[:20]


def _fetch_espn_scoreboard(league_code: str) -> List[Dict[str, str]]:
    url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{league_code}/scoreboard"
    req = urllib.request.Request(url, headers={"User-Agent": "YZO205-YEKAI/5.2"})
    with urllib.request.urlopen(req, timeout=5.5) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    out: List[Dict[str, str]] = []
    for ev in (data.get("events") or [])[:12]:
        comp = (ev.get("competitions") or [{}])[0]
        comps = comp.get("competitors") or []
        if len(comps) < 2:
            continue
        home = next((c for c in comps if c.get("homeAway") == "home"), comps[0])
        away = next((c for c in comps if c.get("homeAway") == "away"), comps[1])
        h_name = (home.get("team") or {}).get("shortDisplayName") or "?"
        a_name = (away.get("team") or {}).get("shortDisplayName") or "?"
        h_sc = home.get("score") or "-"
        a_sc = away.get("score") or "-"
        status = ((ev.get("status") or {}).get("type") or {}).get("shortDetail") or ""
        out.append({"home": h_name, "away": a_name, "score": f"{h_sc} - {a_sc}", "status": status})
    return out


_ESPN_TEAMS_CACHE: Dict[str, List[Dict[str, str]]] = {}

_TEAM_LEAGUE_HINTS = [
    (re.compile(r"\b(?:manchester\s+united|man\s*utd|man\s*united|manchester\s+city|man\s*city|liverpool|arsenal|chelsea|tottenham|spurs|newcastle|aston\s+villa|west\s+ham|brighton|everton|fulham|brentford|crystal\s+palace|nottingham|wolves|bournemouth)(?:['’]?[a-z]{0,5})\b", re.I), "eng.1"),
    (re.compile(r"\b(?:real\s+madrid|barcelona|barca|atletico\s+madrid|sevilla|valencia|villarreal|athletic\s+bilbao|real\s+sociedad|betis|girona)(?:['’]?[a-z]{0,5})\b", re.I), "esp.1"),
    (re.compile(r"\b(?:bayern|dortmund|leverkusen|leipzig|frankfurt|stuttgart|wolfsburg|freiburg|werder)(?:['’]?[a-z]{0,5})\b", re.I), "ger.1"),
    (re.compile(r"\b(?:juventus|inter|ac\s+milan|milan|napoli|roma|lazio|atalanta|fiorentina|bologna)(?:['’]?[a-z]{0,5})\b", re.I), "ita.1"),
    (re.compile(r"\b(?:psg|paris\s+saint|marseille|lyon|monaco|lille|nice|lens)(?:['’]?[a-z]{0,5})\b", re.I), "fra.1"),
    (re.compile(r"\b(?:galatasaray|cimbom|gs|fenerbahce|fener|fb|besiktas|bjk|trabzonspor|ts|samsunspor|goztepe|basaksehir|eyupspor|konyaspor|kayserispor|antalyaspor|alanyaspor|kasimpasa|gaziantep|rizespor|sivasspor|kocaelispor|genclerbirligi)(?:['’]?[a-z]{0,5})\b", re.I), "tur.1"),
]


def _norm_ascii(s: str) -> str:
    return (
        _tr_lower(s or "")
        .replace("ç", "c").replace("ğ", "g").replace("ı", "i")
        .replace("ö", "o").replace("ş", "s").replace("ü", "u")
    )


def _run_pool_bounded(callables: List[Tuple[object, tuple]], timeout: float, max_workers: int = 8) -> List[object]:
    """Gerçek duvar saati zaman aşımı uygular; takılan thread'leri beklemeden hemen döner."""
    if not callables:
        return []
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(callables))))
    futs = [pool.submit(fn, *args) for fn, args in callables]
    results: List[object] = []
    try:
        done, _ = concurrent.futures.wait(futs, timeout=timeout)
        for fut in done:
            try:
                results.append(fut.result())
            except Exception:
                pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return results


def _http_get_json(url: str, timeout: float = 3.5) -> Optional[dict]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": HEADERS["User-Agent"],
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _get_espn_teams(league_code: str) -> List[Dict[str, str]]:
    if league_code in _ESPN_TEAMS_CACHE:
        return _ESPN_TEAMS_CACHE[league_code]
    url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{league_code}/teams"
    data = _http_get_json(url, timeout=3.5) or {}
    teams_out: List[Dict[str, str]] = []
    for sp in data.get("sports") or []:
        for lg in sp.get("leagues") or []:
            for wrap in lg.get("teams") or []:
                t = wrap.get("team") or {}
                tid = str(t.get("id") or "")
                if not tid:
                    continue
                names = [
                    t.get("displayName") or "",
                    t.get("shortDisplayName") or "",
                    t.get("name") or "",
                    t.get("nickname") or "",
                    t.get("location") or "",
                ]
                teams_out.append(
                    {
                        "id": tid,
                        "league": league_code,
                        "display": t.get("displayName") or t.get("shortDisplayName") or "",
                        "keys": " | ".join(_norm_ascii(n) for n in names if n),
                    }
                )
    if teams_out:
        _ESPN_TEAMS_CACHE[league_code] = teams_out
    return teams_out


def _find_team_for_query(query: str) -> Optional[Dict[str, str]]:
    q_norm = _norm_ascii(query)
    # Türkçe çekim eklerini temizle: "fenerbahceyi" -> "fenerbahce", "manchester unitedin" -> "manchester united"
    q_clean = re.sub(r"['’](?:nin|nun|in|un|yi|yu|da|de|ta|te|a|e|i|u)\b", "", q_norm)
    q_clean = re.sub(r"\b([a-z]{4,})(?:nin|nun|in|un|yi|yu)\b", r"\1", q_clean)

    target_leagues: List[str] = []
    for pat, lg in _TEAM_LEAGUE_HINTS:
        if pat.search(q_norm) or pat.search(q_clean):
            target_leagues.append(lg)
            break
    if not target_leagues:
        target_leagues = ["tur.1", "eng.1", "esp.1", "ger.1", "ita.1", "fra.1"]

    # Özel takma adlar
    alias_map = {
        "man utd": "manchester united",
        "man united": "manchester united",
        "man city": "manchester city",
        "barca": "barcelona",
        "psg": "paris saint-germain",
        "gs": "galatasaray",
        "cimbom": "galatasaray",
        "fb": "fenerbahce",
        "fener": "fenerbahce",
        "bjk": "besiktas",
        "ts": "trabzonspor",
    }
    search_blob = q_norm + " " + q_clean
    for ak, av in alias_map.items():
        if re.search(rf"\b{re.escape(ak)}\b", search_blob):
            search_blob += " " + av

    best = None
    best_len = 0
    for lg in target_leagues:
        try:
            teams = _get_espn_teams(lg)
        except Exception:
            continue
        for t in teams:
            for key in t["keys"].split(" | "):
                k = key.strip()
                if len(k) >= 4 and k in search_blob and len(k) > best_len:
                    best = t
                    best_len = len(k)
        if best:
            break
    return best


def _is_espn_event_completed(ev: dict) -> bool:
    comp = (ev.get("competitions") or [{}])[0]
    for st_obj in (comp.get("status"), ev.get("status")):
        if not isinstance(st_obj, dict):
            continue
        st_type = st_obj.get("type") or {}
        if st_type.get("completed") is True:
            return True
        if st_type.get("state") == "post" or str(st_type.get("id") or "") == "3":
            return True
    return False


def _espn_event_has_team(ev: dict, tid: str) -> bool:
    comp = (ev.get("competitions") or [{}])[0]
    for c in comp.get("competitors") or []:
        c_tid = str((c.get("team") or {}).get("id") or c.get("id") or "")
        if c_tid == tid:
            return True
    return False


def _extract_starters_from_summary(summary: dict, tid: str, team_display: str) -> Tuple[Dict[str, List[str]], List[str], str]:
    starters_by_pos: Dict[str, List[str]] = {"GK": [], "DF": [], "MF": [], "FW": []}
    all_starters: List[str] = []
    formation = ""
    if not summary or not summary.get("rosters"):
        return starters_by_pos, all_starters, formation

    target_roster = None
    norm_disp = _norm_ascii(team_display)
    for r_blk in summary.get("rosters") or []:
        t_obj = r_blk.get("team") or {}
        r_tid = str(t_obj.get("id") or "")
        r_name = _norm_ascii(t_obj.get("displayName") or t_obj.get("name") or "")
        if r_tid == tid or (norm_disp and norm_disp in r_name):
            target_roster = r_blk
            break
    if not target_roster:
        return starters_by_pos, all_starters, formation

    formation = str(target_roster.get("formation") or "").strip()
    roster_list = target_roster.get("roster") or []
    explicit_starters = [p for p in roster_list if p.get("starter") is True]
    picked = explicit_starters if explicit_starters else [p for p in roster_list if p.get("substitute") is False][:11]

    for p in picked:
        ath = p.get("athlete") or {}
        pname = ath.get("displayName") or ath.get("fullName") or ath.get("shortName") or ""
        if not pname:
            continue
        jersey = p.get("jersey") or ath.get("jersey") or ""
        label = f"{pname} (#{jersey})" if jersey else pname
        all_starters.append(label)
        pos_obj = p.get("position") or ath.get("position") or {}
        p_abbr = (pos_obj.get("abbreviation") or pos_obj.get("name") or "").upper()
        if p_abbr in ("G", "GK") or "GOAL" in p_abbr:
            starters_by_pos["GK"].append(label)
        elif any(x in p_abbr for x in ("D", "CB", "LB", "RB", "WB", "DEF")):
            starters_by_pos["DF"].append(label)
        elif any(x in p_abbr for x in ("M", "MID")):
            starters_by_pos["MF"].append(label)
        else:
            starters_by_pos["FW"].append(label)

    return starters_by_pos, all_starters, formation


def _extract_goals_from_summary(
    summary: dict,
    team_name_by_id: Dict[str, str],
    lang: str = "tr",
) -> Dict[str, List[str]]:
    """ESPN maç özetinden (keyEvents + header.competitions[0].details) gerçek golcüleri ve dakikalarını çıkarır."""
    goals_by_team: Dict[str, List[str]] = {}
    seen_keys = set()
    if not isinstance(summary, dict):
        return goals_by_team

    def _add_goal(t_name: str, scorer: str, minute: str, is_pen: bool, is_og: bool):
        if not scorer:
            return
        dedup_k = (minute.strip(), _norm_ascii(scorer))
        if dedup_k in seen_keys:
            return
        seen_keys.add(dedup_k)
        tags = []
        if is_pen:
            tags.append("P")
        if is_og:
            tags.append("KK" if lang == "tr" else "OG")
        tag_s = f" ({', '.join(tags)})" if tags else ""
        min_s = f" {minute}" if minute else ""
        label = f"{scorer}{min_s}{tag_s}".strip()
        bucket = t_name or ("Diğer" if lang == "tr" else "Other")
        goals_by_team.setdefault(bucket, []).append(label)

    def _parse_event_list(ev_list: list):
        for ev in ev_list or []:
            if not isinstance(ev, dict):
                continue
            type_obj = ev.get("type")
            type_txt = (type_obj.get("text") if isinstance(type_obj, dict) else str(type_obj or "")).lower()
            raw_txt = str(ev.get("text") or ev.get("shortText") or "")
            raw_low = raw_txt.lower()
            is_goal = bool(ev.get("scoringPlay") is True) or (
                "goal" in type_txt and "no goal" not in type_txt and "disallowed" not in type_txt and "missed" not in type_txt
            )
            if not is_goal:
                continue

            clk = ev.get("clock")
            minute = str((clk.get("displayValue") if isinstance(clk, dict) else clk) or "").strip()

            t_obj = ev.get("team") or {}
            t_id = str(t_obj.get("id") or "")
            t_name = str(t_obj.get("displayName") or t_obj.get("shortDisplayName") or team_name_by_id.get(t_id, "")).strip()

            scorer = ""
            parts = ev.get("participants") or []
            if parts and isinstance(parts[0], dict):
                ath = parts[0].get("athlete") or parts[0]
                scorer = str(ath.get("displayName") or ath.get("fullName") or ath.get("shortName") or "").strip()
            if not scorer:
                invs = ev.get("athletesInvolved") or []
                if invs and isinstance(invs[0], dict):
                    scorer = str(invs[0].get("displayName") or invs[0].get("fullName") or invs[0].get("name") or "").strip()
            if not scorer and raw_txt:
                m_sc = re.search(r"(?:Goal![^.]*\.\s*|Own Goal by\s+)([A-ZÇĞİÖŞÜ][^,(]{2,40}?)\s*(?:\(|,)", raw_txt)
                if m_sc:
                    scorer = m_sc.group(1).strip()

            is_pen = bool(ev.get("penaltyKick")) or ("penalty" in type_txt) or ("penalty" in raw_low and "conceded" not in raw_low)
            is_og = bool(ev.get("ownGoal")) or ("own goal" in type_txt) or ("own goal" in raw_low)
            _add_goal(t_name, scorer, minute, is_pen, is_og)

    _parse_event_list(summary.get("keyEvents") or [])
    if not goals_by_team:
        hdr_comps = (summary.get("header") or {}).get("competitions") or []
        if hdr_comps and isinstance(hdr_comps[0], dict):
            _parse_event_list(hdr_comps[0].get("details") or [])
    return goals_by_team


def _fetch_team_last_match_lineup(
    query: str,
    lang: str = "tr",
    history: Optional[List[Dict[str, str]]] = None,
) -> Optional[Dict[str, object]]:
    team = _find_team_for_query(query)
    if not team and history:
        recent_blob = " ".join((m.get("content") or "") for m in history[-4:])
        team = _find_team_for_query(recent_blob)
    if not team:
        return None
    tid = team["id"]
    league = team["league"]
    t_disp = team["display"]

    # 1) Takımın son tamamlanan maçlarını 3 hızlı paralel ESPN kaynağından çek (schedule + fixture=false + son 35 gün scoreboard)
    now_u = datetime.now(timezone.utc)
    start_ymd = (now_u - timedelta(days=35)).strftime("%Y%m%d")
    end_ymd = now_u.strftime("%Y%m%d")
    candidate_urls = [
        f"https://site.api.espn.com/apis/site/v2/sports/soccer/{league}/teams/{tid}/schedule?fixture=false",
        f"https://site.api.espn.com/apis/site/v2/sports/soccer/{league}/teams/{tid}/schedule",
        f"https://site.api.espn.com/apis/site/v2/sports/soccer/{league}/scoreboard?dates={start_ymd}-{end_ymd}",
    ]
    fetched_payloads = _run_pool_bounded(
        [(_http_get_json, (u, 3.2)) for u in candidate_urls],
        timeout=3.6,
        max_workers=3,
    )

    completed_by_id: Dict[str, Tuple[str, dict]] = {}
    for payload in fetched_payloads:
        if not isinstance(payload, dict):
            continue
        for ev in payload.get("events") or []:
            eid = str(ev.get("id") or "")
            if not eid or eid in completed_by_id:
                continue
            if _is_espn_event_completed(ev) and _espn_event_has_team(ev, tid):
                completed_by_id[eid] = (ev.get("date") or "", ev)

    if not completed_by_id:
        return None

    completed = sorted(completed_by_id.values(), key=lambda x: x[0], reverse=True)

    # 2) En son 2 tamamlanan maçtan gerçek ilk 11 + golcüleri çek (aynı ESPN summary JSON'ından 0 ekstra gecikmeyle!)
    chosen_ev = completed[0][1]
    chosen_date_iso = completed[0][0]
    chosen_summary: Optional[dict] = None
    starters_by_pos: Dict[str, List[str]] = {"GK": [], "DF": [], "MF": [], "FW": []}
    all_starters: List[str] = []
    formation = ""

    for d_iso, ev in completed[:2]:
        event_id = str(ev.get("id") or "")
        if not event_id:
            continue
        sum_urls = [
            f"https://site.api.espn.com/apis/site/v2/sports/soccer/{league}/summary?event={event_id}",
            f"https://site.web.api.espn.com/apis/site/v2/sports/soccer/all/summary?event={event_id}",
        ]
        sum_payloads = _run_pool_bounded(
            [(_http_get_json, (u, 3.2)) for u in sum_urls],
            timeout=3.6,
            max_workers=2,
        )
        for sp in sum_payloads:
            if not isinstance(sp, dict):
                continue
            if chosen_summary is None:
                chosen_summary = sp
            sbp, asts, form = _extract_starters_from_summary(sp, tid, t_disp)
            if len(asts) >= 7:
                chosen_ev = ev
                chosen_date_iso = d_iso
                chosen_summary = sp
                starters_by_pos, all_starters, formation = sbp, asts, form
                break
        if all_starters:
            break

    # Maç skoru, kazanan & tarihi
    comp0 = (chosen_ev.get("competitions") or [{}])[0]
    comps = comp0.get("competitors") or []
    home = next((c for c in comps if c.get("homeAway") == "home"), comps[0] if comps else {})
    away = next((c for c in comps if c.get("homeAway") == "away"), comps[1] if len(comps) > 1 else {})
    h_team = home.get("team") or {}
    a_team = away.get("team") or {}
    h_name = h_team.get("displayName") or "?"
    a_name = a_team.get("displayName") or "?"
    team_name_by_id = {
        str(h_team.get("id") or home.get("id") or ""): h_name,
        str(a_team.get("id") or away.get("id") or ""): a_name,
    }
    h_sc_raw = home.get("score")
    a_sc_raw = away.get("score")
    h_sc = h_sc_raw.get("displayValue", "-") if isinstance(h_sc_raw, dict) else (h_sc_raw if h_sc_raw is not None else "-")
    a_sc = a_sc_raw.get("displayValue", "-") if isinstance(a_sc_raw, dict) else (a_sc_raw if a_sc_raw is not None else "-")

    outcome_tr = ""
    outcome_en = ""
    try:
        hi, ai = int(str(h_sc)), int(str(a_sc))
        if hi > ai:
            outcome_tr = f" • Kazanan: {h_name}"
            outcome_en = f" • Winner: {h_name}"
        elif ai > hi:
            outcome_tr = f" • Kazanan: {a_name}"
            outcome_en = f" • Winner: {a_name}"
        else:
            outcome_tr = " • Berabere"
            outcome_en = " • Draw"
    except Exception:
        pass

    goals_by_team = _extract_goals_from_summary(chosen_summary or {}, team_name_by_id, lang=lang)
    goals_parts = [f"{tn}: {', '.join(gl)}" for tn, gl in goals_by_team.items() if gl]
    goals_line_tr = f"**Goller:** {' | '.join(goals_parts)}" if goals_parts else ""
    goals_line_en = f"**Goals:** {' | '.join(goals_parts)}" if goals_parts else ""

    date_str = chosen_date_iso[:10]
    try:
        dt = datetime.strptime(date_str, "%Y-%m-%d")
        date_fmt = f"{dt.day} {TR_MONTHS[dt.month]} {dt.year}" if lang == "tr" else dt.strftime("%B %d, %Y")
    except Exception:
        date_fmt = date_str

    wants_goals_only = bool(re.search(r"\b(gol\w*|who\s+scored|goal\s*scorers?)\b", query, re.I)) and not bool(
        re.search(r"\b(ilk\s*11\w*|ilk\s*on\s*bir\w*|starting|lineup|kadro\w*)\b", query, re.I)
    )
    wants_lineup_only = bool(re.search(r"(ilk\s*11|ilk\s*on\s*bir|starting|lineup|kadro)", query, re.I))
    form_badge = f" • Diziliş: **{formation}**" if formation else ""
    form_badge_en = f" • Formation: **{formation}**" if formation else ""

    if lang == "en":
        title_h = f"### {t_disp} — Last Match Goals" if wants_goals_only else f"### {t_disp} — Last Match & Starting XI"
        lines = [
            title_h,
            f"**Match:** {h_name} **{h_sc} - {a_sc}** {a_name} ({date_fmt}{outcome_en}){'' if wants_goals_only else form_badge_en}",
        ]
        if goals_line_en:
            lines.append(goals_line_en)
        elif wants_goals_only:
            lines.append("_Goal scorer details were not published in the live feed for this match._")
        if not wants_goals_only:
            lines.append("")
            if all_starters:
                if starters_by_pos["GK"]:
                    lines.append(f"- **Goalkeeper:** {', '.join(starters_by_pos['GK'])}")
                if starters_by_pos["DF"]:
                    lines.append(f"- **Defenders:** {', '.join(starters_by_pos['DF'])}")
                if starters_by_pos["MF"]:
                    lines.append(f"- **Midfielders:** {', '.join(starters_by_pos['MF'])}")
                if starters_by_pos["FW"]:
                    lines.append(f"- **Forwards:** {', '.join(starters_by_pos['FW'])}")
            elif wants_lineup_only:
                lines.append("_The official starting XI roster for this match is not listed in the live feed yet._")
    else:
        title_h = f"### {t_disp} — Son Maç Golleri" if wants_goals_only else f"### {t_disp} — Son Maç ve İlk 11"
        lines = [
            title_h,
            f"**Maç:** {h_name} **{h_sc} - {a_sc}** {a_name} ({date_fmt}{outcome_tr}){'' if wants_goals_only else form_badge}",
        ]
        if goals_line_tr:
            lines.append(goals_line_tr)
        elif wants_goals_only:
            lines.append("_Bu maçın golcü bilgisi canlı veri akışında yer almıyor._")
        if not wants_goals_only:
            lines.append("")
            if all_starters:
                if starters_by_pos["GK"]:
                    lines.append(f"- **Kaleci:** {', '.join(starters_by_pos['GK'])}")
                if starters_by_pos["DF"]:
                    lines.append(f"- **Defans:** {', '.join(starters_by_pos['DF'])}")
                if starters_by_pos["MF"]:
                    lines.append(f"- **Orta Saha:** {', '.join(starters_by_pos['MF'])}")
                if starters_by_pos["FW"]:
                    lines.append(f"- **Forvet:** {', '.join(starters_by_pos['FW'])}")
            elif wants_lineup_only:
                lines.append("_Bu maçın resmi ilk 11 listesi canlı veri akışında henüz yayınlanmadı; eski kadro uydurulmadı._")

    direct = "\n".join(lines)
    missing_lineup = wants_lineup_only and not all_starters
    return {
        "tool": f"Canlı Maç & Kadro ({t_disp})",
        "title": f"{t_disp} Son Maç Bilgileri",
        "body": direct,
        "url": "",
        "standalone": not missing_lineup,
        "direct_reply": "" if missing_lineup else direct,
        "needs_llm_explain": False,
        "override_web_query": f"{t_disp} {h_name} {a_name} ilk 11 {date_str[:4]}" if missing_lineup else "",
    }


def try_sports_tool(
    query: str,
    lang: str = "tr",
    history: Optional[List[Dict[str, str]]] = None,
) -> Optional[Dict[str, object]]:
    is_lineup = bool(SPORTS_LINEUP_TRIGGERS.search(query))
    is_standings = bool(SPORTS_STANDINGS_TRIGGERS.search(query))
    is_scores = bool(SPORTS_SCORES_TRIGGERS.search(query))
    if not is_lineup and not is_standings and not is_scores:
        return None
    # Siyasi parti / seçim / genel sıralama sorularına karışmasın
    if not is_scores and not is_lineup and re.search(r"\b(parti|seçim|üniversite|ülke|nüfus|dağ|göl|ekonomi|en zengin)\b", query, re.I):
        return None

    # 0) Takımın son maçı / ilk 11 kadrosu / golcüleri sorulduysa doğrudan canlı ESPN maç özetinden çek!
    if is_lineup and not is_standings:
        try:
            lineup_res = _fetch_team_last_match_lineup(query, lang, history=history)
            if lineup_res:
                return lineup_res
        except Exception:
            pass
        if not is_scores:
            return None

    league_code, league_name = _detect_sports_league(query)
    wants_comment = bool(re.search(r"\b(yorumla|analiz et|kim şampiyon olur|değerlendir|analyze|comment)\b", query, re.I))

    try:
        if is_scores and not is_standings:
            matches = _fetch_espn_scoreboard(league_code)
            if not matches:
                return None
            if lang == "en":
                lines = [f"### {league_name} — Latest Matches", "", "| Home | Score | Away | Status |", "|---|---:|---|---|"]
            else:
                lines = [f"### {league_name} — Güncel Maçlar", "", "| Ev Sahibi | Skor | Deplasman | Durum |", "|---|---:|---|---|"]
            for m in matches:
                lines.append(f"| {m['home']} | **{m['score']}** | {m['away']} | {m['status']} |")
            direct = "\n".join(lines)
            return {
                "tool": f"Canlı Spor ({league_name})",
                "title": f"{league_name} Maç Sonuçları",
                "body": direct,
                "url": "",
                "standalone": True,
                "direct_reply": direct,
                "needs_llm_explain": wants_comment,
            }

        rows: List[Dict[str, str]] = []
        try:
            rows = _fetch_espn_standings(league_code)
        except Exception:
            rows = []
        if not rows and league_code == "tur.1":
            try:
                rows = _fetch_wiki_superlig_standings()
            except Exception:
                rows = []
        if not rows:
            return None

        # Belirli bir takım sorulduysa üstte özellikle vurgula
        q_low = query.lower().replace("ş", "s").replace("ğ", "g").replace("ü", "u").replace("ö", "o").replace("ç", "c").replace("ı", "i")
        highlight = ""
        for r in rows:
            t_norm = r["team"].lower().replace("ş", "s").replace("ğ", "g").replace("ü", "u").replace("ö", "o").replace("ç", "c").replace("ı", "i")
            first_tok = t_norm.split()[0]
            if len(first_tok) >= 4 and first_tok in q_low:
                if lang == "en":
                    highlight = f"**{r['team']}** is currently **#{r['rank']}** ({r['played']} played, **{r['pts']} pts**, GD {r['gd']}).\n\n"
                else:
                    highlight = f"**{r['team']}** şu an **{r['rank']}. sırada** (O: {r['played']}, G: {r['wins']}, B: {r['draws']}, M: {r['losses']}, Av: {r['gd']}, **{r['pts']} puan**).\n\n"
                break

        limit = 20 if len(rows) > 20 else len(rows)
        if lang == "en":
            header = [f"### {league_name} Standings", "", "| # | Team | P | W | D | L | GD | Pts |", "|---:|---|---:|---:|---:|---:|---:|---:|"]
        else:
            header = [f"### {league_name} Güncel Puan Durumu", "", "| # | Takım | O | G | B | M | Av | P |", "|---:|---|---:|---:|---:|---:|---:|---:|"]

        body_rows = [
            f"| {r['rank']} | {r['team']} | {r['played']} | {r['wins']} | {r['draws']} | {r['losses']} | {r['gd']} | **{r['pts']}** |"
            for r in rows[:limit]
        ]
        direct = highlight + "\n".join(header + body_rows)
        return {
            "tool": f"Canlı Puan Durumu ({league_name})",
            "title": f"{league_name} Puan Durumu",
            "body": direct,
            "url": "",
            "standalone": True,
            "direct_reply": direct,
            "needs_llm_explain": wants_comment,
        }
    except Exception:
        return None


_TR_LOWER_MAP = str.maketrans("IİÇĞÖŞÜ", "ıiçğöşü")
_TR_UPPER_MAP = str.maketrans("iıçğöşü", "İIÇĞÖŞÜ")


def _tr_lower(s: str) -> str:
    return (s or "").translate(_TR_LOWER_MAP).lower()


def _tr_upper(s: str) -> str:
    return (s or "").translate(_TR_UPPER_MAP).upper()


_TR_WORD_BANK: Dict[str, List[str]] = {
    "a": ["Armut", "Aslan", "Ayna", "Araba", "Ada", "Altın", "Akşam", "Ağaç", "Atölye", "Atlas"],
    "b": ["Balık", "Bulut", "Bahar", "Bilet", "Bayrak", "Bardak", "Bilim", "Boya", "Balkon", "Buzul"],
    "c": ["Ceviz", "Cam", "Ceket", "Cümle", "Ceylan", "Cadde", "Canlı", "Cüzdan"],
    "ç": ["Çiçek", "Çınar", "Çanta", "Çaydanlık", "Çizgi", "Çöl", "Çekirdek", "Çeşme"],
    "d": ["Deniz", "Dağ", "Defter", "Dalga", "Dünya", "Duman", "Derya", "Dolap", "Damlalık", "Destan"],
    "e": ["Elma", "Evren", "Ekmek", "Elmas", "Efsane", "Esenlik", "Eşya", "Enerji", "Ekran"],
    "f": ["Fener", "Fırtına", "Fidan", "Fincan", "Fırça", "Film", "Fındık", "Fosil"],
    "g": ["Güneş", "Gemi", "Gökyüzü", "Gölge", "Gitar", "Gül", "Gece", "Gezegen", "Gümüş"],
    "h": ["Hayal", "Harita", "Hava", "Hazine", "Halı", "Huzur", "Horoz", "Hikâye", "Halka"],
    "ı": ["Irmak", "Işık", "Isı", "Ihlamur", "Ispanak", "Ilgaz", "Işın"],
    "i": ["İnci", "İklim", "İnsan", "İskele", "İpek", "İstasyon", "İğne", "İlham", "İmza"],
    "j": ["Jeton", "Jale", "Jelibon", "Jokey", "Jeneratör"],
    "k": ["Kelebek", "Kitap", "Kalem", "Kartal", "Kale", "Kumsal", "Kış", "Köprü", "Kıvılcım", "Kaya"],
    "l": ["Limon", "Lale", "Lamba", "Liman", "Leopar", "Lokum", "Lavanta", "Liste"],
    "m": ["Mavi", "Mehtap", "Mektup", "Müzik", "Masal", "Martı", "Mercan", "Meyve", "Maden", "Mevsim"],
    "n": ["Nehir", "Nefes", "Nisan", "Nar", "Nokta", "Nergis", "Nota", "Nimet", "Nehir"],
    "o": ["Orman", "Okyanus", "Oyun", "Okul", "Ova", "Ocak", "Otobüs", "Oda"],
    "ö": ["Özgürlük", "Öykü", "Ördek", "Örnek", "Ömür", "Önlük", "Özlem"],
    "p": ["Papatya", "Pencere", "Pusula", "Perde", "Pamuk", "Palmiye", "Piyano", "Pazar", "Pırlanta"],
    "r": ["Rüzgâr", "Renk", "Rüya", "Resim", "Roman", "Rota", "Rehber", "Ritim", "Rıhtım"],
    "s": ["Sabah", "Sahil", "Saat", "Sevgi", "Sır", "Sandal", "Sözlük", "Sinek", "Su", "Sümbül"],
    "ş": ["Şehir", "Şiir", "Şelale", "Şafak", "Şemsiye", "Şarkı", "Şimşek", "Şeker"],
    "t": ["Toprak", "Tarla", "Tiyatro", "Tüy", "Taş", "Tren", "Teleskop", "Tuz", "Turuncu", "Tohum"],
    "u": ["Ufuk", "Uçak", "Umut", "Uğur", "Uyku", "Usta", "Uzay", "Uçurtma"],
    "ü": ["Üzüm", "Ülke", "Üçgen", "Ümit", "Ünlem", "Ütü"],
    "v": ["Vadi", "Vapur", "Vakit", "Vazo", "Volkan", "Vişne", "Veri"],
    "y": ["Yıldız", "Yağmur", "Yaprak", "Yolculuk", "Yelken", "Yaz", "Yakamoz", "Yüzük", "Yamaç"],
    "z": ["Zaman", "Zeytin", "Zirve", "Zümrüt", "Zarf", "Zil", "Zebra", "Zambak"],
}

_NON_GAME_SINGLE_WORDS = {
    "selam", "selamlar", "merhaba", "slm", "hey", "hi", "hello", "tamam", "ok", "okay", "peki",
    "evet", "hayır", "hayir", "yok", "dur", "bitti", "yeter", "çıkış", "cikis", "teşekkürler",
    "sağol", "eyvallah", "görüşürüz", "bay", "bye", "naber", "nasılsın", "iyiyim", "haha", "hahaha",
}


def try_letter_and_wordgame_tool(
    query: str,
    history: Optional[List[Dict[str, str]]] = None,
    lang: str = "tr",
) -> Optional[Dict[str, object]]:
    """Kesin harf/hece/sayma doğrulayıcı + hatasız Son Harften Kelime Türetme hakemi."""
    q = (query or "").strip()
    if not q:
        return None

    # 1) "anılar n ile mi başlıyor" / "anılar a ile başlamıyor mu" / "anılar a ile başlamıyormu" / "kelebek k ile mi bitiyor"
    m_sb = re.search(
        r'["\']?([a-zA-ZçğıöşüÇĞİÖŞÜ]{2,28})["\']?\s+(?:kelimesi\s+|sözcüğü\s+)?'
        r'["\']?([a-zA-ZçğıöşüÇĞİÖŞÜ])["\']?\s*(?:harfi(?:yle)?\s+)?ile\s+'
        r'(?:(mi|mı|mu|mü)\s+(başlıyor|basliyor|bitiyor)|(başlıyor|basliyor|bitiyor|başlamıyor|baslamiyor|bitmiyor)\s*(mu|mü|mı|mi))',
        q,
        re.IGNORECASE,
    )
    if m_sb:
        word = m_sb.group(1)
        asked_letter = m_sb.group(2)
        verb = (m_sb.group(4) or m_sb.group(5) or "").lower()
        is_end = "bit" in verb
        is_neg_q = bool(m_sb.group(5)) and ("mıyor" in verb or "miyor" in verb or "miyor" in verb)
        actual = _tr_upper(word[-1] if is_end else word[0])
        asked_u = _tr_upper(asked_letter)
        spelled = "-".join(list(word))
        pos_txt = "bitiyor" if is_end else "başlıyor"

        if actual == asked_u:
            if is_neg_q:
                direct = f'Evet, kesinlikle haklısın! **"{word}"** kelimesi **"{actual}"** harfiyle {pos_txt} (`{spelled}`).'
            else:
                direct = f'Evet, **"{word}"** kelimesi **"{actual}"** harfiyle {pos_txt} (`{spelled}`).'
        else:
            direct = f'Hayır! **"{word}"** kelimesi **"{asked_u}"** ile değil, **"{actual}"** harfiyle {pos_txt} (`{spelled}`).'

        return {
            "tool": "Kesin Harf Analizi",
            "title": "Harf Doğrulayıcı",
            "body": direct,
            "url": "",
            "standalone": True,
            "direct_reply": direct,
            "needs_llm_explain": False,
        }

    # 2) "X kelimesinde kaç tane Y var" / "how many r's in strawberry"
    m_cnt_tr = re.search(
        r'["\']?([a-zA-ZçğıöşüÇĞİÖŞÜ]{2,32})["\']?\s+(?:kelimesinde|sözcüğünde|içinde)\s+kaç\s+(?:tane|adet)\s+["\']?([a-zA-ZçğıöşüÇĞİÖŞÜ])["\']?',
        q,
        re.IGNORECASE,
    )
    m_cnt_en = re.search(
        r'\bhow\s+many\s+(?:letter\s+)?["\']?([a-zA-Z])["\']?(?:\'?s)?\s+(?:are\s+)?(?:there\s+)?in\s+(?:the\s+word\s+)?["\']?([a-zA-Z]{2,32})["\']?',
        q,
        re.IGNORECASE,
    )
    if m_cnt_tr or m_cnt_en:
        if m_cnt_tr:
            word, ch = m_cnt_tr.group(1), m_cnt_tr.group(2)
            cnt = _tr_lower(word).count(_tr_lower(ch))
            spelled = "-".join(list(word))
            direct = f'**"{word}"** kelimesinde tam **{cnt} adet "{_tr_upper(ch)}"** harfi var (`{spelled}`).'
        else:
            ch, word = m_cnt_en.group(1), m_cnt_en.group(2)
            cnt = word.lower().count(ch.lower())
            spelled = "-".join(list(word))
            direct = f'There are exactly **{cnt}** letter **"{ch.lower()}"**s in **"{word}"** (`{spelled}`).'
        return {
            "tool": "Kesin Harf Analizi",
            "title": "Harf Sayıcı",
            "body": direct,
            "url": "",
            "standalone": True,
            "direct_reply": direct,
            "needs_llm_explain": False,
        }

    # 3) "X kaç harfli / tersten nasıl yazılır / hangi harfle-neyle başlıyor-bitiyor"
    m_info = re.search(
        r'["\']?([a-zA-ZçğıöşüÇĞİÖŞÜ]{2,32})["\']?\s+(?:kelimesi\s+)?(kaç\s+harfli|kac\s+harfli|tersten\s+nasıl|tersten\s+yazılışı|hangi\s+harfle\s+başlıyor|hangi\s+harfle\s+bitiyor|ne\s+ile\s+başlıyor|neyle\s+başlıyor|ne\s+ile\s+bitiyor|neyle\s+bitiyor)',
        q,
        re.IGNORECASE,
    )
    if m_info:
        word = m_info.group(1)
        kind = m_info.group(2).lower()
        spelled = "-".join(list(word))
        if "kaç" in kind or "kac" in kind:
            direct = f'**"{word}"** kelimesi **{len(word)} harflidir** (`{spelled}`).'
        elif "tersten" in kind:
            direct = f'**"{word}"** kelimesinin tersten yazılışı: **`{word[::-1]}`**'
        elif "bitiyor" in kind:
            direct = f'**"{word}"** kelimesi **"{_tr_upper(word[-1])}"** harfiyle bitiyor (`{spelled}`).'
        else:
            direct = f'**"{word}"** kelimesi **"{_tr_upper(word[0])}"** harfiyle başlıyor (`{spelled}`).'
        return {
            "tool": "Kesin Harf Analizi",
            "title": "Kelime İnceleyici",
            "body": direct,
            "url": "",
            "standalone": True,
            "direct_reply": direct,
            "needs_llm_explain": False,
        }

    # 4) Aktif "Son Harften Kelime Türetme" Oyunu Hakemi & Oyuncusu!
    if history:
        recent_text = " ".join((m.get("content") or "") for m in history[-6:])
        game_active = bool(
            re.search(
                r"(kelime\s+oyun|son\s+harf|baş\s+harfiyle\s+başlayan|kelime\s+türet|oyun\s+oynuyorduk|sıra\s+sende.*harf)",
                recent_text,
                re.IGNORECASE,
            )
        )
        m_single = re.fullmatch(r"([a-zA-ZçğıöşüÇĞİÖŞÜ]{2,22})[.!?]?", q)
        if game_active and m_single:
            user_word = m_single.group(1)
            uw_low = _tr_lower(user_word)
            if uw_low not in _NON_GAME_SINGLE_WORDS:
                last_ch = uw_low[-1]
                # ğ ile biten kelime gelirse sondan bir önceki harfe geç
                if last_ch == "ğ" and len(uw_low) >= 2:
                    last_ch = uw_low[-2]
                candidates = _TR_WORD_BANK.get(last_ch, [])
                used_low = set(re.findall(r"[a-zçğıöşü]{2,}", _tr_lower(recent_text)))
                used_low.add(uw_low)
                pick = next((w for w in candidates if _tr_lower(w) not in used_low), candidates[0] if candidates else "")
                if pick:
                    next_ch = _tr_upper(pick[-1] if _tr_lower(pick[-1]) != "ğ" else pick[-2])
                    direct = (
                        f"**{pick}**! (`{user_word}` → **{_tr_upper(last_ch)}** ile başlayan **{pick}**)\n\n"
                        f"Sıra sende: **{next_ch}** harfiyle başlayan bir kelime söyle! 🎯"
                    )
                    return {
                        "tool": "Kelime Oyunu Motoru",
                        "title": "Son Harften Kelime Oyunu",
                        "body": direct,
                        "url": "",
                        "standalone": True,
                        "direct_reply": direct,
                        "needs_llm_explain": False,
                    }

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

_WORLD_CLOCK_CITIES = [
    (re.compile(r"\b(new\s*york|washington|miami|boston|abd\s+doğu|amerika\s+doğu)\b", re.I), "New York", "America/New_York", -5),
    (re.compile(r"\b(los\s*angeles|san\s*francisco|kaliforniya|california|las\s*vegas)\b", re.I), "Los Angeles", "America/Los_Angeles", -8),
    (re.compile(r"\b(chicago|texas|dallas|houston)\b", re.I), "Chicago", "America/Chicago", -6),
    (re.compile(r"\b(toronto|kanada|canada|montreal|ottawa)\b", re.I), "Toronto", "America/Toronto", -5),
    (re.compile(r"\b(londra|london|ingiltere|birleşik\s+krallık|uk|manchester)\b", re.I), "Londra", "Europe/London", 0),
    (re.compile(r"\b(berlin|almanya|germany|münih|munih|frankfurt|hamburg)\b", re.I), "Berlin", "Europe/Berlin", 1),
    (re.compile(r"\b(paris|fransa|france)\b", re.I), "Paris", "Europe/Paris", 1),
    (re.compile(r"\b(roma|rome|italya|italy|milano|milan)\b", re.I), "Roma", "Europe/Rome", 1),
    (re.compile(r"\b(madrid|ispanya|spain|barselona|barcelona)\b", re.I), "Madrid", "Europe/Madrid", 1),
    (re.compile(r"\b(amsterdam|hollanda|netherlands)\b", re.I), "Amsterdam", "Europe/Amsterdam", 1),
    (re.compile(r"\b(viyana|vienna|avusturya|austria)\b", re.I), "Viyana", "Europe/Vienna", 1),
    (re.compile(r"\b(zürih|zurih|zurich|isviçre|isvicre|switzerland)\b", re.I), "Zürih", "Europe/Zurich", 1),
    (re.compile(r"\b(atina|athens|yunanistan|greece)\b", re.I), "Atina", "Europe/Athens", 2),
    (re.compile(r"\b(lefkoşa|lefkosa|kıbrıs|kibris|cyprus)\b", re.I), "Lefkoşa", "Asia/Nicosia", 2),
    (re.compile(r"\b(kahire|cairo|mısır|misir|egypt)\b", re.I), "Kahire", "Africa/Cairo", 2),
    (re.compile(r"\b(moskova|moscow|rusya|russia)\b", re.I), "Moskova", "Europe/Moscow", 3),
    (re.compile(r"\b(mekke|mecca|riyad|riyadh|suudi\s+arabistan)\b", re.I), "Riyad / Mekke", "Asia/Riyadh", 3),
    (re.compile(r"\b(bakü|baku|azerbaycan|azerbaijan)\b", re.I), "Bakü", "Asia/Baku", 4),
    (re.compile(r"\b(dubai|abu\s*dabi|birleşik\s+arap\s+emirlikleri|bae)\b", re.I), "Dubai", "Asia/Dubai", 4),
    (re.compile(r"\b(pekin|beijing|şanghay|sanghay|shanghai|çin|cin|china)\b", re.I), "Pekin", "Asia/Shanghai", 8),
    (re.compile(r"\b(seul|seoul|güney\s+kore|guney\s+kore|kore|korea)\b", re.I), "Seul", "Asia/Seoul", 9),
    (re.compile(r"\b(tokyo|japonya|japan|osaka)\b", re.I), "Tokyo", "Asia/Tokyo", 9),
    (re.compile(r"\b(sidney|sydney|avustralya|australia|melbourne)\b", re.I), "Sidney", "Australia/Sydney", 11),
    (re.compile(r"\b(sao\s*paulo|brezilya|brazil|rio)\b", re.I), "São Paulo", "America/Sao_Paulo", -3),
    (re.compile(r"\b(utc|gmt)\b", re.I), "UTC (Evrensel Saat)", "UTC", 0),
]

_DATETIME_EXCLUDE_RE = re.compile(
    r"\b(saat\s+kaçta|saat\s+kacta|maç\w*|mac\w*|namaz|ezan|iftar|sahur|imsak|seans|uçak|ucak|otobüs|otobus|tren|"
    r"sınav|sinav|vizyon|yayın|yayin|"
    r"doğum\s+tarih\w*|dogum\s+tarih\w*|ölüm\s+tarih\w*|olum\s+tarih\w*|kuruluş\s+tarih\w*|kurulus\s+tarih\w*|"
    r"fethi|fetih|osmanlı|osmanli|selçuklu|selcuklu|cumhuriyet\w*|savaş\w*|savas\w*|antlaşma\w*|devrim\w*|"
    r"ne\s+zaman\s+(?:kuruldu|doğdu|dogdu|öldü|oldu|başladı|basladi|bitti|çıktı|cikti|yapıldı|yapildi))\b",
    re.IGNORECASE,
)

_TIME_QUERY_RE = re.compile(
    r"(?:"
    r"\b(?:aktif\s+|güncel\s+|guncel\s+|canlı\s+|canli\s+|şu\s*an\w*\s+|su\s*an\w*\s+|şimdi\s+|simdi\s+)?saat\s+kaç(?:\b|tır|tir|dır|dir|mı|mi|oldu)"
    r"|\bsaat\s+kac(?:\b|tir|dir|oldu)"
    r"|\b(?:güncel|guncel|aktif|canlı|canli)\s+saat(?:i|imiz)?\b"
    r"|\bsaati\s+(?:söyler|soyler|yaz|söyle|soyle|kaç|kac)"
    r"|\b(?:türkiye|turkiye|istanbul|ankara|izmir|londra|berlin|paris|tokyo|new\s*york|dubai|bakü|baku|moskova|seul|sidney|roma|madrid|amsterdam|kahire|pekin|viyana|atina|toronto|los\s*angeles|chicago|utc|gmt)(?:'?[dt][ae]n?)?\s+(?:şu\s*an\s+|su\s*an\s+|şuan\s+|suan\s+|güncel\s+|aktif\s+)?saat\s*(?:kaç|kac|nedir|ne)\b"
    r"|\b(?:what\s+time\s+is\s+it|what(?:'s|\s+is)\s+the\s+(?:current\s+)?time|current\s+time|time\s+(?:now|in\s+[a-z\s]{2,24})|[a-z]{3,18}\s+time\s*\??$)\b"
    r")",
    re.IGNORECASE,
)

_DATE_QUERY_RE = re.compile(
    r"(?:"
    r"\bbugün\s+(?:ayın\s+kaçı|ayin\s+kaci|tarih\s+ne\w*|günlerden\s+ne\w*|hangi\s+gün\w*|ne\s+gün\w*)"
    r"|\bbugun\s+(?:ayin\s+kaci|tarih\s+ne\w*|gunlerden\s+ne\w*|hangi\s+gun\w*|ne\s+gun\w*)"
    r"|\b(?:bugünün|bugunun|güncel|guncel|aktif)\s+tarih(?:i|ini)?\b"
    r"|\btarih\s+(?:ve\s+saat\s+)?(?:ne|nedir|kaç|kac)(?:\b|$)"
    r"|\b(?:ayın\s+kaçı|ayin\s+kaci|günlerden\s+ne\w*|gunlerden\s+ne\w*|hangi\s+(?:gündeyiz|gundeyiz|aydayız|aydayiz|yıldayız|yildayiz))\b"
    r"|\b(?:yarın|yarin)\s+(?:hangi\s+gün\w*|hangi\s+gun\w*|günlerden\s+ne\w*|gunlerden\s+ne\w*|ayın\s+kaçı|ayin\s+kaci|tarih\s+ne\w*)"
    r"|\b(?:dün|dun)\s+(?:hangi\s+gün\w*|hangi\s+gun\w*|günlerden\s+ne\w*|gunlerden\s+ne\w*|ayın\s+kaçı|ayin\s+kaci|tarih\s+ne\w*)"
    r"|\b(?:yılbaşına|yilbasina|yeni\s+yıla|yeni\s+yila)\s+kaç\s+gün\s+kaldı\b"
    r"|\b(?:what(?:'s|\s+is)?\s+(?:today'?s\s+date|the\s+date|day\s+is\s+(?:it|today|tomorrow)|day\s+was\s+yesterday)|today'?s\s+date|current\s+date|days\s+until\s+new\s+year)\b"
    r")",
    re.IGNORECASE,
)


def _resolve_tz(iana_name: str, fallback_hours: int):
    if ZoneInfo is not None:
        try:
            return ZoneInfo(iana_name)
        except Exception:
            pass
    return timezone(timedelta(hours=fallback_hours))


def _greeting_prefix(query: str, lang: str) -> str:
    q = (query or "").lower()
    if lang == "en":
        if re.search(r"\b(good\s+morning)\b", q):
            return "Good morning! "
        if re.search(r"\b(good\s+evening)\b", q):
            return "Good evening! "
        if re.search(r"\b(good\s+night)\b", q):
            return "Good night! "
        if re.search(r"\b(hello|hi|hey)\b", q):
            return "Hello! "
        return ""
    if re.search(r"\bhayırlı\s+geceler|hayirli\s+geceler\b", q):
        return "Hayırlı geceler! "
    if re.search(r"\biyi\s+geceler\b", q):
        return "İyi geceler! "
    if re.search(r"\bhayırlı\s+akşamlar|hayirli\s+aksamlar|iyi\s+akşamlar|iyi\s+aksamlar\b", q):
        return "İyi akşamlar! "
    if re.search(r"\bgünaydın|gunaydin|hayırlı\s+sabahlar|hayirli\s+sabahlar\b", q):
        return "Günaydın! "
    if re.search(r"\bselamünaleyküm|selamunaleykum|selamun\s+aleykum\b", q):
        return "Ve aleyküm selam! "
    if re.search(r"\b(merhaba|selam|selamlar|slm)\b", q):
        return "Selam! "
    return ""


def try_datetime_tool(query: str, lang: str = "tr") -> Optional[Dict[str, object]]:
    """Canlı internet saatine senkronize anlık tarih, gün, saat ve dünya saatleri aracı."""
    q = (query or "").strip()
    if not q or len(q) > 160 or _DATETIME_EXCLUDE_RE.search(q):
        return None

    wants_time = bool(_TIME_QUERY_RE.search(q))
    wants_date = bool(_DATE_QUERY_RE.search(q))
    if not wants_time and not wants_date:
        return None

    # Bileşik sorgu koruması: "Bugün tarih nedir ve Ankara'da hava nasıl?" gibi ek soru/canlı araç varsa
    # tarih bilgisini bağlama ekle ama standalone/direct_reply ile diğer aracı (hava/döviz/RAG) kesme!
    has_other_tool = bool(
        WEATHER_TRIGGERS.search(q)
        or CURRENCY_TRIGGERS.search(q)
        or EARTHQUAKE_TRIGGERS.search(q)
        or CRYPTO_GOLD_TRIGGERS.search(q)
        or SPORTS_LINEUP_TRIGGERS.search(q)
        or SPORTS_STANDINGS_TRIGGERS.search(q)
        or SPORTS_SCORES_TRIGGERS.search(q)
        or URL_PATTERN.search(q)
    )
    q_no_dt_pair = re.sub(
        r"\b(?:tarih\s+ve\s+saat|saat\s+ve\s+tarih|gün\s+ve\s+saat|date\s+and\s+time|time\s+and\s+date)\b",
        "",
        q,
        flags=re.I,
    )
    is_compound_query = has_other_tool or bool(
        re.search(r"\b(?:ve|ayrıca|bir\s+de|peki|and|also)\b", q_no_dt_pair, re.I)
        and len(q_no_dt_pair.split()) >= 5
    )

    now_tr = get_live_now(TRT_TZ, sync_if_stale=True)
    greet = _greeting_prefix(q, lang)

    _EN_CITY_LABEL = {
        "Londra": "London", "Roma": "Rome", "Viyana": "Vienna", "Zürih": "Zurich",
        "Atina": "Athens", "Lefkoşa": "Nicosia", "Kahire": "Cairo", "Moskova": "Moscow",
        "Riyad / Mekke": "Riyadh / Mecca", "Bakü": "Baku", "Pekin": "Beijing",
        "Seul": "Seoul", "Sidney": "Sydney", "UTC (Evrensel Saat)": "UTC",
    }
    # 1) Dünya şehri/ülkesi sorulduysa o zaman dilimini hesapla
    for pat, city_name, iana_tz, fallback_off in _WORLD_CLOCK_CITIES:
        if pat.search(q):
            tz_obj = _resolve_tz(iana_tz, fallback_off)
            now_city = now_tr.astimezone(tz_obj)
            diff_h = (now_city.utcoffset() - now_tr.utcoffset()).total_seconds() / 3600.0
            if diff_h == 0:
                diff_tr = "Türkiye ile aynı saatte"
                diff_en = "same time as Turkey"
            else:
                sign = "+" if diff_h > 0 else ""
                dh_str = str(int(diff_h)) if diff_h.is_integer() else f"{diff_h:.1f}"
                diff_tr = f"Türkiye'ye göre {sign}{dh_str} saat"
                diff_en = f"{sign}{dh_str}h vs Turkey"

            if lang == "en":
                en_city = _EN_CITY_LABEL.get(city_name, city_name)
                reply = (
                    f"{greet}Current time in **{en_city}** is **{now_city.strftime('%H:%M')}** "
                    f"({EN_WEEKDAYS[now_city.weekday()]}, {now_city.strftime('%B %d, %Y')}; {diff_en})."
                )
            else:
                reply = (
                    f"{greet}**{city_name}** için güncel saat **{now_city.strftime('%H:%M')}** "
                    f"(**{now_city.day} {TR_MONTHS[now_city.month]} {now_city.year} {TR_WEEKDAYS[now_city.weekday()]}** • {diff_tr})."
                )
            return {
                "tool": "Canlı Tarih & Saat",
                "title": f"{city_name} Canlı Saat",
                "body": reply,
                "url": "",
                "standalone": True,
                "direct_reply": reply,
                "needs_llm_explain": False,
            }

    # 2) Yılbaşı geri sayımı
    if re.search(r"\b(yılbaşına|yilbasina|yeni\s+yıla|yeni\s+yila|new\s+year)\b", q, re.I):
        next_year = now_tr.year + 1
        ny_dt = datetime(next_year, 1, 1, 0, 0, 0, tzinfo=TRT_TZ)
        delta = ny_dt - now_tr
        days_left = delta.days
        hours_left = delta.seconds // 3600
        if lang == "en":
            reply = f"{greet}There are **{days_left} days and {hours_left} hours** left until **{next_year}**."
        else:
            reply = f"{greet}**{next_year}** yılına **{days_left} gün {hours_left} saat** kaldı."
        return {
            "tool": "Canlı Tarih & Saat",
            "title": "Yılbaşı Geri Sayımı",
            "body": reply,
            "url": "",
            "standalone": True,
            "direct_reply": reply,
            "needs_llm_explain": False,
        }

    # 3) Yarın / Dün sorgusu
    if re.search(r"\b(yarın|yarin|tomorrow)\b", q, re.I) and not wants_time:
        tmr = now_tr + timedelta(days=1)
        if lang == "en":
            reply = f"{greet}Tomorrow is **{EN_WEEKDAYS[tmr.weekday()]}, {tmr.strftime('%B %d, %Y')}**."
        else:
            reply = f"{greet}Yarın **{tmr.day} {TR_MONTHS[tmr.month]} {tmr.year} {TR_WEEKDAYS[tmr.weekday()]}**."
        return {
            "tool": "Canlı Tarih & Saat",
            "title": "Canlı Tarih",
            "body": reply,
            "url": "",
            "standalone": True,
            "direct_reply": reply,
            "needs_llm_explain": False,
        }

    if re.search(r"\b(dün|dun|yesterday)\b", q, re.I) and not wants_time:
        yst = now_tr - timedelta(days=1)
        if lang == "en":
            reply = f"{greet}Yesterday was **{EN_WEEKDAYS[yst.weekday()]}, {yst.strftime('%B %d, %Y')}**."
        else:
            reply = f"{greet}Dün **{yst.day} {TR_MONTHS[yst.month]} {yst.year} {TR_WEEKDAYS[yst.weekday()]}** idi."
        return {
            "tool": "Canlı Tarih & Saat",
            "title": "Canlı Tarih",
            "body": reply,
            "url": "",
            "standalone": True,
            "direct_reply": reply,
            "needs_llm_explain": False,
        }

    # 4) Güncel Türkiye Tarih & Saati (TSİ / UTC+3)
    date_tr = f"{now_tr.day} {TR_MONTHS[now_tr.month]} {now_tr.year} {TR_WEEKDAYS[now_tr.weekday()]}"
    time_tr = now_tr.strftime("%H:%M")
    date_en = f"{EN_WEEKDAYS[now_tr.weekday()]}, {now_tr.strftime('%B %d, %Y')}"

    if lang == "en":
        if wants_date and not wants_time:
            reply = f"{greet}Today is **{date_en}** (Current time: **{time_tr} TRT**)."
        else:
            reply = f"{greet}The current time in Turkey (TRT) is **{time_tr}** — **{date_en}**."
    else:
        if wants_date and not wants_time:
            reply = f"{greet}Bugün **{date_tr}** (Saat: **{time_tr} TSİ**)."
        else:
            reply = f"{greet}Şu an Türkiye saati (TSİ) ile **{time_tr}** — **{date_tr}**."

    return {
        "tool": "Canlı Tarih & Saat",
        "title": "Canlı Türkiye Tarih ve Saati",
        "body": reply,
        "url": "",
        "standalone": not is_compound_query,
        "direct_reply": "" if is_compound_query else reply,
        "needs_llm_explain": False,
    }


def get_today_str(lang: str = "tr") -> str:
    """Gün boyu sabit kalan tarih+gün bilgisi döndürür (dakika değişiminde llama.cpp KV-cache'i bozmaz!)."""
    now = get_live_now(TRT_TZ, sync_if_stale=True)
    if lang == "tr":
        return f"{now.day} {TR_MONTHS[now.month]} {now.year} {TR_WEEKDAYS[now.weekday()]}"
    return f"{EN_WEEKDAYS[now.weekday()]}, {now.strftime('%B %d, %Y')}"


def detect_language(text: str) -> str:
    """Cümlenin tamamını tarar: araya karışan tek tük İngilizce kelimelerle Türkçeyi bozmaz; İngilizce soruları da (Türkçe özel ad içerse bile) net yakalar."""
    cleaned = URL_PATTERN.sub(" ", text or "")
    stripped = re.sub(
        r"\b(türkiye|i̇stanbul|istanbul|i̇zmir|izmir|ataturk|atatürk|erdoğan|erdogan)\b",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    words = re.findall(r"[a-zA-ZçğıöşüÇĞİÖŞÜ']+", stripped)
    total_words = len(words)
    if total_words == 0:
        return "tr"

    en_score = len(ENGLISH_WORDS.findall(stripped))
    en_hint = len(ENGLISH_PATTERN_HINT.findall(stripped))
    tr_word_score = len(TURKISH_WORDS.findall(stripped))
    tr_suffix_score = len(TURKISH_SUFFIXES.findall(stripped))
    tr_char_score = len(TURKISH_CHARS.findall(stripped))

    # Açık İngilizce soru/komut kalıbıyla başlayıp Türkçe gramer kelimesi içermeyen cümleler ("Where is Müsellim Geçidi?", "Hello YEK AI", "Explain Docker")
    if _EN_SENTENCE_LEAD_RE.search(cleaned) and not _TR_CORE_GRAMMAR_RE.search(cleaned) and tr_suffix_score == 0:
        return "en"

    tr_total = tr_char_score * 2 + tr_word_score * 2 + tr_suffix_score * 2
    en_total = en_score * 2 + en_hint

    # Cümlede belirgin Türkçe karakter/kelime/ek ağırlığı varsa (araya İngilizce terim karışsa bile) Türkçe kal
    if tr_total >= en_total and tr_total > 0:
        return "tr"

    # Cümlede hiç Türkçe işaret yoksa ve en az 1 gerçek İngilizce kelime varsa (ör. "Ankara weather", "Bitcoin price", "Hi YEK AI") İngilizceye geç
    if tr_char_score == 0:
        if tr_total == 0 and en_score >= 1:
            return "en"
        if en_score >= 2 and en_total > tr_total:
            return "en"
        if tr_total == 0 and en_hint >= 2:
            return "en"
    else:
        # İçinde Türkçe özel isim geçen İngilizce cümleler
        if en_score >= 3 and tr_suffix_score == 0 and not _TR_CORE_GRAMMAR_RE.search(cleaned):
            return "en"
        if en_score >= 4 and en_total >= tr_total * 2:
            return "en"

    return "tr"


_CASUAL_QUESTION_RE = re.compile(
    r"\b(seni|beni|bana|sana|kendin\w*|canın\w*|moralin\w*|uyuyor\s+musun|kızdın\s+mı|kizdin\s+mi|"
    r"özledin\s+mi|ozledin\s+mi|şaka\s+mı|saka\s+mi|ciddi\s+misin|napıyon|napiyon|nasıl\s+gidiyor|"
    r"nasil\s+gidiyor|tavsiye|öneri\s+ver|oneri\s+ver|yardım\s+eder\s+misin|yardim\s+eder\s+misin|"
    r"are\s+you|do\s+you\s+feel|can\s+you\s+help\s+me|give\s+me\s+advice)\b",
    re.IGNORECASE,
)


_REACTION_CORRECTION_META_RE = re.compile(
    r"(?:\b(?:hayır|hayir|yanlış|yanlis|hatalı|hatali|sağlamaz|saglamaz|sağlamıyor|saglamıyor|"
    r"uydur\w*|karıştır\w*|karistir\w*|salladın|salladin|yanılıyorsun|yaniliyorsun|"
    r"eyvallah|eyw|sağ\s*ol\w*|sagol\w*|teşekkür\w*|tesekkur\w*|helal|aferin|eline\s+sağlık|"
    r"nasılsın|nasilsin|naber|ne\s+haber|wrong|incorrect)\b|"
    r"(?:öyle\s+değil|oyle\s+degil|orası\s+değil|orasi\s+degil|değil\s+ki|degil\s+ki|"
    r"doğru\s+değil|dogru\s+degil|alakası\s+yok|demen\s+dışı|demen\s+disi|dışı\s+doğru|disi\s+dogru|"
    r"kaç\s+kaynak\w*|kac\s+kaynak\w*|hangi\s+site\w*|nereden\s+çek\w*|nerden\s+cek\w*|"
    r"nasıl\s+arıyor\w*|neden\s+yavaş|kaç\s+saniye|hangi\s+model|how\s+many\s+sources|"
    r"that'?s\s+not\s+right|not\s+true|you\s+made\s+a\s+mistake))",
    re.IGNORECASE,
)

_EXPLICIT_NEW_FACT_ASK_RE = re.compile(
    r"(?:\b(?:nerededir|nerede|nerde|nerdedir|hangi\s+ilde|hangi\s+ülkede|hangi\s+ilçede|"
    r"kimdir|kim\s+kurdu|kim\s+yaptı|kim\s+kazandı|kaçtır|kactir|kaç\s+metre|kac\s+metre|"
    r"kaç\s+km|kaç\s+yılında|kaç\s+kişi|kaç\s+tl|kaç\s+dolar|kaç\s+euro|"
    r"yüksekliği|yuksekligi|rakımı|rakimi|nüfusu|nufusu|başkenti|baskenti|"
    r"nedir|ne\s+zaman|ne\s+kadar|güncel|guncel|son\s+dakika|haber\w*|fiyat\w*|"
    r"hava\s+durumu|dolar|euro|altın|kripto|bitcoin|deprem|puan\s+durumu|ilk\s*11|kadro\w*|"
    r"where\s+is|who\s+is|who\s+won|who\s+founded|what\s+is|what\s+are|how\s+tall|how\s+high|"
    r"how\s+many|how\s+much|when\s+did|when\s+was|capital\s+of|population\s+of|height\s+of|"
    r"latest|current|weather|price\s+of)\b|https?://)",
    re.IGNORECASE,
)


GREETING_FAST_RE = re.compile(
    r"^\s*(?:"
    r"(?:es)?selam(?:[üu]n|[üu])?\s*aleyk[üu]m(?:\s+ve\s+rahmetullah[iı]?(?:\s+ve\s+berekatuh[uü]?)?|\s+ve\s+berekatuh[uü]?)?|"
    r"aleyk[üu]m\s*selam(?:\s+ve\s+rahmetullah[iı]?(?:\s+ve\s+berekatuh[uü]?)?|\s+ve\s+berekatuh[uü]?)?|"
    r"selam(?:lar|un|ün)?|slm|merhaba(?:lar)?|mrb|g[üu]nayd[ıi]n|t[üu]nayd[ıi]n|"
    r"iyi\s+(?:g[üu]nler|ak[şs]amlar|geceler|sabahlar|[çc]al[ıi][şs]malar)|"
    r"hay[ıi]rl[ıi]\s+(?:sabahlar|g[üu]nler|ak[şs]amlar|geceler|cumalar|i[şs]ler)|"
    r"ho[şs]\s*geldin(?:iz)?|ho[şs]\s*bulduk|"
    r"nas[ıi]ls[ıi]n(?:[ıi]z)?|naber|ne\s+haber|napiyon|nap[ıi]yon|ne\s+yap[ıi]yorsun(?:uz)?|"
    r"keyfin\s+nas[ıi]l|keyifler\s+nas[ıi]l|iyiyim|"
    r"(?:[çc]ok\s+)?te[şs]ekk[üu]r(?:ler|\s+ederim|\s+ediyorum)?|(?:[çc]ok\s+)?sa[ğg]\s*ol(?:un|as[ıi]n)?|eyvallah|eyw|rica\s+ederim|"
    r"g[öo]r[üu][şs][üu]r[üu]z|ho[şs][çc]a\s*kal|kendine\s+iyi\s+bak|kolay\s+gelsin|"
    r"hello|hi|hey|good\s+(?:morning|afternoon|evening|night)|how\s+are\s+you|what'?s\s+up|thanks|thank\s+you|bye|goodbye"
    r")"
    r"(?:[\s,!?.]+(?:"
    r"yek\s*a[ıi]|asistan|kanka|dostum|hocam|hoca|abi|abla|karde[şs]im|arkada[şs][ıi]m|can[ıi]m|my\s+friend|bro|buddy|"
    r"nas[ıi]ls[ıi]n(?:[ıi]z)?|naber|ne\s+haber|iyi\s+misin|sen\s+nas[ıi]ls[ıi]n|siz\s+nas[ıi]ls[ıi]n[ıi]z|how\s+are\s+you|"
    r"(?:[çc]ok\s+)?te[şs]ekk[üu]r(?:ler|\s+ederim)?|(?:[çc]ok\s+)?sa[ğg]\s*ol(?:un|as[ıi]n)?|eyvallah|eyw|"
    r"yok|hay[ıi]r|evet|tamam|iyiyim|sa[ğg]olas[ıi]n"
    r"))*[\s,!?.]*$",
    re.IGNORECASE,
)


def is_fast_greeting(query: str) -> bool:
    """Selamlaşma ve kısa günlük ifadeleri tespit ederek RAG/web aramasını 0ms'de atlar."""
    q = (query or "").strip()
    if not q or len(q) > 90 or len(q.split()) > 9:
        return False
    if _EXPLICIT_NEW_FACT_ASK_RE.search(q):
        return False
    return bool(GREETING_FAST_RE.match(q))


def _is_reaction_or_correction(query: str) -> bool:
    """Tepki, itiraz, düzeltme veya AI hakkında meta sorularda (yeni açık bilgi sorusu yoksa) RAG'ı kesinlikle engeller."""
    q = (query or "").strip()
    if not q:
        return True
    if is_fast_greeting(q):
        return True
    if _CASUAL_SHORT_RE.match(q) or SELF_OR_META_CHAT_RE.search(q):
        return True
    if _REACTION_CORRECTION_META_RE.search(q):
        # Kullanıcı aynı cümlede açıkça yeni bir konum/kişi/ölçü/kur sorusu sormuyorsa -> doğrudan doğal sohbet!
        if not re.search(
            r"\b(?:nerededir|nerede|kimdir|kaç\s+metre|kaç\s+tl|kaç\s+dolar|kaç\s+euro|hava\s+durumu|son\s+dakika|"
            r"where\s+is|who\s+is|how\s+tall)\b|https?://",
            q,
            re.IGNORECASE,
        ):
            return True
    return False


def should_use_rag(query: str) -> bool:
    q = (query or "").strip()
    if len(q) < 4:
        return False
    if _is_reaction_or_correction(q):
        return False
    if CODE_OR_CREATIVE_PATTERNS.search(q):
        return False
    if re.search(r"%\s*\d+|\d+\s*[\+\-\*\/]\s*\d+", q) and not FRESHNESS_HINTS.search(q):
        return False
    if CHAT_ONLY_PATTERNS.search(q) and not _EXPLICIT_NEW_FACT_ASK_RE.search(q):
        return False
    if _CASUAL_QUESTION_RE.search(q) and not _EXPLICIT_NEW_FACT_ASK_RE.search(q):
        return False
    if _EXPLICIT_NEW_FACT_ASK_RE.search(q) or FACTUAL_TRIGGERS.search(q):
        return True
    words = q.split()
    # Küçük harfle ve '?' olmadan sorulan açık kavram/kişi soruları ('elon musk kim', 'docker ne', 'rag ne')
    if 2 <= len(words) <= 5 and re.search(r"\b(kim|ne)\s*[?]?$", q, re.IGNORECASE):
        if not re.search(r"\b(bende|ben|sen|sana|bana|oldu|diye|yok|hayır|evet|bu|şu|o)\s+(?:kim|ne)\s*[?]?$", q, re.IGNORECASE):
            return True
    # Soru işareti olmayan kısa cümleler ve normal tepkiler kesinlikle RAG tetiklemez!
    return False


def clean_search_query(user_text: str, lang: str = "tr") -> str:
    """Sıfır gecikmeli (saf Python/regex) sorgu temizleyici: sohbet girişleri, hitaplar ve dolgu kalıplarını aramadan ayıklar."""
    orig = re.sub(r"\s+", " ", (user_text or "")).strip()
    if not orig:
        return ""
    q = orig
    # 1) Çok kelimeli sohbet girişlerini, rica/dolgu kalıplarını ve hitapları temizle
    q = _TR_SEARCH_CHAT_OPENERS_RE.sub(" ", q)
    q = _EN_SEARCH_CHAT_FILLERS_RE.sub(" ", q)
    q = _TR_SEARCH_CHAT_WORDS_RE.sub(" ", q)
    q = re.sub(r"[?!.,;:\"'()\[\]]+", " ", q)
    q = re.sub(r"\s+", " ", q).strip()
    # 2) Cümle sonundaki tekil rica/emir dolgularını ('söyle', 'anlat', 'baksana') temizle
    q = _TR_TRAILING_POLITE_RE.sub("", q).strip()
    # 3) Türkçe klavyedeki noktasız kısaltmaları ('aı' -> 'AI yapay zeka', 'llm' -> 'LLM büyük dil modeli') arama dostu yap
    if lang == "tr":
        q = re.sub(r"\ba[ıi]\b", "AI yapay zeka", q, flags=re.IGNORECASE)
        q = re.sub(r"\bllm\b", "LLM büyük dil modeli", q, flags=re.IGNORECASE)
        q = re.sub(r"\brag\b", "RAG yapay zeka", q, flags=re.IGNORECASE)
    q = re.sub(r"\s+", " ", q).strip()
    # 4) Güvenli geri dönüş (Fallback): boş veya 3 karakterden kısa kalırsa orijinal mesajı koru
    return q if len(q) >= 3 else orig


def clean_wikipedia_query(user_text: str, lang: str = "tr") -> str:
    """Wikipedia API için ekstra başlık sadeleştirme: soru kelimelerini kırparak doğrudan asıl varlık/kavram adını çıkarır."""
    web_clean = clean_search_query(user_text, lang=lang)
    if not web_clean:
        return ""
    q = _WIKI_QUESTION_WORDS_RE.sub(" ", web_clean)
    q = re.sub(r"\s+\b(?:kim|ne|kaç|kac)\b\s*$", "", q, flags=re.IGNORECASE)
    q = re.sub(r"\s+", " ", q).strip()
    return q if len(q) >= 3 else web_clean


def _clean_query(query: str, lang: str) -> str:
    return clean_wikipedia_query(query, lang=lang)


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
    if any(d in u for d in LOW_QUALITY_MAP_DIR_DOMAINS):
        return 0.42
    if any(d in u for d in LOW_AUTHORITY_DOMAINS):
        return 0.40
    if "wikipedia.org" in u or ".gov.tr" in u or ".edu.tr" in u or ".bel.tr" in u:
        return 1.75
    if any(d in u for d in TIER1_AUTHORITY_DOMAINS):
        return 1.55
    if any(d in u for d in TIER2_TRUSTED_DOMAINS):
        return 1.22
    return 1.0


def _is_low_quality_domain(url: str) -> bool:
    u = (url or "").lower()
    return any(d in u for d in LOW_QUALITY_MAP_DIR_DOMAINS) or any(d in u for d in LOW_AUTHORITY_DOMAINS)


def _clean_rag_text(text: str) -> str:
    """HTML artıkları, tekrarlayan boşluklar, çerez/menü gürültüsü ve yinelenen cümleleri temizler."""
    if not text:
        return ""
    t = html.unescape(str(text))
    t = re.sub(r"<[^>]{1,120}>", " ", t)
    t = re.sub(r"\[\s*\d{1,3}\s*\]", "", t)
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    if not t:
        return ""
    sents = re.split(r"(?<=[.!?])\s+", t)
    kept: List[str] = []
    seen_s = set()
    for s in sents:
        sc = s.strip()
        if len(sc) < 12 or _BOILERPLATE_LINE_RE.search(sc):
            continue
        k = re.sub(r"\W+", "", sc.lower())[:55]
        if k and k in seen_s:
            continue
        if k:
            seen_s.add(k)
        kept.append(sc)
    return " ".join(kept) if kept else t


def _stem_variants(tok_norm: str) -> Tuple[str, ...]:
    """Türkçe ünsüz yumuşaması (geçit/geçidi, kitap/kitabı) uyumlu güvenli 5-karakter kök üretir ('geçidi'->'geçim' çakışmasını engeller)."""
    if len(tok_norm) < 5:
        return (tok_norm,)
    s = tok_norm[:5]
    soft_map = {"d": "t", "t": "d", "b": "p", "p": "b", "g": "k", "k": "g"}
    alt = (s[:-1] + soft_map[s[-1]]) if s[-1] in soft_map else ""
    return (s, alt) if alt else (s,)


def _word_matches_stems(word_norm: str, stems: Tuple[str, ...]) -> bool:
    return any(word_norm.startswith(st) for st in stems)


def _has_adjacent_stem_pair(text_norm: str, st0: Tuple[str, ...], st1: Tuple[str, ...]) -> bool:
    p0 = "|".join(re.escape(v) for v in st0)
    p1 = "|".join(re.escape(v) for v in st1)
    return bool(re.search(rf"\b(?:{p0})\w*[\s'’\-]+(?:{p1})\w*", text_norm))


def _score_passage(
    text: str,
    title: str,
    query_tokens: List[str],
    url: str = "",
    needs_fresh: bool = False,
    query_raw: str = "",
) -> float:
    if not query_tokens or len(text) < 35:
        return 0.0
    combined_low = _norm_ascii(title + " " + text)
    p_words = [_norm_ascii(w) for w in _tokenize_for_score(text)]
    t_words = [_norm_ascii(w) for w in _tokenize_for_score(title)]
    q_norm_tokens = [_norm_ascii(qt) for qt in query_tokens]
    if not p_words:
        return 0.0

    score = 0.0
    matched_unique = 0
    matched_in_title = 0
    q_stems = [_stem_variants(qt) for qt in q_norm_tokens]
    for qt, stems in zip(q_norm_tokens, q_stems):
        exact_cnt = p_words.count(qt)
        stem_cnt = sum(1 for w in p_words if _word_matches_stems(w, stems))
        title_hit = any(_word_matches_stems(w, stems) for w in t_words)

        if exact_cnt > 0:
            score += 2.6 * (1.0 + math.log1p(exact_cnt))
            matched_unique += 1
        elif stem_cnt > 0:
            score += 1.7 * (1.0 + math.log1p(stem_cnt))
            matched_unique += 1
        if title_hit:
            score += 1.4
            matched_in_title += 1

    if matched_in_title >= len(q_norm_tokens) and len(q_norm_tokens) >= 2:
        matched_unique = max(matched_unique, len(q_norm_tokens))

    if matched_unique == 0:
        return 0.0

    coverage = matched_unique / max(1, len(set(q_norm_tokens)))
    score *= (0.4 + 1.1 * coverage)

    bigrams = _extract_bigrams(q_norm_tokens)
    full_phrase = " ".join(q_norm_tokens)
    if bigrams:
        bigram_hits = sum(1 for bg in bigrams if bg in combined_low)
        adj_pair_hit = len(q_stems) == 2 and _has_adjacent_stem_pair(combined_low, q_stems[0], q_stems[1])
        full_phrase_hit = len(q_norm_tokens) >= 2 and full_phrase in combined_low
        if full_phrase_hit:
            score += 14.0
        if bigram_hits > 0:
            score += 9.5 * bigram_hits
        elif adj_pair_hit:
            score += 8.5
        elif len(q_norm_tokens) == 2:
            # 2 kelimelik özel isimde (örn. "Müsellim Geçidi") 2 kelime yan yana geçmiyorsa adaş köy/mahalle sayfalarını tamamen ele!
            if matched_unique < 2:
                return 0.0
            if "," in (title or "") and matched_in_title < 2:
                return 0.0
            if _is_pure_entity_phrase(" ".join(query_tokens)):
                score *= 0.20
        elif len(q_norm_tokens) >= 3:
            # 3+ kelimelik özel isimlerde (örn. "Hunat Hatun Türbesi") yalnızca tek kelime geçen alakasız kişileri/yerleri ele!
            if matched_unique <= 1:
                return 0.0
            if matched_unique == 2 and bigram_hits == 0:
                score *= 0.45

    is_def_geo = bool(_DEFINITIONAL_GEO_RE.search(combined_low))
    # Kalıcı ansiklopedik/coğrafi sorularda saf asayiş/yakalama haberlerini geri plana it (gerçek coğrafi tanımları koru!)
    if not needs_fresh and not is_def_geo and not _INCIDENT_NEWS_NOISE_RE.search(query_raw or ""):
        if _INCIDENT_NEWS_NOISE_RE.search(combined_low):
            score *= 0.28

    # Yer/konum sorularında açıklayıcı coğrafi tanımları çıplak koordinat veya ilgisiz haberden öne çıkar
    if query_raw and re.search(r"\b(nerede|nerededir|nerde|nerdedir|hangi\s+ilde|where\s+is)\b", query_raw, re.I):
        if is_def_geo:
            score += 5.0
        geo_hits = len(_GEO_DESC_HINTS_RE.findall(combined_low))
        if geo_hits >= 2:
            score += 3.8
        elif geo_hits == 1:
            score += 1.6

    # Ölçü / sayı sorularında ("kaç metre", "yüksekliği", "nüfusu", "how tall", "height") gerçek sayısal birim içeren pasajları öne çıkar
    if query_raw and re.search(r"\b(kaç\s+metre|kac\s+metre|yüksekliğ\w*|yukseklig\w*|rakım\w*|rakim\w*|nüfus\w*|nufus\w*|how\s+tall|height|elevation|population)\b", query_raw, re.I):
        if re.search(r"\b\d[\d.,]*\s*(?:metre|metrelik|m\b|km\b|feet|ft\b|kişi|kisi|milyon|million|bin|thousand)\b", combined_low):
            score += 6.5

    # Ana ansiklopedi maddesi önceliği: makale başlığı sorgunun tam konusuysa (örn. "Mount Everest", "Erciyes Dağı", "Ağrı Dağı", "Docker (software)")
    clean_t_base = re.sub(r"^(?:wikipedia|wikidata|openstreetmap)\s*:\s*", "", title or "", flags=re.I)
    if re.search(r"\((?:surname|soyadı|disambiguation|anlam\s+ayrımı|film|album|song|band)\)", clean_t_base, re.I):
        if not re.search(r"\b(soyad|surname|film|movie|albüm|album|şarkı|song|grup|band)\b", query_raw or "", re.I):
            score *= 0.20
    clean_t_noparen = re.sub(r"\s*\([^)]*\)\s*", " ", clean_t_base).strip()
    t_base_words = [_norm_ascii(w) for w in _tokenize_for_score(clean_t_noparen)]
    if t_base_words and len(t_base_words) <= len(q_norm_tokens):
        q_set_stems = [_stem_variants(qt) for qt in q_norm_tokens]
        all_t_in_q = all(any(_word_matches_stems(tw, sts) for sts in q_set_stems) for tw in t_base_words)
        if all_t_in_q and ("wikipedia.org" in (url or "").lower() or (title or "").lower().startswith("wikipedia:")):
            if text.startswith(("[Giriş]", "[Lead]")):
                score += 19.0
            elif text.startswith(("[Özet]", "[Summary]")):
                score += 12.0
            else:
                score += 4.5
    # Kullanıcı liste istemediyse "List of ..." / "... listesi" yan maddelerini ana maddenin altına it
    if re.search(r"(?:^list\s+of\b|\blistesi\b)", clean_t_base, re.I):
        if not re.search(r"\b(liste\w*|list\b|kimler|nelerdir|hangileri|partiler|anayasalar)\b", query_raw or "", re.I):
            score *= 0.30

    now = datetime.now()
    cur_yr = str(now.year)
    prev_yr = str(now.year - 1)
    q_years = set(re.findall(r"\b(18\d{2}|19\d{2}|20[0-2]\d)\b", " ".join(query_tokens)))
    p_years = set(re.findall(r"\b(18\d{2}|19\d{2}|20[0-2]\d)\b", combined_low + " " + (url or "").lower()))

    if q_years:
        if q_years & p_years:
            score += 5.5
        elif p_years:
            score *= 0.3
    elif needs_fresh:
        # Güncel sorularda 2026 ve güncel ayı çok güçlü öne çıkar; 2018-2024 eski sayfaları sert biçimde ele!
        if cur_yr in p_years:
            score += 6.5
            cur_month_tr = _norm_ascii(TR_MONTHS[now.month])
            cur_month_en = now.strftime("%B").lower()
            if cur_month_tr in combined_low or cur_month_en in combined_low or f"{cur_yr}-{now.month:02d}" in (combined_low + " " + (url or "")):
                score += 4.5
        elif prev_yr in p_years:
            score += 1.0
        elif any(int(y) <= now.year - 2 for y in p_years):
            score *= 0.18
    elif re.search(r"\b(tarih\w*|yıl\w*|savaş\w*|ne\s+zaman|kurul\w*|history|when|timeline|war)\b", query_raw or "", re.I):
        if len(p_years) >= 3:
            score += 3.5
        elif len(p_years) >= 1:
            score += 1.0

    if _THIN_MAP_SEO_RE.search(combined_low):
        score *= 0.35
    # Yalnızca kullanıcının sorusunu tekrarlayan tık tuzağı SEO özetlerini ("... nerede? ... kaç metre?") geri plana it
    if text.count("?") >= 2 and len(text) < 240 and not re.search(r"\b\d{3,5}\s*(?:m\b|metre|km|ft|kişi|yıl)", text, re.I):
        score *= 0.35

    score *= _authority_boost(url)
    length_norm = 1.0 + 0.0004 * max(0, len(text) - 500)
    return score / length_norm


def expand_followup_query(query: str, history: Optional[List[Dict[str, str]]], lang: str) -> str:
    if not history or not FOLLOWUP_HINTS.match(query):
        return query
    # "o zaman ..." zamir değil sohbet girişidir -> önceki konuyu yeni soruya yapıştırma!
    if re.match(r"^\s*o\s+zaman\b", query, re.IGNORECASE):
        return query
    prev_users = [m["content"] for m in history if m.get("role") == "user"]
    if not prev_users:
        return query
    last_user = prev_users[-1]
    if not should_use_rag(last_user):
        return query

    prev_topic = _clean_query(last_user, lang)
    cur_web = clean_search_query(query, lang)
    cur_entity_only = re.sub(r"\s+", " ", _WIKI_QUESTION_WORDS_RE.sub(" ", cur_web)).strip()
    # Kullanıcı yeni, kendi başına tam bir varlık/kavram sorduysa (örn. "peki hunat hatun türbesi nerededir") eski konuyu birleştirme!
    has_backref = bool(re.match(r"^\s*(?:onun|bunun|orası|orada|oranın|peki\s+(?:o|bu|orası|onun)\b)", query, re.IGNORECASE))
    if not has_backref and len(_tokenize_for_score(cur_entity_only)) >= 2 and not _ENTITY_ATTR_WORDS_RE.search(cur_entity_only):
        return query
    cur_clean = cur_web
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
        req = urllib.request.Request(url, headers={"User-Agent": WIKI_USER_AGENT})
        with urllib.request.urlopen(req, timeout=4.5) as resp:
            pages = json.loads(resp.read().decode("utf-8")).get("query", {}).get("pages", {})

        full_text = ""
        for p in pages.values():
            full_text = (p.get("extract") or "").strip()
            if full_text:
                break
        if not full_text:
            return passages

        current_heading = "Özet" if lang == "tr" else "Summary"
        lead_marked = False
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
                if not lead_marked and current_heading in ("Özet", "Summary"):
                    passages.append(("Giriş" if lang == "tr" else "Lead", s))
                    lead_marked = True
                else:
                    passages.append((current_heading, s))

        if headings_list:
            toc_text = f"{title} ana başlıkları: " + ", ".join(headings_list[:20])
            passages.insert(0, ("İçindekiler", toc_text))

        is_list_page = bool(re.search(r"(listesi|list of|partiler|anayasalar|cumhurbaşkan|başbakan|illeri|nüfus|puan)", title, re.I))
        if is_list_page or len(passages) < 5:
            parse_url = f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
                {"action": "parse", "page": title, "prop": "text", "redirects": 1, "format": "json"}
            )
            req_p = urllib.request.Request(parse_url, headers={"User-Agent": WIKI_USER_AGENT})
            with urllib.request.urlopen(req_p, timeout=3.2) as resp_p:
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
                    if lang == "en":
                        summary = f"{title} (each line is a separate record):\n" + "\n".join(f"- {e}" for e in clean_entries[:15])
                        passages.insert(0, ("Main Table", summary[:1300]))
                    else:
                        summary = f"{title} (her satır ayrı bir kayıttır, komşu satırları karıştırma):\n" + "\n".join(
                            f"- {e}" for e in clean_entries[:15]
                        )
                        passages.insert(0, ("Ana Tablo", summary[:1300]))
    except Exception:
        pass
    return passages


def _fetch_web_page_passages(url: str, timeout: float = 3.0, max_lead_chars: int = 750) -> List[str]:
    """Güvenilir bir sayfadan 3 sn kesin timeout ile yalnızca ilk 600–800 karakterlik temiz ana metni çeker."""
    if not url or not url.startswith(("http://", "https://")):
        return []
    if url.lower().endswith((".pdf", ".doc", ".docx", ".jpg", ".png", ".zip", ".mp4", ".webp")):
        return []
    if _is_low_quality_domain(url):
        return []
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) >= 400:
                return []
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" not in ctype:
                return []
            raw_bytes = resp.read(140_000)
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
        lead_parts: List[str] = []
        acc_len = 0
        for p in parser.get_paragraphs()[:14]:
            cp = _clean_rag_text(p)
            if len(cp) < 45 or _THIN_MAP_SEO_RE.search(cp):
                continue
            lead_parts.append(cp)
            acc_len += len(cp)
            if acc_len >= max_lead_chars:
                break
        if not lead_parts:
            return []
        joined = " ".join(lead_parts)
        if len(joined) > max_lead_chars:
            cut = joined[:max_lead_chars]
            dot = cut.rfind(". ")
            joined = cut[: dot + 1] if dot > 320 else cut.rsplit(" ", 1)[0].rstrip() + "…"
        return [joined]
    except Exception as exc:
        _rag_log.debug("Hızlı sayfa okuma atlandı (%s): %s", _get_domain(url), str(exc)[:90])
        return []


def _query_single_engine(engine: str, query: str, region: str, max_results: int, timelimit: Optional[str] = None) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    try:
        from ddgs import DDGS

        kwargs = {"region": region, "backend": engine, "max_results": max_results}
        if timelimit:
            kwargs["timelimit"] = timelimit
        hits = DDGS(timeout=2.4).text(query, **kwargs)
        for h in hits or []:
            title = (h.get("title") or "").strip()
            body = re.sub(r"\s+", " ", (h.get("body") or "")).strip()
            url = (h.get("href") or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            if body or title:
                out.append({"title": title or _get_domain(url), "snippet": body[:500], "url": url, "source_type": engine})
    except Exception as exc:
        _rag_log.debug("Arama motoru boş/hata (%s): %s", engine, str(exc)[:100])
    return out


def _query_google_news_rss(
    query: str,
    lang: str = "tr",
    window: Optional[str] = "7d",
    top_stories: bool = False,
    limit: int = 8,
) -> List[Dict[str, object]]:
    """Google News Canlı RSS akışından saniyeler/dakikalar önce düşen son dakika haberlerini kesin yayın saatiyle çeker."""
    out: List[Dict[str, object]] = []
    hl, gl, ceid = ("tr", "TR", "TR:tr") if lang == "tr" else ("en-US", "US", "US:en")

    def _fetch_xml(url: str) -> List[Dict[str, object]]:
        req = urllib.request.Request(url, headers={"User-Agent": HEADERS["User-Agent"]})
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            xml_bytes = resp.read()
        root = ET.fromstring(xml_bytes)
        now_utc = datetime.now(timezone.utc)
        rows = []
        for item in root.findall("./channel/item")[: limit * 2]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            pub_raw = (item.findtext("pubDate") or "").strip()
            desc_raw = (item.findtext("description") or "").strip()
            src_el = item.find("source")
            src_name = (src_el.text or "").strip() if src_el is not None else ""
            if not title:
                continue
            pub_ts = 0.0
            age_hours = 9999.0
            time_badge = ""
            if pub_raw:
                try:
                    dt_pub = parsedate_to_datetime(pub_raw)
                    if dt_pub.tzinfo is None:
                        dt_pub = dt_pub.replace(tzinfo=timezone.utc)
                    pub_ts = dt_pub.timestamp()
                    age_hours = max(0.0, (now_utc - dt_pub.astimezone(timezone.utc)).total_seconds() / 3600.0)
                    time_badge = _format_trt_age(dt_pub, lang)
                except Exception:
                    pass
            desc_clean = re.sub(r"<[^>]+>", " ", html.unescape(desc_raw))
            desc_clean = re.sub(r"\s+", " ", desc_clean).strip()
            # Açıklama başlığın birebir tekrarı değilse özet olarak ekle
            extra_desc = ""
            if desc_clean and title[:32].lower() not in desc_clean.lower() and len(desc_clean) >= 25:
                extra_desc = f" — {desc_clean[:220]}"
            src_tag = f" ({src_name})" if src_name and src_name.lower() not in title.lower() else ""
            snippet = f"[{time_badge}] {title}{src_tag}{extra_desc}" if time_badge else f"{title}{src_tag}{extra_desc}"
            rows.append(
                {
                    "title": f"{'Son Dakika' if lang == 'tr' else 'Breaking'} ({src_name or 'Haber'}): {title[:90]}",
                    "headline": title,
                    "source_name": src_name,
                    "time_badge": time_badge,
                    "snippet": snippet,
                    "url": link,
                    "source_type": "gnews_rss",
                    "pub_ts": pub_ts,
                    "age_hours": age_hours,
                }
            )
        rows.sort(key=lambda r: float(r.get("pub_ts") or 0.0), reverse=True)
        return rows[:limit]

    try:
        if top_stories:
            url = f"https://news.google.com/rss?hl={hl}&gl={gl}&ceid={ceid}"
            return _fetch_xml(url)

        q_clean = re.sub(r"\s+", " ", (query or "").strip())
        windows_to_try = [window, None] if window else [None]
        seen_w = set()
        for w in windows_to_try:
            if w in seen_w:
                continue
            seen_w.add(w)
            q_expr = f"{q_clean} when:{w}" if w else q_clean
            url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
                {"q": q_expr, "hl": hl, "gl": gl, "ceid": ceid}
            )
            items = _fetch_xml(url)
            if items:
                out = items
                break
    except Exception as exc:
        _rag_log.debug("RAG yardımcı kaynak hatası: %s", str(exc)[:120])
    return out


def try_breaking_headlines_tool(query: str, lang: str = "tr") -> Optional[Dict[str, object]]:
    """'Bugün ne oldu / son dakika haberleri / gündemde ne var' sorularında canlı dakika-dakika gündem özeti verir."""
    if not GENERAL_NEWS_ONLY.search(query.strip()):
        return None
    items = _query_google_news_rss("", lang=lang, top_stories=True, limit=8)
    if not items:
        return None
    now_s = datetime.now(TRT_TZ).strftime("%d.%m.%Y %H:%M TRT" if lang == "en" else "%d.%m.%Y %H:%M TSİ")
    header = f"### 📰 Son Dakika Gündem ({now_s})" if lang == "tr" else f"### 📰 Live Breaking Headlines ({now_s})"
    lines = [header, ""]
    for idx, it in enumerate(items[:8], start=1):
        hl_txt = str(it.get("headline") or it.get("snippet") or "")
        tb = str(it.get("time_badge") or "")
        lines.append(f"{idx}. **{hl_txt}**" + (f" — *{tb}*" if tb else ""))
    direct = "\n".join(lines)
    return {
        "tool": "Canlı Son Dakika Akışı",
        "title": "Anlık Gündem",
        "body": direct,
        "url": "",
        "standalone": True,
        "direct_reply": direct,
        "needs_llm_explain": False,
    }


def _query_news_engine(query: str, region: str, lang: str, max_results: int = 5, timelimit: Optional[str] = "m") -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    try:
        from ddgs import DDGS

        kwargs = {"region": region, "max_results": max_results}
        if timelimit:
            kwargs["timelimit"] = timelimit
        hits = DDGS(timeout=3.5).news(query, **kwargs)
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
    except Exception as exc:
        _rag_log.debug("RAG yardımcı kaynak hatası: %s", str(exc)[:120])
    return out


_ENTITY_ATTR_WORDS_RE = re.compile(
    r"\b(karakter\w*|oyuncu\w*|fiyat\w*|ücret\w*|ucret\w*|kadro\w*|puan\w*|maaş\w*|maas\w*|"
    r"nüfus\w*|nufus\w*|yüksekli\w*|başkent\w*|baskent\w*|rektör\w*|rektor\w*|yemek\w*|haber\w*|"
    r"tarih\w*|savaş\w*|savas\w*|kurucu\w*|başkan\w*|baskan\w*|en\s+\w+|kaç\s+\w+|kac\s+\w+|202\d|"
    r"programming|language|capital|president|ceo|founder|height|population|history|weather|price|news|"
    r"score|winner|author|director|meaning|definition|architecture|tutorial|framework|library)\b",
    re.IGNORECASE,
)


def _is_pure_entity_phrase(cleaned_q: str) -> bool:
    words = cleaned_q.split()
    return 2 <= len(words) <= 3 and not _ENTITY_ATTR_WORDS_RE.search(cleaned_q)


def _query_wikipedia_direct_summary(query: str, lang: str = "tr") -> List[Dict[str, object]]:
    """Tek HTTP isteğinde (action=query&generator=search&prop=extracts&exintro=1) Wikipedia ana özetini 150-350ms'de çeker."""
    out: List[Dict[str, object]] = []
    cleaned = _clean_query(query, lang)
    keywords = _tokenize_for_score(cleaned)
    if not keywords:
        return out
    core_entity = _ENTITY_ATTR_WORDS_RE.sub(" ", cleaned)
    core_entity = re.sub(
        r"\b(metre|km|kadar|nasıl|nasil|how\s+tall\s+is|how\s+high\s+is|how\s+big\s+is|how\s+old\s+is|how\s+far\s+is|tall|high|much|many|is|are|was|the|of)\b",
        " ",
        core_entity,
        flags=re.I,
    )
    core_entity = re.sub(r"\s+", " ", core_entity).strip() or cleaned
    is_ent = _is_pure_entity_phrase(cleaned)
    sr_expr = f'"{core_entity}"' if (is_ent and len(core_entity.split()) >= 2) else core_entity

    def _fetch_intro(expr: str) -> List[Dict[str, object]]:
        api_url = f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
            {
                "action": "query",
                "generator": "search",
                "gsrsearch": expr,
                "gsrlimit": 5,
                "prop": "extracts|info",
                "inprop": "url",
                "exintro": 1,
                "explaintext": 1,
                "exchars": 850,
                "redirects": 1,
                "format": "json",
                "utf8": 1,
            }
        )
        req = urllib.request.Request(api_url, headers={"User-Agent": WIKI_USER_AGENT})
        with urllib.request.urlopen(req, timeout=2.8) as resp:
            pages = (json.loads(resp.read().decode("utf-8")).get("query") or {}).get("pages") or {}
        return sorted(pages.values(), key=lambda p: int(p.get("index") or 99))

    try:
        pages = _fetch_intro(sr_expr)
        if not pages and sr_expr.startswith('"'):
            pages = _fetch_intro(core_entity)
        kw_stems = [_stem_variants(_norm_ascii(kw)) for kw in keywords]
        target_norm = _norm_ascii(core_entity)
        pages.sort(
            key=lambda p: (
                0 if _norm_ascii(re.sub(r"\s*\([^)]*\)\s*", " ", p.get("title") or "").strip()) == target_norm else 1,
                int(p.get("index") or 99),
            )
        )
        for p in pages:
            title = (p.get("title") or "").strip()
            extract = _clean_rag_text((p.get("extract") or "").strip())
            if not title or len(extract) < 45:
                continue
            if re.search(r"\((?:surname|soyadı|disambiguation|anlam\s+ayrımı)\)", title, re.I):
                continue
            if re.search(r"(?:^list\s+of\b|\blistesi\b)", title, re.I) and not re.search(r"\b(liste\w*|list\b|kimler|nelerdir|hangileri)\b", query, re.I):
                continue
            comb_norm = _norm_ascii(title + " " + extract)
            comb_words = [_norm_ascii(w) for w in _tokenize_for_score(title + " " + extract)]
            title_words = [_norm_ascii(w) for w in _tokenize_for_score(title)]
            matched_kw = sum(1 for sts in kw_stems if any(_word_matches_stems(w, sts) for w in comb_words))
            matched_title = sum(1 for sts in kw_stems if any(_word_matches_stems(w, sts) for w in title_words))
            if len(keywords) == 2:
                if matched_kw < 2:
                    continue
                if ("," in title or is_ent) and matched_title < 2 and not _has_adjacent_stem_pair(comb_norm, kw_stems[0], kw_stems[1]):
                    continue
            elif matched_kw == 0:
                continue
            full_url = p.get("fullurl") or f"https://{lang}.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}"
            is_exact = _norm_ascii(re.sub(r"\s*\([^)]*\)\s*", " ", title).strip()) == target_norm
            out.append(
                {
                    "title": f"Wikipedia: {title}",
                    "snippet": extract[:750],
                    "url": full_url,
                    "source_type": "wiki_direct",
                    "wiki_exact": is_exact,
                }
            )
            if len(out) >= 2:
                break
    except Exception as exc:
        _rag_log.debug("Wikipedia doğrudan özet hatası (%s): %s", lang, str(exc)[:100])
    return out


def _query_wikipedia_titles(query: str, lang: str, limit: int = 4) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    cleaned = _clean_query(query, lang)
    keywords = _tokenize_for_score(cleaned)
    if not keywords:
        return out

    def _wiki_search(sr_expr: str) -> List[Dict[str, object]]:
        search_url = f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
            {"action": "query", "list": "search", "srsearch": sr_expr, "srlimit": max(10, limit + 6), "format": "json", "utf8": 1}
        )
        req = urllib.request.Request(search_url, headers={"User-Agent": WIKI_USER_AGENT})
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            return json.loads(resp.read().decode("utf-8")).get("query", {}).get("search", []) or []

    try:
        # 2-3 kelimelik özel yer/kavram adlarında ÖNCE tam ifade ("Müsellim Geçidi") ara -> alakasız adaş köyleri ele!
        is_ent = _is_pure_entity_phrase(cleaned)
        raw_items = _wiki_search(f'"{cleaned}"') if is_ent else []
        if not raw_items:
            raw_items = _wiki_search(cleaned)
        # Nitelik eki içeren sorularda ("ağrı dağı kaç metre", "how tall is mount everest") ana kavramı da ara -> ana Wikipedia maddesini kaçırma!
        core_entity = _ENTITY_ATTR_WORDS_RE.sub(" ", cleaned)
        core_entity = re.sub(
            r"\b(metre|km|kadar|nasıl|nasil|how\s+tall\s+is|how\s+high\s+is|how\s+big\s+is|how\s+old\s+is|how\s+far\s+is|tall|high|much|many|is|are|was|the|of)\b",
            " ",
            core_entity,
            flags=re.I,
        )
        core_entity = re.sub(r"\s+", " ", core_entity).strip()
        if core_entity and core_entity.lower() != cleaned.lower() and len(core_entity) >= 3:
            extra_items = _wiki_search(f'"{core_entity}"') or _wiki_search(core_entity)
            seen_t = {it.get("title") for it in raw_items}
            raw_items = [it for it in extra_items[:4] if it.get("title") not in seen_t] + raw_items
        # Tam başlık araması (intitle): "Erciyes Dağı" gibi ana maddenin yan maddelerin (Develi vb.) altında kalmasını önler!
        target_norm = _norm_ascii(core_entity or cleaned)
        if target_norm and not any(_norm_ascii(it.get("title") or "") == target_norm for it in raw_items):
            t_items = _wiki_search(f'intitle:"{core_entity or cleaned}"')
            seen_t = {it.get("title") for it in raw_items}
            raw_items = [it for it in t_items[:3] if it.get("title") not in seen_t] + raw_items
        def _wiki_title_rank(it: Dict[str, object]) -> int:
            tn = _norm_ascii(it.get("title") or "")
            if tn == target_norm:
                return 3
            if tn.startswith(target_norm + " (") and not re.search(r"\((?:surname|soyad|disambiguation|anlam)", tn):
                return 2
            if target_norm and target_norm in tn:
                return 1
            return 0
        raw_items.sort(key=_wiki_title_rank, reverse=True)

        kw_stems = [_stem_variants(_norm_ascii(kw)) for kw in keywords]
        for item in raw_items:
            title = item.get("title") or ""
            raw_snip = item.get("snippet") or ""
            clean_snip = re.sub(r"<[^>]+>", "", html.unescape(raw_snip))
            clean_snip = re.sub(r"\s+", " ", clean_snip).strip()
            combined_low = _norm_ascii(title + " " + clean_snip)
            title_norm = _norm_ascii(title)
            comb_words = [_norm_ascii(w) for w in _tokenize_for_score(title + " " + clean_snip)]
            title_words = [_norm_ascii(w) for w in _tokenize_for_score(title)]
            matched_kw = sum(1 for sts in kw_stems if any(_word_matches_stems(w, sts) for w in comb_words))
            matched_title = sum(1 for sts in kw_stems if any(_word_matches_stems(w, sts) for w in title_words))
            if len(keywords) == 2:
                if matched_kw < 2:
                    continue
                # Adaş köy/mahalle maddelerini ("Müsellim, Muratlı", "Müsellim, Çamlıdere") tamamen ele!
                if ("," in title or is_ent) and matched_title < 2 and not _has_adjacent_stem_pair(combined_low, kw_stems[0], kw_stems[1]):
                    continue
            if matched_kw == 0:
                continue
            url = f"https://{lang}.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}"
            out.append({"title": f"Wikipedia: {title}", "snippet": clean_snip[:420], "url": url, "source_type": "wikipedia"})
            if len(out) >= limit:
                break
    except Exception as exc:
        _rag_log.debug("RAG yardımcı kaynak hatası: %s", str(exc)[:120])
    return out


def _query_wikidata_entities(query: str, lang: str = "tr", limit: int = 3) -> List[Dict[str, str]]:
    """AWS IP'lerinde asla engellenmeyen hızlı Wikidata yapısal bilgi özeti."""
    out: List[Dict[str, str]] = []
    cleaned = _clean_query(query, lang)
    if not cleaned or len(cleaned) < 2:
        return out
    try:
        url = "https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(
            {
                "action": "wbsearchentities",
                "search": cleaned,
                "language": lang,
                "uselang": lang,
                "format": "json",
                "limit": limit,
            }
        )
        req = urllib.request.Request(url, headers={"User-Agent": WIKI_USER_AGENT})
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        for ent in data.get("search") or []:
            label = (ent.get("label") or "").strip()
            desc = (ent.get("description") or "").strip()
            concept = (ent.get("concepturi") or "").strip()
            if label and desc:
                out.append(
                    {
                        "title": f"Wikidata: {label}",
                        "snippet": f"{label}: {desc}.",
                        "url": concept or f"https://www.wikidata.org/wiki/{ent.get('id', '')}",
                        "source_type": "wikidata",
                    }
                )
    except Exception as exc:
        _rag_log.debug("RAG yardımcı kaynak hatası: %s", str(exc)[:120])
    return out


def _query_osm_nominatim(query: str, lang: str = "tr", limit: int = 3) -> List[Dict[str, str]]:
    """AWS IP'lerinde engellenmeyen OpenStreetMap Nominatim coğrafi konum arama API'si."""
    out: List[Dict[str, str]] = []
    cleaned = _clean_query(query, lang)
    keywords = _tokenize_for_score(cleaned)
    if not cleaned or len(cleaned) < 2 or not keywords:
        return out
    kw_stems = [_stem_variants(_norm_ascii(kw)) for kw in keywords]
    type_tr = {
        "strait": "deniz geçidi / boğaz",
        "channel": "deniz geçidi / kanal",
        "peak": "dağ / zirve",
        "volcano": "volkanik dağ",
        "mountain_range": "sıradağ",
        "island": "ada",
        "bay": "körfez",
        "sea": "deniz",
        "lake": "göl",
        "river": "nehir",
        "city": "şehir",
        "town": "ilçe",
        "administrative": "idari bölge",
    }
    try:
        url = "https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(
            {
                "q": cleaned,
                "format": "jsonv2",
                "addressdetails": 1,
                "accept-language": lang,
                "limit": limit + 2,
            }
        )
        req = urllib.request.Request(url, headers={"User-Agent": "YEK-AI-YZO205/2.0 (university-project)"})
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            items = json.loads(resp.read().decode("utf-8")) or []
        for it in items:
            name = (it.get("name") or "").strip()
            disp = (it.get("display_name") or "").strip()
            if not disp:
                continue
            name_norm = _norm_ascii(name or disp)
            name_words = [_norm_ascii(w) for w in _tokenize_for_score(name or disp)]
            matched_n = sum(1 for sts in kw_stems if any(_word_matches_stems(w, sts) for w in name_words))
            if len(keywords) == 2 and matched_n < 2:
                continue
            if matched_n == 0:
                continue
            lat = it.get("lat") or ""
            lon = it.get("lon") or ""
            otype = (it.get("type") or it.get("addresstype") or "").lower()
            t_lbl = type_tr.get(otype, otype) if lang == "tr" else otype
            coord_s = f" (Koordinat: {float(lat):.4f}°K, {float(lon):.4f}°D)" if lat and lon else ""
            if lang == "tr":
                snip = f"{name or cleaned} ({t_lbl}): {disp}{coord_s}." if t_lbl else f"{name or cleaned}: {disp}{coord_s}."
            else:
                snip = f"{name or cleaned} ({t_lbl}): {disp}{coord_s}." if t_lbl else f"{name or cleaned}: {disp}{coord_s}."
            out.append(
                {
                    "title": f"OpenStreetMap: {name or cleaned}",
                    "snippet": snip,
                    "url": f"https://www.openstreetmap.org/?mlat={lat}&mlon={lon}" if lat and lon else "https://www.openstreetmap.org/",
                    "source_type": "osm",
                }
            )
            if len(out) >= limit:
                break
    except Exception as exc:
        _rag_log.debug("RAG yardımcı kaynak hatası: %s", str(exc)[:120])
    return out


def _reverse_geocode_coords(lat: float, lon: float, lang: str = "tr") -> str:
    """Koordinatları (enlem, boylam) AWS'de 100ms'de kesin il, ilçe, ülke ve deniz/bölge bilgisine çevirir."""
    skip_terms = (
        "world", "dünya", "asia", "asya", "europe", "avrupa", "eurasia", "avrasya",
        "northern hemisphere", "eastern hemisphere", "kuzey yarımküre", "doğu yarımküre",
        "etc/", "utc", "gmt", "time zone", "saat dilimi", "mediterranean",
    )
    try:
        url = "https://api.bigdatacloud.net/data/reverse-geocode-client?" + urllib.parse.urlencode(
            {"latitude": f"{lat:.5f}", "longitude": f"{lon:.5f}", "localityLanguage": lang}
        )
        req = urllib.request.Request(url, headers={"User-Agent": "YEK-AI-YZO205/2.0"})
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            data = json.loads(resp.read().decode("utf-8")) or {}
        parts: List[str] = []
        seen_p = set()
        for fld in (
            data.get("countryName"),
            data.get("principalSubdivision"),
            data.get("city"),
            data.get("locality"),
        ):
            v = (fld or "").strip()
            if v and v.lower() not in seen_p:
                seen_p.add(v.lower())
                parts.append(v)
        loc_info = data.get("localityInfo") or {}
        extras: List[str] = []
        for bucket in (loc_info.get("administrative") or [], loc_info.get("informative") or []):
            for row in bucket:
                nm = (row.get("name") or "").strip()
                desc = (row.get("description") or "").strip()
                nm_l = nm.lower()
                if not nm or nm_l in seen_p or any(st in nm_l or st in desc.lower() for st in skip_terms):
                    continue
                if re.match(r"^[A-Z]{2,3}$", nm) or nm.isdigit():
                    continue
                seen_p.add(nm_l)
                extras.append(f"{nm} ({desc})" if desc and len(desc) <= 45 else nm)
                if len(extras) >= 4:
                    break
            if len(extras) >= 4:
                break
        if parts or extras:
            head = ", ".join(parts)
            tail = "; ".join(extras)
            loc_str = f"{head} — {tail}" if (head and tail) else (head or tail)
            if lang == "tr":
                return f"Coğrafi Konum Doğrulaması ({lat:.4f}°K, {lon:.4f}°D): {loc_str}."
            return f"Geographic Location Verification ({lat:.4f}°N, {lon:.4f}°E): {loc_str}."
    except Exception:
        pass
    try:
        url = "https://nominatim.openstreetmap.org/reverse?" + urllib.parse.urlencode(
            {"lat": f"{lat:.5f}", "lon": f"{lon:.5f}", "format": "jsonv2", "accept-language": lang, "zoom": 10}
        )
        req = urllib.request.Request(url, headers={"User-Agent": "YEK-AI-YZO205/2.0 (university-project)"})
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            data = json.loads(resp.read().decode("utf-8")) or {}
        disp = (data.get("display_name") or "").strip()
        if disp:
            if lang == "tr":
                return f"Coğrafi Konum Doğrulaması ({lat:.4f}°K, {lon:.4f}°D): {disp}."
            return f"Geographic Location Verification ({lat:.4f}°N, {lon:.4f}°E): {disp}."
    except Exception:
        pass
    return ""


def _query_ddg_instant_api(query: str, lang: str = "tr") -> List[Dict[str, str]]:
    """AWS veri merkezi IP'lerinde bot engeline takılmayan resmi DuckDuckGo Instant Answer JSON API."""
    out: List[Dict[str, str]] = []
    cleaned = _clean_query(query, lang)
    if not cleaned or len(cleaned) < 2:
        return out
    try:
        url = "https://api.duckduckgo.com/?" + urllib.parse.urlencode(
            {"q": cleaned, "format": "json", "no_html": 1, "skip_disambig": 1}
        )
        req = urllib.request.Request(url, headers={"User-Agent": WIKI_USER_AGENT})
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            data = json.loads(resp.read().decode("utf-8")) or {}
        abstract = (data.get("AbstractText") or "").strip()
        heading = (data.get("Heading") or cleaned).strip()
        a_url = (data.get("AbstractURL") or "").strip()
        if abstract and len(abstract) >= 35:
            out.append(
                {
                    "title": f"InstantAPI: {heading}",
                    "snippet": abstract[:480],
                    "url": a_url or "https://duckduckgo.com/",
                    "source_type": "ddg_api",
                }
            )
    except Exception as exc:
        _rag_log.warning("DDG Instant API hatası: %s", str(exc)[:120])
    return out


_NON_HTML_OR_CDN_URL_RE = re.compile(
    r"(?:\.(?:pdf|docx?|xlsx?|pptx?|zip|rar|xml)(?:$|[?#])|^https?://(?:cdn\d*|cdn-[^./]+|static\d*|files?\d*|download)\.)",
    re.IGNORECASE,
)

_ECOMMERCE_STORE_DOMAINS = (
    "trendyol.com", "hepsiburada.com", "n11.com", "amazon.com", "amazon.com.tr",
    "cimri.com", "akakce.com", "sahibinden.com", "ciceksepeti.com", "migros.com.tr",
    "a101.com.tr", "bim.com.tr", "getir.com", "etsy.com", "ebay.com", "aliexpress.com",
    "temu.com", "pazarama.com", "idefix.com", "kitapyurdu.com", "dr.com.tr",
    "bkmkitap.com", "pttavm.com", "boyner.com.tr", "koctas.com.tr", "teknosa.com",
    "vatanbilgisayar.com", "mediamarkt.com.tr",
)

_SHOPPING_INTENT_RE = re.compile(
    r"\b(fiyat\w*|satın\s+al|satin\s+al|ne\s+kadar|kaç\s+tl|kac\s+tl|kaç\s+lira|kac\s+lira|"
    r"indirim\w*|mağaza|magaza|sipariş|siparis|price|buy|shop)\b",
    re.IGNORECASE,
)


def _is_ecommerce_store_url(url: str) -> bool:
    u = (url or "").lower()
    return any(d in u for d in _ECOMMERCE_STORE_DOMAINS)


def _is_foreign_wiki_for_lang(url: str, lang: str) -> bool:
    u = (url or "").lower()
    if "wikipedia.org" not in u:
        return False
    m = re.match(r"^https?://([a-z]{2,3})\.wikipedia\.org/", u)
    if not m:
        return False
    return m.group(1) != (lang or "tr").lower()


def _is_blocked_doc_or_cdn_url(url: str) -> bool:
    return bool(_NON_HTML_OR_CDN_URL_RE.search(url or ""))


def _engine_label_from_stype(stype: str, url: str = "") -> str:
    st = (stype or "").lower()
    if st.startswith("serper"):
        return "serper"
    if st.startswith("tavily"):
        return "tavily"
    if st.startswith("brave_api"):
        return "brave"
    if st in ("wiki_direct", "wikipedia") or "wikipedia.org" in (url or "").lower():
        return "wiki"
    if st in ("gnews_rss", "news"):
        return "rss"
    if st == "osm" or "openstreetmap.org" in (url or "").lower():
        return "osm"
    if st == "wikidata":
        return "wikidata"
    return st or "web"


def _query_serper_api(query: str, lang: str = "tr", limit: int = 6, allow_shop: bool = False) -> List[Dict[str, object]]:
    """Serper (Google Search API - Birincil): Türkçe öncelikli (gl=tr, hl=tr), answerBox + knowledgeGraph + ilk 4 temiz organic snippet."""
    out: List[Dict[str, object]] = []
    serper_key = os.getenv("SERPER_API_KEY", "").strip()
    if not serper_key:
        return out
    try:
        body_bytes = json.dumps(
            {
                "q": query,
                "gl": "tr" if lang == "tr" else "us",
                "hl": "tr" if lang == "tr" else "en",
                "num": max(6, min(limit + 2, 10)),
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            "https://google.serper.dev/search",
            data=body_bytes,
            headers={"X-API-KEY": serper_key, "Content-Type": "application/json", "User-Agent": WIKI_USER_AGENT},
        )
        with urllib.request.urlopen(req, timeout=2.6) as resp:
            data = json.loads(resp.read().decode("utf-8")) or {}

        # 1) Google AnswerBox (doğrudan cevap kutusu -> 1. sıra!)
        ab = data.get("answerBox") or {}
        if isinstance(ab, dict):
            ab_parts = []
            for k in ("answer", "snippet"):
                v = str(ab.get(k) or "").strip()
                if v and v not in ab_parts:
                    ab_parts.append(v)
            hl_list = ab.get("snippetHighlighted")
            if isinstance(hl_list, list) and not ab_parts:
                ab_parts.append(" ".join(str(x).strip() for x in hl_list if x))
            ab_text = " — ".join(ab_parts).strip()
            if len(ab_text) >= 10:
                ab_url = str(ab.get("link") or "https://google.serper.dev").strip()
                ab_title = str(ab.get("title") or query).strip()
                out.append(
                    {
                        "title": ab_title,
                        "snippet": ab_text[:480],
                        "url": ab_url,
                        "source_type": "serper_answerbox",
                        "is_api_direct": True,
                    }
                )

        # 2) Google KnowledgeGraph (varlık bilgi kartı -> konum/açıklama/nitelikler)
        kg = data.get("knowledgeGraph") or {}
        if isinstance(kg, dict):
            kg_title = str(kg.get("title") or "").strip()
            kg_type = str(kg.get("type") or "").strip()
            kg_desc = str(kg.get("description") or "").strip()
            kg_attrs = kg.get("attributes") if isinstance(kg.get("attributes"), dict) else {}
            attr_bits = [f"{ak}: {av}" for ak, av in list(kg_attrs.items())[:4] if ak and av]
            kg_parts = [p for p in (kg_type, kg_desc, "; ".join(attr_bits)) if p]
            kg_text = " — ".join(kg_parts).strip()
            if kg_title and len(kg_text) >= 12:
                kg_url = str(kg.get("descriptionLink") or kg.get("website") or "https://google.serper.dev").strip()
                out.append(
                    {
                        "title": kg_title,
                        "snippet": kg_text[:480],
                        "url": kg_url,
                        "source_type": "serper_kg",
                        "is_api_direct": True,
                    }
                )

        # 3) İlk 4 alakalı organic sonuç (e-ticaret/mağaza, sosyal gürültü, PDF/CDN ve yabancı Wiki elenir)
        org_added = 0
        for r in (data.get("organic") or []):
            u = (r.get("link") or "").strip()
            t = (r.get("title") or "").strip()
            d = (r.get("snippet") or "").strip()
            if not u or not (d or t):
                continue
            u_low = u.lower()
            if _is_blocked_doc_or_cdn_url(u):
                continue
            if not allow_shop and _is_ecommerce_store_url(u):
                continue
            if any(nd in u_low for nd in NOISE_SEARCH_DOMAINS):
                continue
            if lang == "tr" and _is_foreign_wiki_for_lang(u, "tr"):
                continue
            out.append({"title": t or _get_domain(u), "snippet": d[:460], "url": u, "source_type": "serper_api"})
            org_added += 1
            if org_added >= 4:
                break
    except Exception as exc:
        _rag_log.debug("Serper Search API hatası: %s", str(exc)[:120])
    return out


def _query_tavily_api(query: str, lang: str = "tr", limit: int = 6, allow_shop: bool = False) -> List[Dict[str, object]]:
    """Tavily Search API (Yedek): include_answer=False + search_depth=basic, yalnızca gerçek web sonuç özetleri."""
    out: List[Dict[str, object]] = []
    tavily_key = os.getenv("TAVILY_API_KEY", "").strip()
    if not tavily_key:
        return out
    try:
        body_bytes = json.dumps(
            {
                "api_key": tavily_key,
                "query": query,
                "max_results": max(4, min(limit, 8)),
                "search_depth": "basic",
                "include_answer": False,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            "https://api.tavily.com/search",
            data=body_bytes,
            headers={"Content-Type": "application/json", "User-Agent": WIKI_USER_AGENT},
        )
        with urllib.request.urlopen(req, timeout=2.8) as resp:
            data = json.loads(resp.read().decode("utf-8")) or {}

        # Yalnızca gerçek web sitelerinden dönen results özetleri (Tavily yapay zeka özeti asla kullanılmaz!)
        raw_results = list(data.get("results") or [])
        if lang == "tr":
            def _tr_res_sort(r: Dict[str, object]) -> Tuple[int, float]:
                u = str(r.get("url") or "").lower()
                txt = str(r.get("title") or "") + " " + str(r.get("content") or "")
                is_tr = 1 if (".tr/" in u or u.endswith(".tr") or "tr.wikipedia.org" in u or bool(TURKISH_CHARS.search(txt))) else 0
                return (is_tr, float(r.get("score") or 0.0))
            raw_results.sort(key=_tr_res_sort, reverse=True)

        added = 0
        for r in raw_results:
            u = (r.get("url") or "").strip()
            t = (r.get("title") or "").strip()
            d = (r.get("content") or "").strip()
            if not u or not (d or t):
                continue
            u_low = u.lower()
            if _is_blocked_doc_or_cdn_url(u):
                continue
            if not allow_shop and _is_ecommerce_store_url(u):
                continue
            if any(nd in u_low for nd in NOISE_SEARCH_DOMAINS):
                continue
            if lang == "tr" and _is_foreign_wiki_for_lang(u, "tr"):
                continue
            out.append({"title": t or _get_domain(u), "snippet": d[:460], "url": u, "source_type": "tavily_api"})
            added += 1
            if added >= 4:
                break
    except Exception as exc:
        _rag_log.debug("Tavily Search API hatası: %s", str(exc)[:120])
    return out


def _query_optional_search_api(query: str, lang: str = "tr", limit: int = 6, allow_shop: bool = False) -> List[Dict[str, object]]:
    """Birincil: Serper (Google TR); Yedek: Tavily (yalnızca Serper yoksa/boşsa/hatalıysa)."""
    if os.getenv("SERPER_API_KEY", "").strip():
        serper_out = _query_serper_api(query, lang=lang, limit=limit, allow_shop=allow_shop)
        if serper_out:
            return serper_out
    if os.getenv("TAVILY_API_KEY", "").strip():
        tavily_out = _query_tavily_api(query, lang=lang, limit=limit, allow_shop=allow_shop)
        if tavily_out:
            return tavily_out

    brave_key = os.getenv("BRAVE_API_KEY", "").strip()
    if brave_key:
        out: List[Dict[str, object]] = []
        try:
            url = "https://api.search.brave.com/res/v1/web/search?" + urllib.parse.urlencode(
                {"q": query, "count": limit, "search_lang": "tr" if lang == "tr" else "en"}
            )
            req = urllib.request.Request(
                url,
                headers={"Accept": "application/json", "X-Subscription-Token": brave_key, "User-Agent": WIKI_USER_AGENT},
            )
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                data = json.loads(resp.read().decode("utf-8")) or {}
            for r in ((data.get("web") or {}).get("results") or [])[:limit]:
                u = (r.get("url") or "").strip()
                t = (r.get("title") or "").strip()
                d = (r.get("description") or "").strip()
                if u and (d or t) and not _is_blocked_doc_or_cdn_url(u):
                    out.append({"title": t or _get_domain(u), "snippet": d[:460], "url": u, "source_type": "brave_api"})
            if out:
                return out
        except Exception as exc:
            _rag_log.debug("Brave Search API hatası: %s", str(exc)[:120])
    return []


def _apply_cross_verification_boost(evidence_pool: List[Dict[str, object]]) -> None:
    """2+ bağımsız domain'de ortak geçen kritik olguları/isimleri/sayıları çapraz doğrulama bonusuyla öne çıkarır."""
    if len(evidence_pool) < 3:
        return
    token_domains: Dict[str, set] = {}
    for item in evidence_pool[:40]:
        if float(item.get("score") or 0.0) < 2.0:
            continue
        dom = str(item.get("domain") or "")
        if not dom:
            continue
        txt = str(item.get("text") or "")
        # Özel isimler ve 4 haneli yıllar/sayılar
        facts = set(re.findall(r"\b(?:[A-ZÇĞİÖŞÜ][a-zçğıöşü]{2,}|\d{4}|\d+[.,]\d+)\b", txt))
        for f in facts:
            fk = f.lower()
            if fk not in STOPWORDS:
                token_domains.setdefault(fk, set()).add(dom)

    corroborated = {k for k, doms in token_domains.items() if len(doms) >= 2}
    if not corroborated:
        return

    for item in evidence_pool:
        if float(item.get("score") or 0.0) < 2.0:
            continue
        txt = str(item.get("text") or "")
        facts = {f.lower() for f in re.findall(r"\b(?:[A-ZÇĞİÖŞÜ][a-zçğıöşü]{2,}|\d{4}|\d+[.,]\d+)\b", txt)}
        hits = len(facts & corroborated)
        if hits >= 2:
            item["score"] = float(item["score"]) + min(hits * 0.9, 5.5)


def _filter_evidence_by_keyword_coverage(
    evidence_pool: List[Dict[str, object]],
    query_keywords: List[str],
) -> List[Dict[str, object]]:
    """Tüm kaynaklar (Serper/Tavily/Wikipedia/RSS/OSM) birleştirilirken tek merkezden çalışan genel çoklu-kelime eşleşme filtresi."""
    if not evidence_pool or len(query_keywords) < 2:
        return evidence_pool

    uniq_norms: List[str] = []
    for kw in query_keywords:
        kn = _norm_ascii(kw)
        if kn and kn not in uniq_norms:
            uniq_norms.append(kn)
    if len(uniq_norms) < 2:
        return evidence_pool

    q_stems = [_stem_variants(kn) for kn in uniq_norms]
    n_kw = len(q_stems)
    full_phrase = " ".join(uniq_norms)
    full_hit_threshold = n_kw if n_kw <= 3 else max(3, math.ceil(n_kw * 0.80))

    scored_items: List[Tuple[Dict[str, object], int, bool]] = []
    for item in evidence_pool:
        title = str(item.get("title") or "")
        text = str(item.get("text") or "")
        comb_norm = _norm_ascii(title + " " + text)
        words_norm = [_norm_ascii(w) for w in _tokenize_for_score(title + " " + text)]
        kw_hits = sum(1 for sts in q_stems if any(_word_matches_stems(w, sts) for w in words_norm))
        phrase_hit = full_phrase in comb_norm
        if phrase_hit:
            item["score"] = float(item.get("score") or 0.0) + 6.0
        item["_kw_hits"] = kw_hits
        item["_kw_ratio"] = kw_hits / n_kw
        scored_items.append((item, kw_hits, phrase_hit))

    strong_full = [
        (it, hits, ph)
        for it, hits, ph in scored_items
        if hits >= full_hit_threshold and float(it.get("score") or 0.0) >= 3.0
    ]

    if strong_full:
        # 2+ güçlü tam eşleşme varsa yalnızca bunları koru (kısmi/adaş sonuçların [KAYNAKLAR] bloğuna sızmasını tamamen engelle)
        if len(strong_full) >= 2:
            return [it for it, _, _ in strong_full]
        # Tek güçlü tam eşleşme varsa: yalnızca 1 kelimelik kısmi eşleşmeleri kesinlikle ele, en az >=%65 kapsayan güçlü destekçileri tut
        min_support = max(2, n_kw - 1)
        filtered = [
            it
            for it, hits, _ in scored_items
            if (hits >= full_hit_threshold)
            or (hits >= min_support and (hits / n_kw) >= 0.65 and float(it.get("score") or 0.0) >= 6.0)
        ]
        return filtered if filtered else [it for it, _, _ in strong_full]

    # Tam eşleşme çıkmadıysa ama >=2 kelime eşleşen sonuçlar varsa, yalnızca 1 kelime benzerliğiyle gelen adaşları ele
    multi_hits = [it for it, hits, _ in scored_items if hits >= 2 and float(it.get("score") or 0.0) >= 2.5]
    if multi_hits:
        return multi_hits

    return evidence_pool


def _run_web_rag_for_query(
    search_q: str,
    lang: str,
    max_chunks: int = 6,
    max_chars: int = 3200,
) -> Tuple[List[str], List[Dict[str, str]], int, float]:
    region = "tr-tr" if lang == "tr" else "us-en"
    needs_fresh = bool(FRESHNESS_HINTS.search(search_q))
    year = datetime.now().year
    web_q = clean_search_query(search_q, lang=lang)
    cleaned_q = clean_wikipedia_query(search_q, lang=lang)
    print(f'[RAG QUERY] Orijinal: "{search_q}" -> Temiz: "{web_q}" (Wiki: "{cleaned_q}")', flush=True)
    is_ent = _is_pure_entity_phrase(cleaned_q) and not needs_fresh
    wants_loc = bool(re.search(r"\b(nerede|nerededir|nerde|nerdedir|hangi\s+ilde|where\s+is)\b", search_q, re.I))
    quoted_ent = f'"{cleaned_q}"'
    if wants_loc and lang == "tr" and not re.search(r"\b(nerede|nerededir|nerde|nerdedir)\b", web_q, re.I):
        web_q_plain = f"{cleaned_q} nerededir"
    elif wants_loc and lang == "en" and "where" not in web_q.lower():
        web_q_plain = f"where is {cleaned_q}"
    else:
        web_q_plain = web_q
    if needs_fresh and str(year) not in web_q_plain:
        web_q_plain = f"{cleaned_q} {year}"

    cleaned_dated = f"{cleaned_q} {year}" if (needs_fresh and str(year) not in cleaned_q) else cleaned_q
    tlim_text = "y" if needs_fresh else None

    candidates: List[Dict[str, object]] = []
    gnews_window = "1d" if ULTRA_FRESH_HINTS.search(search_q) else "7d"
    has_serper = bool(os.getenv("SERPER_API_KEY", "").strip())
    has_tavily = bool(os.getenv("TAVILY_API_KEY", "").strip())
    has_brave_api = bool(os.getenv("BRAVE_API_KEY", "").strip())
    has_paid_api = has_serper or has_tavily or has_brave_api
    allow_shop = bool(_SHOPPING_INTENT_RE.search(search_q))
    # Birincil motor: Serper (Google TR); Yedek motor: Tavily (yalnızca Serper yoksa/boşsa/hatalıysa) + RSS + Türkçe Wikipedia:
    search_tasks: List[Tuple[object, tuple]] = [
        (_query_google_news_rss, (web_q, lang, gnews_window if needs_fresh else None, False, 8)),
        (_query_wikipedia_direct_summary, (cleaned_q, lang)),
        (_query_wikipedia_titles, (cleaned_q, lang, 4)),
        (_query_wikidata_entities, (cleaned_q, lang, 3)),
        (_query_ddg_instant_api, (cleaned_q, lang)),
    ]
    free_engine_tasks: List[Tuple[object, tuple]] = [
        (_query_single_engine, ("brave", web_q_plain, region, 8, tlim_text)),
        (_query_single_engine, ("yandex", web_q_plain, region, 8, tlim_text)),
        (_query_single_engine, ("startpage", web_q_plain, region, 6, tlim_text)),
        (_query_single_engine, ("mojeek", cleaned_dated, region, 6, None)),
        (_query_single_engine, ("bing", web_q_plain, region, 8, tlim_text)),
        (_query_single_engine, ("duckduckgo", web_q_plain, region, 8, tlim_text)),
    ]
    if is_ent:
        free_engine_tasks.append((_query_single_engine, ("brave", quoted_ent, region, 6, None)))

    if has_serper:
        # Serper anahtarı varsa BİRİNCİL olarak yalnızca Serper çağrılır (Tavily sadece yedek!)
        search_tasks.insert(0, (_query_serper_api, (web_q_plain, lang, 6, allow_shop)))
    elif has_tavily:
        search_tasks.insert(0, (_query_tavily_api, (web_q_plain, lang, 6, allow_shop)))
    elif has_brave_api:
        search_tasks.insert(0, (_query_optional_search_api, (web_q_plain, lang, 6, allow_shop)))
    else:
        search_tasks.extend(free_engine_tasks)
    if wants_loc:
        search_tasks.append((_query_osm_nominatim, (cleaned_q, lang, 3)))
    if needs_fresh:
        search_tasks.append((_query_news_engine, (cleaned_q, region, lang, 8, "m")))

    t_search0 = time.time()
    for res_list in _run_pool_bounded(search_tasks, timeout=3.0, max_workers=12):
        if isinstance(res_list, list):
            candidates.extend(res_list)

    _SERPER_TYPES = ("serper_answerbox", "serper_kg", "serper_api")
    _PAID_TYPES = ("serper_answerbox", "serper_kg", "serper_api", "tavily_api", "brave_api")
    got_serper_hits = any(c.get("source_type") in _SERPER_TYPES for c in candidates)
    # Serper hata verdiyse veya boş döndüyse yedek olarak Tavily'yi çalıştır (include_answer=False!)
    if has_serper and not got_serper_hits and has_tavily:
        _rag_log.info("Serper boş/hatalı (q='%s'); yedek Tavily API deneniyor.", cleaned_q[:40])
        candidates.extend(_query_tavily_api(web_q_plain, lang=lang, limit=6, allow_shop=allow_shop))

    got_paid_api_hits = any(c.get("source_type") in _PAID_TYPES for c in candidates)
    # API anahtarı hatalı/kotası doluysa sessizce ve çökmeden ücretsiz motor yedeğine düş
    if has_paid_api and not got_paid_api_hits:
        _rag_log.info("API araması boş/hatalı (q='%s'); ücretsiz web motor + RSS + Wiki yedeği çalıştırılıyor.", cleaned_q[:40])
        for res_list in _run_pool_bounded(free_engine_tasks, timeout=2.2, max_workers=len(free_engine_tasks)):
            if isinstance(res_list, list):
                candidates.extend(res_list)

    # Son çare: tüm motorlar boş dönerse tek özet bilgi yazıp temizlenmiş varlıkla RSS yedeğini dene
    if not candidates and not needs_fresh:
        _rag_log.info("Ana motorlar sonuç döndürmedi (q='%s', lang=%s); RSS yedeği deneniyor.", cleaned_q, lang)
        candidates.extend(_query_google_news_rss(cleaned_q, lang, None, False, 5))

    unique_sources: List[Dict[str, object]] = []
    seen_norm = set()
    stale_pattern = re.compile(r"(eski[_ -]|kapatılan|former[_ -]|defunct|historical)", re.I)
    wants_social = bool(re.search(r"\b(youtube|tiktok|instagram|facebook|pinterest)\b", search_q, re.I))
    for c in candidates:
        u = str(c.get("url") or "")
        t = str(c.get("title") or "")
        stype = str(c.get("source_type") or "")
        u_low = u.lower()
        if not c.get("is_api_direct"):
            if _is_blocked_doc_or_cdn_url(u):
                continue
            if not allow_shop and _is_ecommerce_store_url(u):
                continue
            if lang == "tr" and _is_foreign_wiki_for_lang(u, "tr"):
                continue
        if not wants_social and any(nd in u_low for nd in NOISE_SEARCH_DOMAINS):
            continue
        if needs_fresh and (stale_pattern.search(urllib.parse.unquote(u)) or stale_pattern.search(t)):
            continue
        norm = _normalize_url(u) if not c.get("is_api_direct") else f"direct:{stype}:{t[:40]}"
        if norm and norm in seen_norm:
            continue
        if norm:
            seen_norm.add(norm)
        unique_sources.append(c)

    if not unique_sources:
        return [], [], 0, 0.0

    q_tokens = _tokenize_for_score(cleaned_q)
    evidence_pool: List[Dict[str, object]] = []

    def _deep_read(src: Dict[str, object]) -> List[Dict[str, object]]:
        url = str(src.get("url") or "")
        title = str(src.get("title") or "Kaynak")
        snippet = _clean_rag_text(str(src.get("snippet") or ""))
        stype = str(src.get("source_type") or "")
        domain = _get_domain(url) or _engine_label_from_stype(stype, url)
        eng = _engine_label_from_stype(stype, url)
        items = []

        # 0) Serper answerBox / knowledgeGraph ve Tavily doğrudan özet cevabı -> 1. sıra öncelikli (kazıma gerektirmez!)
        if stype in ("serper_answerbox", "serper_kg", "tavily_answer"):
            if len(snippet) >= 12:
                combined_ans = f"{title}: {snippet}" if (title and title.lower()[:20] not in snippet.lower()) else snippet
                sc = _score_passage(combined_ans, title, q_tokens, url, needs_fresh=needs_fresh, query_raw=search_q)
                base_bonus = 26.0 if stype == "serper_answerbox" else (22.0 if stype == "serper_kg" else 21.0)
                if lang == "tr" and (TURKISH_CHARS.search(snippet) or ".tr" in url.lower()):
                    base_bonus += 3.0
                items.append(
                    {
                        "score": max(sc, 4.0) + base_bonus,
                        "title": title,
                        "url": url,
                        "domain": domain,
                        "text": snippet,
                        "engine": eng,
                        "is_api_direct": True,
                    }
                )
            return items

        # Doğrudan Wikipedia API özeti -> eşleşen güvenilir ansiklopedik özet
        if stype == "wiki_direct":
            if len(snippet) >= 45:
                sc = _score_passage(f"[Giriş] {snippet}", title, q_tokens, url, needs_fresh=needs_fresh, query_raw=search_q)
                if sc >= 3.0:
                    lang_bonus = 18.0 if f"{lang}.wikipedia.org" in domain else 2.0
                    exact_bonus = 12.0 if src.get("wiki_exact") else 0.0
                    items.append({"score": sc + lang_bonus + exact_bonus, "title": title, "url": url, "domain": domain, "text": snippet, "engine": "wiki", "is_wiki_direct": True})
            return items

        # Wikidata / OpenStreetMap / DDG Instant API yapısal tanımı -> yalnızca gerçek eşleşmede (sc >= 3.0) öncelik bonusu al!
        if stype in ("wikidata", "osm", "ddg_api"):
            if len(snippet) >= 12:
                sc = _score_passage(snippet, title, q_tokens, url, needs_fresh=needs_fresh, query_raw=search_q)
                if sc >= 3.0:
                    sc += 4.5 if stype == "osm" else 4.0
                dom_name = "openstreetmap.org" if stype == "osm" else ("duckduckgo.com" if stype == "ddg_api" else "wikidata.org")
                items.append({"score": sc, "title": title, "url": url, "domain": dom_name, "text": snippet, "engine": eng})
            return items

        # Google News Canlı RSS öğesi -> tazelik bonusu YALNIZCA güncel/haber sorularında (needs_fresh=True) uygulanır!
        if stype == "gnews_rss":
            age_h = float(src.get("age_hours") or 9999.0)
            sc = _score_passage(snippet, title, q_tokens, url, needs_fresh=needs_fresh, query_raw=search_q)
            if needs_fresh:
                fresh_bonus = 14.0 if age_h <= 6 else (10.0 if age_h <= 24 else (6.5 if age_h <= 168 else 2.5))
                items.append({"score": max(sc, 1.5) + fresh_bonus, "title": title, "url": url, "domain": "news.google.com", "text": snippet, "engine": "rss"})
            elif sc >= 2.0:
                items.append({"score": sc, "title": title, "url": url, "domain": "news.google.com", "text": snippet, "engine": "rss"})
            return items

    def _deep_read_fast(src: Dict[str, object], allow_html_scrape: bool = False, page_timeout: float = 3.0) -> List[Dict[str, object]]:
        url = str(src.get("url") or "")
        title = str(src.get("title") or "Kaynak")
        snippet = _clean_rag_text(str(src.get("snippet") or ""))
        stype = str(src.get("source_type") or "")
        domain = _get_domain(url)
        eng = _engine_label_from_stype(stype, url)
        items = []

        if len(snippet) >= 40 and snippet.lower().strip() != title.lower().strip():
            sc = _score_passage(snippet, title, q_tokens, url, needs_fresh=needs_fresh, query_raw=search_q)
            if sc > 0.0:
                if stype == "serper_api":
                    sc += 6.5
                elif stype in ("tavily_api", "brave_api"):
                    sc += 5.0
                if lang == "tr" and (".tr" in domain or TURKISH_CHARS.search(snippet)):
                    sc += 2.5
                if stype == "news" and needs_fresh:
                    sc += 4.5
                items.append({"score": sc, "title": title, "url": url, "domain": domain, "text": snippet, "engine": eng})

        wiki_info = _extract_wiki_title_from_url(url)
        if wiki_info:
            w_lang, w_title = wiki_info
            if lang == "tr" and w_lang != "tr":
                return items
            for heading, para in _fetch_full_wiki_passages(w_title, lang=w_lang):
                cpara = _clean_rag_text(para)
                if len(cpara) < 35:
                    continue
                labeled = f"[{heading}] {cpara}"
                sc = _score_passage(labeled, w_title, q_tokens, url, needs_fresh=needs_fresh, query_raw=search_q)
                if heading in ("Giriş", "Lead", "Özet", "Summary", "İçindekiler", "Ana Tablo", "Main Table", "Karakterler", "Konusu", "Konu") and sc >= 4.0:
                    sc += 5.5
                items.append({"score": sc, "title": f"Wikipedia: {w_title}", "url": url, "domain": domain, "text": cpara, "engine": "wiki"})
        elif allow_html_scrape and url and not _is_low_quality_domain(url) and not _is_blocked_doc_or_cdn_url(url):
            for para in _fetch_web_page_passages(url, timeout=page_timeout, max_lead_chars=750):
                if len(para) >= 55 and para.lower().strip() != title.lower().strip():
                    sc = _score_passage(para, title, q_tokens, url, needs_fresh=needs_fresh, query_raw=search_q)
                    if stype == "news" and needs_fresh:
                        sc += 2.5
                    items.append({"score": sc + 1.2, "title": title, "url": url, "domain": domain, "text": para, "engine": eng})
        return items

    # Doğrudan API yanıtları (Serper answerBox/KG, Tavily answer), Wikipedia özeti, Google News RSS, Wikidata, OSM anında işlenir
    _DIRECT_READ_TYPES = ("serper_answerbox", "serper_kg", "tavily_answer", "wiki_direct", "gnews_rss", "wikidata", "osm", "ddg_api")
    rss_srcs = [s for s in unique_sources if s.get("source_type") in _DIRECT_READ_TYPES]
    web_srcs = [s for s in unique_sources if s.get("source_type") not in _DIRECT_READ_TYPES]

    q_phrase_norm = _norm_ascii(cleaned_q)
    q_tok_stems = [_stem_variants(_norm_ascii(kw)) for kw in q_tokens]
    wants_incident = bool(_INCIDENT_NEWS_NOISE_RE.search(search_q))

    def _src_priority(s: Dict[str, object]) -> float:
        u = str(s.get("url") or "")
        t = str(s.get("title") or "")
        sn = str(s.get("snippet") or "")
        comb_norm = _norm_ascii(t + " " + sn)
        t_words = [_norm_ascii(w) for w in _tokenize_for_score(t)]
        auth = _authority_boost(u)
        wiki_b = 2.8 if "wikipedia.org" in u.lower() else 0.0
        gov_b = 2.2 if (".gov.tr" in u.lower() or ".edu.tr" in u.lower() or ".bel.tr" in u.lower()) else 0.0
        tr_b = 1.8 if (lang == "tr" and (".tr" in _get_domain(u) or TURKISH_CHARS.search(t + " " + sn))) else 0.0
        t_hits = sum(1 for sts in q_tok_stems if any(_word_matches_stems(w, sts) for w in t_words))
        phrase_b = 6.0 if (len(q_tokens) >= 2 and q_phrase_norm and q_phrase_norm in comb_norm) else 0.0
        def_b = 3.0 if (not needs_fresh and _DEFINITIONAL_GEO_RE.search(comb_norm)) else 0.0
        homonym_pen = -12.0 if (len(q_tokens) == 2 and "," in t and t_hits < 2 and q_phrase_norm not in comb_norm) else 0.0
        noise_pen = -4.5 if (not needs_fresh and not wants_incident and not def_b and _INCIDENT_NEWS_NOISE_RE.search(comb_norm)) else 0.0
        seo_pen = -6.0 if (_is_low_quality_domain(u) or _THIN_MAP_SEO_RE.search(comb_norm)) else 0.0
        return auth * 3.5 + wiki_b + gov_b + tr_b + t_hits * 1.4 + phrase_b + def_b + homonym_pen + noise_pen + seo_pen

    web_srcs.sort(key=_src_priority, reverse=True)

    for rs in rss_srcs[:12]:
        evidence_pool.extend(_deep_read(rs))

    # 1) Seçici ve Paralel Sayfa Okuma:
    # Serper/Tavily zaten temiz snippet + answerBox/answer döndürdüyse harici HTML kazıyıp vakit kaybetme!
    wiki_srcs = [s for s in web_srcs if "wikipedia.org" in str(s.get("url") or "").lower()][:2]
    non_wiki_srcs = [s for s in web_srcs if "wikipedia.org" not in str(s.get("url") or "").lower()]

    top_reliable_pages: List[Dict[str, object]] = []
    if not got_paid_api_hits:
        seen_fetch_doms = set()
        for s in non_wiki_srcs:
            u = str(s.get("url") or "")
            dom = _get_domain(u)
            if not dom or dom in seen_fetch_doms or _is_low_quality_domain(u) or _is_blocked_doc_or_cdn_url(u):
                continue
            if _src_priority(s) < 2.5:
                continue
            seen_fetch_doms.add(dom)
            top_reliable_pages.append(s)
            if len(top_reliable_pages) >= 2:
                break

    elapsed_so_far = time.time() - t_search0
    has_strong_wiki_direct = any(it.get("is_wiki_direct") and float(it.get("score") or 0.0) >= 22.0 for it in evidence_pool)
    rem_budget = max(1.0, min(2.2, 5.0 - elapsed_so_far))
    parallel_reads: List[Tuple[object, tuple]] = []
    for ws in wiki_srcs[: (0 if (has_strong_wiki_direct and got_paid_api_hits) else (1 if has_strong_wiki_direct else 2))]:
        parallel_reads.append((_deep_read_fast, (ws, False, rem_budget)))
    if elapsed_so_far < 3.4 and top_reliable_pages:
        for ps in top_reliable_pages[:2]:
            parallel_reads.append((_deep_read_fast, (ps, True, rem_budget)))

    fetched_urls = {_normalize_url(str(s.get("url") or "")) for s in top_reliable_pages}
    if parallel_reads:
        for res_items in _run_pool_bounded(parallel_reads, timeout=rem_budget, max_workers=min(6, len(parallel_reads))):
            if isinstance(res_items, list):
                evidence_pool.extend(res_items)

    # Serper/Tavily organic ve diğer arama özetlerini (snippet) 0ms'de doğrudan havuza ekle (sayfa kazımadan anında!)
    for src in non_wiki_srcs[:24]:
        u = str(src.get("url") or "")
        if _normalize_url(u) in fetched_urls:
            continue
        snippet = _clean_rag_text(str(src.get("snippet") or ""))
        if len(snippet) >= 35:
            title = str(src.get("title") or "Kaynak")
            stype = str(src.get("source_type") or "")
            dom = _get_domain(u)
            sc = _score_passage(snippet, title, q_tokens, u, needs_fresh=needs_fresh, query_raw=search_q)
            if sc > 0.0:
                if stype == "serper_api":
                    sc += 6.5
                elif stype in ("tavily_api", "brave_api"):
                    sc += 5.0
                if lang == "tr" and (".tr" in dom or TURKISH_CHARS.search(snippet)):
                    sc += 2.5
                if stype == "news" and needs_fresh:
                    sc += 4.5
                evidence_pool.append({"score": sc, "title": title, "url": u, "domain": dom, "text": snippet, "engine": _engine_label_from_stype(stype, u)})

    _rag_log.info(
        "RAG q='%s' lang=%s scanned=%d fetched=%d pool=%d elapsed=%.2fs",
        cleaned_q[:45],
        lang,
        len(unique_sources),
        len(wiki_srcs) + len(top_reliable_pages),
        len(evidence_pool),
        time.time() - t_search0,
    )

    _apply_cross_verification_boost(evidence_pool)
    evidence_pool = _filter_evidence_by_keyword_coverage(evidence_pool, q_tokens)
    # Güncel olay/fiyat/haber/spor sorularında web & haber kaynaklarına, tarih/coğrafya/kavram sorularında web + Wikipedia harmanına öncelik ver!
    def _is_wiki_dom(dom_str: str) -> bool:
        return "wikipedia.org" in (dom_str or "").lower()

    def _is_fresh_web_item(x: Dict[str, object]) -> bool:
        dom_s = str(x.get("domain") or "").lower()
        return (not _is_wiki_dom(dom_s)) and (dom_s == "news.google.com" or float(x.get("score") or 0.0) >= 6.0)

    if needs_fresh:
        evidence_pool.sort(
            key=lambda x: (
                1 if float(x.get("_kw_ratio") or 0.0) >= 0.80 else 0,
                1 if x.get("is_api_direct") else 0,
                1 if _is_fresh_web_item(x) else 0,
                float(x["score"]),
            ),
            reverse=True,
        )
    else:
        evidence_pool.sort(
            key=lambda x: (
                1 if float(x.get("_kw_ratio") or 0.0) >= 0.80 else 0,
                2 if x.get("is_api_direct") else (1 if (x.get("is_wiki_direct") and float(x.get("score") or 0.0) >= 18.0 and f"{lang}.wikipedia.org" in str(x.get("domain") or "")) else 0),
                float(x["score"]),
            ),
            reverse=True,
        )
    top_score = float(evidence_pool[0]["score"]) if evidence_pool else 0.0

    # Kaynak çeşitliliği harmanlama: 900-950 karakter bütçesi tek bir siteye (veya yalnızca Wikipedia'ya) ayrılmaz!
    # En az 2-3 farklı kaynak kategorisi (web/haber/resmi + ansiklopedik özet) dengeli şekilde harmanlanır.
    has_non_wiki_alt = any(
        (not _is_wiki_dom(str(it.get("domain") or "")))
        and float(it.get("score") or 0.0) >= max(1.8, top_score * 0.12)
        and len(str(it.get("text") or "")) >= 30
        for it in evidence_pool
    )
    if has_non_wiki_alt and len(evidence_pool) >= 2:
        # 1. kaynak Wikipedia ise, 2. sıraya mutlaka en yüksek puanlı Wikipedia-dışı web/haber/resmi kaynağı yerleştir
        first_is_wiki = _is_wiki_dom(str(evidence_pool[0].get("domain") or ""))
        reordered: List[Dict[str, object]] = [evidence_pool[0]]
        rest = evidence_pool[1:]
        if first_is_wiki:
            non_wiki_best = next(
                (i for i, it in enumerate(rest) if (not _is_wiki_dom(str(it.get("domain") or ""))) and float(it.get("score") or 0.0) >= max(1.8, top_score * 0.12)),
                -1,
            )
            if non_wiki_best >= 0:
                reordered.append(rest.pop(non_wiki_best))
        elif not needs_fresh:
            # 1. kaynak web/haber ise ve ansiklopedik Wikipedia desteği varsa 2. sıraya ekle
            wiki_best = next(
                (i for i, it in enumerate(rest) if _is_wiki_dom(str(it.get("domain") or "")) and float(it.get("score") or 0.0) >= max(3.0, top_score * 0.18)),
                -1,
            )
            if wiki_best >= 0:
                reordered.append(rest.pop(wiki_best))
        evidence_pool = reordered + rest

    selected_chunks: List[str] = []
    selected_sources: List[Dict[str, str]] = []
    seen_source_urls = set()
    seen_texts = set()
    seen_full_lows: List[str] = []
    seen_sentences = set()
    url_counts: Dict[str, int] = {}
    domain_counts: Dict[str, int] = {}
    wiki_selected_count = 0
    total_chars = 0

    # Çoklu tara, az ve öz gönder: Yalnızca en yüksek güvenilirlikli ilk 2-3 farklı kaynak, sert 900-950 karakter bütçesi!
    max_selected = max(2, min(max_chunks, 3))
    hard_budget = min(max_chars, 950)
    first_source_cap = min(460, int(hard_budget * 0.50))
    secondary_source_cap = min(250, max(160, (hard_budget - first_source_cap) // 2))
    min_keep_score = max(1.0, top_score * 0.18)

    def _clean_cut_sentence(text: str, limit: int) -> str:
        if len(text) <= limit:
            return text
        cut = text[:limit].rstrip()
        # Önce tam cümle sınırından (., !, ?) temiz kırp
        best_end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        if best_end >= int(limit * 0.45):
            return cut[: best_end + 1].rstrip()
        if cut.endswith((".", "!", "?")):
            return cut
        # Cümle sınırı yoksa kelime ortasından asla kesme
        if " " in cut:
            cut = cut.rsplit(" ", 1)[0].rstrip(",;:—–- ")
        return cut + "."

    for item in evidence_pool:
        if item["score"] <= 0.1:
            break
        if len(selected_chunks) >= 2 and item["score"] < min_keep_score:
            break
        u = str(item["url"])
        norm_u = _normalize_url(u)
        dom = str(item.get("domain") or _get_domain(u) or "web")
        # Zayıf harita/dizin sitelerini elimizde zaten >=1 güçlü kaynak varsa tekil gürültü olarak alma
        if _is_low_quality_domain(u) and len(selected_chunks) >= 1:
            continue
        if norm_u and url_counts.get(norm_u, 0) >= 1:
            continue
        # Wikipedia dışı güçlü alternatif varken tek başına 2 Wikipedia kopyasıyla bütçeyi doldurma
        if _is_wiki_dom(dom) and wiki_selected_count >= 1 and has_non_wiki_alt:
            continue
        if domain_counts.get(dom, 0) >= 1:
            continue
        raw_txt = _clean_rag_text(str(item["text"]))
        min_txt_len = 12 if item.get("is_api_direct") else 30
        if len(raw_txt) < min_txt_len:
            continue
        # Kaynaklar arası tekrar eden cümleleri temizle
        dedup_sents: List[str] = []
        for s in re.split(r"(?<=[.!?])\s+", raw_txt):
            sk = re.sub(r"\W+", "", s.lower())[:55]
            if sk and sk in seen_sentences:
                continue
            if sk:
                seen_sentences.add(sk)
            dedup_sents.append(s.strip())
        raw_txt = " ".join(dedup_sents).strip()
        if len(raw_txt) < min_txt_len:
            continue
        raw_low = raw_txt.lower()
        txt_key = raw_low[:75]
        if txt_key in seen_texts or any(raw_low in prev or prev in raw_low for prev in seen_full_lows):
            continue

        clean_title = re.sub(r"^(?:wikipedia|wikidata|openstreetmap|instantapi)\s*:\s*", "", str(item.get("title") or ""), flags=re.I).strip()
        if clean_title and clean_title.lower()[:28] not in raw_low and len(clean_title) <= 60:
            body = f"{clean_title} — {raw_txt}"
        else:
            body = raw_txt

        # 1. kaynak maks ~460 karakter; 2. ve 3. kaynaklar kalan ~490 karakteri temiz paylaşır
        item_cap = first_source_cap if not selected_chunks else secondary_source_cap
        # `[Kaynak N - domain]: ` etiketi için ~26 karakter pay bırak
        avail = hard_budget - total_chars - len(dom) - 24
        if avail < 110 and len(selected_chunks) >= 1:
            break
        effective_cap = min(item_cap, max(110, avail))
        body = _clean_cut_sentence(body, effective_cap)
        if len(body) < (15 if item.get("is_api_direct") else 35):
            continue

        piece = f"{dom} || {body}"
        selected_chunks.append(piece)
        seen_texts.add(txt_key)
        seen_full_lows.append(raw_low)
        if norm_u:
            url_counts[norm_u] = url_counts.get(norm_u, 0) + 1
        domain_counts[dom] = domain_counts.get(dom, 0) + 1
        if _is_wiki_dom(dom):
            wiki_selected_count += 1
        total_chars += len(body) + len(dom) + 18

        eng_tag = str(item.get("engine") or _engine_label_from_stype("", u))
        if u and norm_u not in seen_source_urls:
            seen_source_urls.add(norm_u)
            selected_sources.append({"title": str(item["title"]), "url": u, "engine": eng_tag})
        elif item.get("is_api_direct"):
            selected_sources.append({"title": str(item["title"]), "url": u or f"https://{eng_tag}.local", "engine": eng_tag})
        if len(selected_chunks) >= max_selected or total_chars >= hard_budget - 110:
            break

    # Konum sorularında kaynakta ondalık veya DMS (39° 25′ 36″ K, 26° 13′ 26″ D) koordinat geçiyorsa kesin il/ilçe/deniz doğrulaması ekle
    if wants_loc and selected_chunks and (time.time() - t_search0) < 7.8:
        joined_sel = " ".join(selected_chunks)
        lat_v = lon_v = None
        m_coord = re.search(
            r"(\d{1,2}\.\d{3,6})\s*(?:°?\s*[KkNn]|enlem|kuzey|lat)[^\d]{1,35}(\d{1,3}\.\d{3,6})\s*(?:°?\s*[DdEe]|boylam|doğu|dogu|lon)",
            joined_sel,
            re.IGNORECASE,
        )
        if m_coord:
            try:
                lat_v, lon_v = float(m_coord.group(1)), float(m_coord.group(2))
            except Exception:
                lat_v = lon_v = None
        else:
            m_dms = re.search(
                r"(\d{1,2})\s*°\s*(\d{1,2})\s*[′']\s*(\d{1,2}(?:\.\d+)?)\s*[″\"]?\s*(?:kuzey|k\b|n\b)[^\d]{1,25}"
                r"(\d{1,3})\s*°\s*(\d{1,2})\s*[′']\s*(\d{1,2}(?:\.\d+)?)\s*[″\"]?\s*(?:doğu|dogu|d\b|e\b)",
                joined_sel,
                re.IGNORECASE,
            )
            if m_dms:
                try:
                    lat_v = float(m_dms.group(1)) + float(m_dms.group(2)) / 60.0 + float(m_dms.group(3)) / 3600.0
                    lon_v = float(m_dms.group(4)) + float(m_dms.group(5)) / 60.0 + float(m_dms.group(6)) / 3600.0
                except Exception:
                    lat_v = lon_v = None
        if lat_v is not None and lon_v is not None and -90.0 <= lat_v <= 90.0 and -180.0 <= lon_v <= 180.0:
            try:
                geo_line = _reverse_geocode_coords(lat_v, lon_v, lang)
                if geo_line:
                    # Wikipedia zaten 1. sıradaysa 1. sırayı koru; OSM koordinat doğrulamasını 2. sıraya koy
                    if selected_chunks and selected_chunks[0].startswith("tr.wikipedia.org") or (selected_chunks and selected_chunks[0].startswith("en.wikipedia.org")):
                        if not any(ch.startswith("openstreetmap.org ||") for ch in selected_chunks):
                            selected_chunks.insert(1, f"openstreetmap.org || {geo_line}")
                    else:
                        selected_chunks.insert(0, f"openstreetmap.org || {geo_line}")
            except Exception:
                pass

    return selected_chunks, selected_sources, len(unique_sources), top_score


_FOLLOWUP_ACTION_RE = re.compile(
    r"\b(say|söyle|soyle|göster|goster|yaz|anlat|listele|bak|bakalım|bakalim|bul|ver|açıkla|acikla|"
    r"peki|ya|bir\s+de|bide|şimdi|simdi|ayrıca|ayrica|peki\s+ya|what\s+about|how\s+about|tell\s+me)\b",
    re.IGNORECASE,
)


def _mentions_known_sports_entity(text: str) -> bool:
    norm = _norm_ascii(text)
    if any(pat.search(norm) for pat, _ in _TEAM_LEAGUE_HINTS):
        return True
    if any(pat.search(text) for pat, _, _ in _LEAGUE_MAP):
        return True
    return False


_CASUAL_SHORT_RE = re.compile(
    r"^\s*(?:tamam|ok|okay|evet|hayır|hayir|yok(?:\s+be)?|harika\w*|süper|super|güzel|guzel|mükemmel|mukemmel|"
    r"küstüm|kustum|güldüm|guldum|h+a+h+a+\w*|a+h+a+h+\w*|lol|lmao|valla|vallahi|haklısın|haklisin|doğru|dogru|"
    r"anladım|anladim|boşver|bosver|neyse|saçma|sacma|ilginç|ilginc|vay|oha|cidden|gerçekten|gercekten|iyi|"
    r"olur|olmaz|haydi|hadi|devam|bitti|yeter|dur|peki\s+tamam|eline\s+sağlık|adamsın|kralsın|canımsın)\s*[!.?]*\s*$",
    re.IGNORECASE,
)


def _is_direct_correction(query: str) -> bool:
    """Yalnızca kısa ve doğrudan düzeltme mesajlarında ('yanlış', 'güncel değil', 'tekrar bak') tetiklenir; övgü/sohbeti asla ezmez."""
    q = (query or "").strip()
    if not q or not CORRECTION_TRIGGERS.search(q):
        return False
    if SELF_OR_META_CHAT_RE.search(q) or CHAT_ONLY_PATTERNS.search(q):
        return False
    if re.search(
        r"\b(bazen|versen\s*de|versende|olsa\s*da|olsada|sev\w*|likel\w*|beğen\w*|begen\w*|"
        r"önemli\s+değil|onemli\s+degil|sorun\s+değil|sorun\s+degil|canın\s+sağ|sıkıntı\s+yok)\b",
        q,
        re.IGNORECASE,
    ):
        return False
    return len(q.split()) <= 5


def _carry_over_followup_intent(
    query: str,
    history: Optional[List[Dict[str, str]]],
    lang: str,
) -> Tuple[str, bool]:
    """Kısa devam mesajlarında ('fenerbahçeyi say', 'peki izmir?', 'premier lig?') yalnızca bir önceki bilgi sorusunun niyetini taşır."""
    q = (query or "").strip()
    if not q or not history or len(q.split()) > 6:
        return q, False

    if _CASUAL_SHORT_RE.match(q) or SELF_OR_META_CHAT_RE.search(q):
        return q, False

    # Zaten kendi açık tetikleyicisi varsa veya sohbet/kod/düzeltme/kelime-oyunu ise dokunma
    if (
        URL_PATTERN.search(q)
        or _is_direct_correction(q)
        or CODE_OR_CREATIVE_PATTERNS.search(q)
        or CHAT_ONLY_PATTERNS.search(q)
        or SPORTS_LINEUP_TRIGGERS.search(q)
        or SPORTS_STANDINGS_TRIGGERS.search(q)
        or SPORTS_SCORES_TRIGGERS.search(q)
        or WEATHER_TRIGGERS.search(q)
        or CURRENCY_TRIGGERS.search(q)
        or CRYPTO_GOLD_TRIGGERS.search(q)
        or EARTHQUAKE_TRIGGERS.search(q)
        or FACTUAL_TRIGGERS.search(q)
    ):
        return q, False

    # Aktif kelime oyunu sırasında tek kelimelere karışma
    recent_txt = " ".join((m.get("content") or "") for m in history[-4:])
    if re.search(r"(kelime\s+oyun|son\s+harf|kelime\s+türet|sıra\s+sende.*harf)", recent_txt, re.I):
        return q, False

    is_short_entity_followup = (
        _mentions_known_sports_entity(q)
        or bool(_FOLLOWUP_ACTION_RE.search(q))
        or q.endswith("?")
    )
    if not is_short_entity_followup:
        return q, False

    # Yalnızca HEMEN BİR ÖNCEKİ kullanıcı mesajı gerçek bilgi sorusuysa niyeti taşı (eski sohbetlere atlama!)
    prev_users = [m["content"] for m in history if m.get("role") == "user"]
    if not prev_users:
        return q, False
    pu = prev_users[-1]
    if SELF_OR_META_CHAT_RE.search(pu) or CHAT_ONLY_PATTERNS.search(pu) or _is_direct_correction(pu):
        return q, False
    if not (
        SPORTS_LINEUP_TRIGGERS.search(pu)
        or SPORTS_STANDINGS_TRIGGERS.search(pu)
        or SPORTS_SCORES_TRIGGERS.search(pu)
        or WEATHER_TRIGGERS.search(pu)
        or CURRENCY_TRIGGERS.search(pu)
        or CRYPTO_GOLD_TRIGGERS.search(pu)
        or EARTHQUAKE_TRIGGERS.search(pu)
        or should_use_rag(pu)
    ):
        return q, False
    prev_q = pu

    # 0) Aynı konuyu detaylandırma isteği ('biliyorsan anlat bakalım', 'detay ver', 'biraz daha anlat', 'açıkla', 'karakterleri kim')
    # -> yeni özne aramak yerine HEMEN ÖNCEKİ konuyu derinleştirerek canlı araştır!
    if re.search(
        r"^\s*(?:biliyorsan|madem\s+biliyorsun|hadi|tamam|peki|biraz\s+daha|daha\s+detaylı|detaylı)?\s*"
        r"(?:anlat|açıkla|acikla|özetle|ozetle|detay\s+ver|bahset|söyle|soyle|konusu\s+ne|karakterleri\s+kim|nasıl\s+yani|tell\s+me\s+more|explain)"
        r"(?:\s+bakalım|\s+bakalim|\s+o\s+zaman|\s+biraz|\s+lütfen)?\s*[?!.]*\s*$",
        q,
        re.IGNORECASE,
    ):
        prev_topic = _clean_query(prev_q, lang)
        if prev_topic and len(prev_topic) >= 2:
            return prev_topic, True

    entity_part = re.sub(
        r"\b(say|söyle|soyle|göster|goster|yaz|anlat|listele|bak|bakalım|bakalim|bul|ver|açıkla|acikla|"
        r"biliyorsan|madem|peki|ya|bir\s+de|bide|şimdi|simdi|ayrıca|ayrica|da|de)\b",
        " ",
        q,
        flags=re.IGNORECASE,
    )
    entity_part = re.sub(r"[?!.,;:]", " ", entity_part)
    entity_part = re.sub(r"\s+", " ", entity_part).strip()
    if len(entity_part) < 2:
        return q, False

    # 1) Önceki soru ilk 11 / son maç / golcüler idiyse -> yeni takım için aynısını sor!
    if SPORTS_LINEUP_TRIGGERS.search(prev_q):
        if re.search(r"\b(gol\w*|who\s+scored|scorers?)\b", prev_q, re.I) and not re.search(r"\b(ilk\s*11|kadro|lineup)\b", prev_q, re.I):
            return f"{entity_part} son maç golleri", True
        return f"{entity_part} son maç ilk 11", True

    # 2) Önceki soru puan durumu veya maç sonuçları idiyse
    if SPORTS_STANDINGS_TRIGGERS.search(prev_q):
        return f"{entity_part} puan durumu", True
    if SPORTS_SCORES_TRIGGERS.search(prev_q):
        return f"{entity_part} maç sonuçları", True

    # 3) Önceki soru hava durumu idiyse
    if WEATHER_TRIGGERS.search(prev_q):
        return f"{entity_part} hava durumu", True

    # 4) Önceki soru döviz / kripto / altın / deprem idiyse
    if CURRENCY_TRIGGERS.search(prev_q):
        return f"{entity_part} döviz kuru kaç TL", True
    if CRYPTO_GOLD_TRIGGERS.search(prev_q):
        return f"{entity_part} güncel fiyatı ne kadar", True
    if EARTHQUAKE_TRIGGERS.search(prev_q):
        return f"{entity_part} son depremler", True

    # 5) Genel bilgi sorusundan devam (ör. "Erciyes rektörü kim?" -> "odtüyü söyle" / "peki itü?")
    pred_hits = FACTUAL_TRIGGERS.findall(prev_q)
    if pred_hits:
        pred_tail = " ".join(pred_hits[:2]).strip()
        return f"{entity_part} {pred_tail}".strip(), True

    return q, False


def retrieve_context(
    query: str,
    history: Optional[List[Dict[str, str]]] = None,
    use_rag: bool = True,
    doc_text: str = "",
    doc_name: str = "",
    max_chars: int = 950,
    thinking_level: str = "medium",
) -> Tuple[str, List[Dict[str, str]], Dict[str, object]]:
    t0 = time.time()
    lang = detect_language(query)
    level = (thinking_level or "medium").lower().strip()
    if level == "low":
        max_chars = min(max_chars, 880)
        top_k_chunks = 2
    elif level == "high":
        max_chars = min(max_chars, 980)
        top_k_chunks = 3
    else:
        max_chars = min(max_chars, 950)
        top_k_chunks = 3
    tools_used: List[str] = []
    tool_chunks: List[str] = []
    sources: List[Dict[str, str]] = []
    skip_web_rag = False
    forced_rag = False
    override_web_query = ""

    # 0) Yüklenmiş PDF/TXT belgesi varsa öncelikle belgeden kanıt çek!
    if doc_text and doc_text.strip():
        doc_ctx = extract_document_context(doc_text, doc_name or "Belge", query, max_chars=min(1800, max(900, max_chars)))
        if doc_ctx:
            tools_used.append(f"Belge: {doc_name or 'PDF/TXT'}")
            tool_chunks.append(doc_ctx)
            skip_web_rag = True

    # 0.25) Kısa selamlaşma ve günlük ifadeler ("selam", "esselamün aleyküm", "nasılsın", "teşekkürler", "eyvallah") -> 0ms RAG bypass!
    if not skip_web_rag and is_fast_greeting(query):
        return (
            "",
            [],
            {
                "search_query": "",
                "tools_used": [],
                "scanned_count": 0,
                "selected_count": 0,
                "unique_domains": 0,
                "elapsed_s": 0.0,
                "fast_greeting": True,
            },
        )

    # 0.5) Çevrimdışı/anlık kesin araçlar (Canlı Tarih & Saat, Matematik Motoru, Harf/Kelime Oyunu) EN ÖNCE ham mesajda anında çalışır!
    direct_reply = ""
    exact_prefix = ""
    if not skip_web_rag:
        for local_res in (
            try_datetime_tool(query, lang),
            try_calculator_tool(query, lang, history=history),
            try_letter_and_wordgame_tool(query, history, lang),
        ):
            if isinstance(local_res, dict) and local_res:
                tools_used.append(local_res["tool"])
                tool_chunks.append(f"{local_res['title']}: {local_res['body']}")
                if local_res.get("direct_reply"):
                    if local_res.get("needs_llm_explain"):
                        exact_prefix = str(local_res["direct_reply"])
                    else:
                        direct_reply = str(local_res["direct_reply"])
                if local_res.get("standalone"):
                    skip_web_rag = True
                    break

    if skip_web_rag and tool_chunks:
        numbered = [f"[{i}] {c}" for i, c in enumerate(tool_chunks, start=1)]
        if exact_prefix:
            numbered.append(
                "[NOTE] The exact numeric result has already been shown to the user above. "
                "Do not repeat the long number; briefly explain only the mathematical reasoning requested."
                if lang == "en"
                else "[NOT] Kesin sayısal sonuç kullanıcıya yukarıda zaten eksiksiz verildi. "
                "Uzun sayıyı tekrar yazma; yalnızca kullanıcının istediği matematiksel açıklamayı kısa ve net anlat."
            )
        meta = {
            "search_query": query,
            "tools_used": tools_used,
            "scanned_count": len(tool_chunks),
            "selected_count": len(tool_chunks),
            "unique_domains": len(sources),
            "elapsed_s": round(time.time() - t0, 2),
            "direct_reply": direct_reply,
            "exact_prefix": exact_prefix,
        }
        return "\n\n".join(numbered), sources, meta

    # Tepki, itiraz, düzeltme ('hayır', 'yanlış', 'sağlamaz', 'eyvallah', 'kaç kaynaktan') veya meta-sohbet -> ASLA RAG/arama çalıştırma, doğal sohbet olarak modele gönder!
    if not skip_web_rag and _is_reaction_or_correction(query):
        return "", [], {"search_query": "", "tools_used": [], "scanned_count": 0, "selected_count": 0, "unique_domains": 0, "elapsed_s": 0.0}

    effective_query = query
    if history and not skip_web_rag:
        # Kısa devam mesajı ('fenerbahçeyi say', 'peki izmir?', 'premier lig?') -> önceki bilgi sorusunun niyetini taşı!
        effective_query, forced_rag = _carry_over_followup_intent(query, history, lang)

    # 1) Canlı ağ araçlarını yalnızca eşleşen niyet varsa çalıştır (günlük sohbette 0 thread / 0 ms yük!)
    if not skip_web_rag and use_rag:
        tool_tasks: List[Tuple[object, tuple]] = []
        if URL_PATTERN.search(effective_query):
            tool_tasks.append((try_url_reader_tool, (effective_query,)))
        if EARTHQUAKE_TRIGGERS.search(effective_query):
            tool_tasks.append((try_earthquake_tool, (effective_query, lang)))
        if CRYPTO_GOLD_TRIGGERS.search(effective_query):
            tool_tasks.append((try_crypto_gold_tool, (effective_query, lang)))
        if GENERAL_NEWS_ONLY.search(effective_query):
            tool_tasks.append((try_breaking_headlines_tool, (effective_query, lang)))
        if (
            SPORTS_LINEUP_TRIGGERS.search(effective_query)
            or SPORTS_STANDINGS_TRIGGERS.search(effective_query)
            or SPORTS_SCORES_TRIGGERS.search(effective_query)
        ):
            tool_tasks.append((try_sports_tool, (effective_query, lang, history)))
        if CURRENCY_TRIGGERS.search(effective_query):
            tool_tasks.append((try_currency_tool, (effective_query, lang)))
        if WEATHER_TRIGGERS.search(effective_query):
            tool_tasks.append((try_weather_tool, (effective_query, lang)))

        tool_results = []
        if len(tool_tasks) == 1:
            fn, args = tool_tasks[0]
            try:
                tool_results = [fn(*args)]
            except Exception:
                tool_results = []
        elif len(tool_tasks) > 1:
            tool_results = _run_pool_bounded(tool_tasks, timeout=5.5, max_workers=len(tool_tasks))

        for res in tool_results:
            if isinstance(res, dict) and res:
                tools_used.append(res["tool"])
                tool_chunks.append(f"{res['title']}: {res['body']}")
                if res.get("url"):
                    sources.append({"title": res["title"], "url": res["url"]})
                if res.get("override_web_query"):
                    override_web_query = str(res["override_web_query"])
                if res.get("direct_reply"):
                    if res.get("needs_llm_explain"):
                        exact_prefix = str(res["direct_reply"])
                    else:
                        direct_reply = str(res["direct_reply"])
                if res.get("standalone"):
                    skip_web_rag = True

    if skip_web_rag and tool_chunks:
        numbered = [f"[{i}] {c}" for i, c in enumerate(tool_chunks, start=1)]
        if exact_prefix:
            numbered.append(
                "[NOTE] The exact numeric result has already been shown to the user above. "
                "Do not repeat the long number; briefly explain only the mathematical reasoning requested."
                if lang == "en"
                else "[NOT] Kesin sayısal sonuç kullanıcıya yukarıda zaten eksiksiz verildi. "
                "Uzun sayıyı tekrar yazma; yalnızca kullanıcının istediği matematiksel açıklamayı kısa ve net anlat."
            )
        meta = {
            "search_query": effective_query,
            "tools_used": tools_used,
            "scanned_count": len(tool_chunks),
            "selected_count": len(tool_chunks),
            "unique_domains": len(sources),
            "elapsed_s": round(time.time() - t0, 2),
            "direct_reply": direct_reply,
            "exact_prefix": exact_prefix,
        }
        return "\n\n".join(numbered), sources, meta

    if not use_rag or (not forced_rag and not should_use_rag(effective_query) and not tool_chunks):
        return "", [], {"search_query": "", "tools_used": tools_used, "scanned_count": 0, "selected_count": 0, "unique_domains": 0, "elapsed_s": 0.0}

    # 2) Çoklu kaynak Web + Wikipedia Derin Araştırma
    search_q = override_web_query or expand_followup_query(effective_query, history, lang)
    sub_qs = split_subquestions(search_q)
    web_chunks: List[str] = []
    total_scanned = 0
    best_top_score = 0.0

    try:
        if len(sub_qs) == 2:
            sub_res = _run_pool_bounded(
                [
                    (_run_web_rag_for_query, (sub_qs[0], lang, 3, max_chars // 2)),
                    (_run_web_rag_for_query, (sub_qs[1], lang, 3, max_chars // 2)),
                ],
                timeout=7.5,
                max_workers=2,
            )
            for item in sub_res:
                if isinstance(item, tuple) and len(item) == 4:
                    chunks, srcs, sc_cnt, top_sc = item
                    web_chunks.extend(chunks)
                    sources.extend(srcs)
                    total_scanned += sc_cnt
                    best_top_score = max(best_top_score, top_sc)
        else:
            chunks, srcs, sc_cnt, top_sc = _run_web_rag_for_query(search_q, lang, top_k_chunks, max_chars)
            web_chunks.extend(chunks)
            sources.extend(srcs)
            total_scanned += sc_cnt
            best_top_score = top_sc

            # Yalnızca hiç kanıt çıkmadıysa ve bütçe müsaitse (<5.5 sn) karşı dil köprüsüne başvur
            if level != "low" and len(web_chunks) < 1 and (time.time() - t0) < 5.5:
                bridge_lang = "en" if lang == "tr" else "tr"
                br_chunks, br_srcs, br_cnt, _ = _run_web_rag_for_query(search_q, bridge_lang, 3, 950)
                if br_chunks:
                    tools_used.append("TR→EN Global Köprü" if lang == "tr" else "EN→TR Bridge")
                    web_chunks.extend(br_chunks)
                    sources.extend(br_srcs)
                    total_scanned += br_cnt
    except Exception as exc:
        _rag_log.warning("Web RAG güvenli yakalama (worker korunuyor): %s", str(exc)[:160])

    all_chunks = tool_chunks + web_chunks
    if not all_chunks:
        return "", [], {"search_query": search_q, "tools_used": tools_used, "scanned_count": total_scanned, "selected_count": 0, "unique_domains": 0, "elapsed_s": round(time.time() - t0, 2)}

    max_final = 3 if level != "low" else 2
    lbl = "Kaynak" if lang == "tr" else "Source"
    numbered: List[str] = []
    debug_site_stats: List[str] = []
    running_len = 0
    for i, c in enumerate(all_chunks[:max_final], start=1):
        if " || " in c:
            dom_part, body_part = c.split(" || ", 1)
            dom_clean = dom_part.strip()
            body_clean = body_part.strip()
            prefix = f"[{lbl} {i} - {dom_clean}]: "
        else:
            dom_clean = "arac"
            body_clean = c.strip()
            prefix = f"[{lbl} {i}]: "
        # Sert karakter bütçesi koruması (<= max_chars, en fazla 980 kar) — cümle/kelime sınırından temiz kes
        remain = max_chars - running_len - len(prefix) - (1 if numbered else 0)
        if remain < 90 and numbered:
            break
        if len(body_clean) > remain and remain >= 90:
            cut = body_clean[:remain].rstrip()
            dot = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
            if dot >= int(remain * 0.45):
                body_clean = cut[: dot + 1].rstrip()
            elif " " in cut:
                body_clean = cut.rsplit(" ", 1)[0].rstrip(",;:—–- ") + "."
            else:
                body_clean = cut
        line = f"{prefix}{body_clean}"
        numbered.append(line)
        running_len += len(line) + (1 if len(numbered) > 1 else 0)
        debug_site_stats.append(f"{dom_clean}({len(body_clean)})")
    dedup_sources: List[Dict[str, str]] = []
    seen_u = set()
    domains = set()
    used_engines: List[str] = []
    for s in sources:
        eng = str(s.get("engine") or "").strip()
        if eng and eng not in used_engines:
            used_engines.append(eng)
        nu = _normalize_url(s.get("url", ""))
        if nu and nu not in seen_u:
            seen_u.add(nu)
            dedup_sources.append({"title": str(s.get("title") or ""), "url": str(s.get("url") or "")})
            domains.add(_get_domain(s.get("url", "")))

    engine_summary = "/".join(used_engines) if used_engines else ("arac" if tool_chunks else "web")
    final_ctx = "\n".join(numbered)
    elapsed_s = round(time.time() - t0, 2)
    print(
        f"[RAG-DEBUG] q='{search_q[:55]}' | {elapsed_s:.2f}s | kaynak_motor={engine_summary} | tarandi={total_scanned + len(tool_chunks)} | secildi={len(numbered)} | toplam={len(final_ctx)} kar | siteler: {', '.join(debug_site_stats)}",
        flush=True,
    )
    meta = {
        "search_query": " | ".join(sub_qs),
        "tools_used": tools_used,
        "engines_used": used_engines,
        "scanned_count": total_scanned + len(tool_chunks),
        "selected_count": len(numbered),
        "unique_domains": len(domains),
        "elapsed_s": elapsed_s,
    }
    return final_ctx, dedup_sources, meta


# ===================== CEVAP TEMİZLİĞİ & PROMPT =====================

EMOJI_SPAM_RE = re.compile(r"(?:[\U0001F300-\U0001FAFF\u2600-\u27BF][\uFE0F\u200D]?){4,}")


def has_emoji_spam(text: str) -> bool:
    return bool(EMOJI_SPAM_RE.search(text or ""))


TURN_STOP_MARKERS = ("<start_of_turn>", "</start_of_turn>", "<end_of_turn>", "</end_of_turn>", "<eos>", "<bos>")


CITATION_PAREN_RE = re.compile(
    r"[ \t]*\([^)\n]{0,220}(?:kaynak|doğrula\w*|teyit\s+et\w*|resmi\s+web|web\s+sitesi|wikipedia|vikipedi|"
    r"exchangerate|open-meteo|kesin\s+matematik|source|verified|official\s+website|"
    r"kullanıcı\s+samimi|kullanıcı\s+resmi|bu\s+yanıt|bu\s+cevap|tonla\s+devam|üslupla\s+|"
    r"bir\s+emoji|emoji\s+ekle|oyunun\s+kurallarına|kurallara\s+sadık)[^)\n]*\)\.?",
    re.IGNORECASE,
)
CITATION_LINE_RE = re.compile(
    r"(?im)^[ \t]*(?:📚\s*)?(?:\*\*)?(?:kaynaklar?|source[s]?|doğrulama)(?:\*\*)?\s*:.*$"
    r"|^[ \t]*(?:bu\s+(?:bilgi\w*|veriler?|sonuç)|veriler?|sonuç)[^\n]{0,160}"
    r"(?:doğrula\w*|teyit\s+et\w*|resmi\s+web|web\s+sitesi|google\s+haritalar|arayabilirsiniz|alınmıştır|çekilmiştir|dayanmaktadır)\.?\s*$",
)

INLINE_CITATION_BRACKET_RE = re.compile(
    r"[ \t]*\[(?:(?:kaynak|source)\s*\d+(?:\s*[-–—:]\s*[^\]\n]{1,45})?|\d{1,2}(?:\s*[,–-]\s*\d{1,2})*)\]",
    re.IGNORECASE,
)

LABEL_PREFIX_RE = re.compile(
    r"(?im)^[ \t]*\*{0,2}(?:ek\s+bilgi|özet|ozet|kısa\s+özet|kisa\s+ozet|not|kısa\s+not|extra\s+info|summary)\s*:\*{0,2}[ \t]+",
)


FILLER_CLOSING_Q_RE = re.compile(
    r"(?:(?:\n+|[ \t]+)(?:"
    r"başka\s+(?:bir\s+)?(?:konuda|nelerde|nasıl|şey|sorun\w*|soru\w*|ne|merak)[^\n?!]{0,90}\??"
    r"|yardımcı\s+olabileceğim\s+başka[^\n?!]{0,90}\??"
    r"|(?:sana|size)\s+başka\s+nasıl[^\n?!]{0,90}\??"
    r"|(?:bunu\s+)?daha\s+fazla\s+(?:detaylandırmamı|bilgi|anlatmamı)[^\n?!]{0,80}\?"
    r"|istersen\s+[^\n?!]{0,110}\?"
    r"|ne\s+dersin\?"
    r"|ne\s+yapıyorsun(?:uz)?[^\n?!]{0,50}\?"
    r"|bugün\s+(?:ne\s+yapıyorsun(?:uz)?|nasıl\s+geç\w*)[^\n?!]{0,50}\?"
    r"|senin\s+için\s+yapabileceğim[^\n?!]{0,70}\?"
    r"|merak\s+ettiğin\s+(?:başka|bir\s+şey)[^\n?!]{0,70}\?"
    r"|(?:sizce|sence)\s+de\s+öyle\s+değil\s+mi\?"
    r"|peki,\s*senin\s+hakkında[^\n]{0,160}\?"
    r"|biraz\s+daha\s+muhabbet\s+edelim\s+mi[^\n]{0,140}\?"
    r"|hangi\s+(?:yeri|konuyu|takımı|yemeği)[^\n?!]{0,90}\?"
    r"|(?:is\s+there\s+anything\s+else|anything\s+(?:else\s+)?i\s+can\s+help|can\s+i\s+help\s+you\s+with\s+anything|"
    r"how\s+else\s+can\s+i\s+help|what\s+are\s+you\s+up\s+to|how(?:'s|\s+is)\s+your\s+day|would\s+you\s+like\s+(?:me\s+to|to\s+know)|"
    r"do\s+you\s+have\s+any\s+other\s+questions|what\s+do\s+you\s+think)[^\n?!]{0,90}\??"
    r")[\s\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]*)+$",
    re.IGNORECASE,
)


SIGNATURE_LINE_RE = re.compile(
    r"(?im)^[ \t]*(?:[-—–*•]\s*)?\*{0,2}YEK\s+AI\s*[-—–:|].*$"
    r"|^[ \t]*\*{0,2}(?:Bugünün\s+tarihi|Today\s+is|Date)\s*:.*$"
    r"|^[ \t]*\*{0,2}(?:Please\s+note|Important\s+note|Note|Disclaimer|Lütfen\s+unutma|Önemli\s+not)\s*:?.*$"
    r"|^[ \t]*\[(?:Reply\s+strictly|Yalnızca\s+doğal)[^\]]*\][ \t]*$",
)


ROBOTIC_OPENER_RE = re.compile(
    r"^(?:(?:harika\s+bir\s+soru|çok\s+güzel\s+bir\s+soru|elbette,?\s+size\s+bu\s+konuda\s+memnuniyetle\s+yardımcı\s+olabilirim|"
    r"tabii\s+ki,?\s+memnuniyetle\s+yardımcı\s+olurum|great\s+question|certainly,?\s+i'?d\s+be\s+happy\s+to\s+help(?:\s+you\s+with\s+that)?|"
    r"sure,?\s+i'?d\s+be\s+happy\s+to\s+help(?:\s+with\s+that)?)[!.]*\s+)+",
    re.IGNORECASE,
)


_ALLCAPS_PRESERVE_TERMS = (
    (r"\byek\s+a[ıi]\b", "YEK AI"),
    (r"\bturkish[- ]gemma[- ]?9b\b", "Turkish-Gemma-9B"),
    (r"\bgemma[- ]?9b\b", "Gemma-9B"),
    (r"\bgemma\b", "Gemma"),
    (r"\bqlora\b", "QLoRA"),
    (r"\bgguf\b", "GGUF"),
    (r"\bfastapi\b", "FastAPI"),
    (r"\bsqlite\b", "SQLite"),
    (r"\bdocker\b", "Docker"),
    (r"\btürkiye\b", "Türkiye"),
    (r"\b(ai|llm|api|rag|stt|tts|aws|ec2|sql|http|https|url|pdf|txt|html|css|cpu|gpu|ram|ts[iı]|trt|tl|usd|eur|gbp|tbmm|thkü|ytü|abd|ab|nato|nasa|uefa|fifa|tff)\b", None),
)


def is_runaway_allcaps(text: str) -> bool:
    """Kod bloğu dışında metnin tamamına yakını BÜYÜK HARF kilitlenmesine girdiyse True döner."""
    s = (text or "").strip()
    if not s or "```" in s:
        return False
    alphas = [ch for ch in s if ch.isalpha()]
    if len(alphas) < 14:
        return False
    upper_count = sum(1 for ch in alphas if ch.isupper())
    return (upper_count / len(alphas)) >= 0.85


def normalize_all_caps_text(text: str, lang: str = "tr") -> str:
    """Büyük harf kilitlenmesine giren model çıktısını Türkçe/İngilizce doğal cümle düzenine çevirir."""
    if not is_runaway_allcaps(text):
        return text
    if lang == "en":
        low = text.lower()
    else:
        low = text.replace("İ", "i").replace("I", "ı").lower()

    # Cümle ve satır başlarını büyük harf yap
    chars = list(low)
    cap_next = True
    for i, ch in enumerate(chars):
        if cap_next and ch.isalpha():
            if lang != "en" and ch == "i":
                chars[i] = "İ"
            elif lang != "en" and ch == "ı":
                chars[i] = "I"
            else:
                chars[i] = ch.upper()
            cap_next = False
        elif ch in ".!?\n":
            cap_next = True
    fixed = "".join(chars)

    # Kısaltma ve özel marka adlarını doğru büyük/küçük harfle geri koru
    for pat, repl in _ALLCAPS_PRESERVE_TERMS:
        if repl is not None:
            fixed = re.sub(pat, repl, fixed, flags=re.IGNORECASE)
        else:
            def _upper_acr(m: re.Match) -> str:
                tok = m.group(0)
                if tok.lower() in ("tsi", "tsı"):
                    return "TSİ"
                return tok.upper()
            fixed = re.sub(pat, _upper_acr, fixed, flags=re.IGNORECASE)
    return fixed


_NO_LEADING_CAP_RE = re.compile(r"^\s*(?:```|`|https?://|https?(?:\s|$)|www\.)", re.IGNORECASE)


def capitalize_leading_char(text: str, lang: str = "tr") -> str:
    """Yanıt küçük harfle başlıyorsa (kod bloğu veya URL hariç) Türkçe kurallara uygun (i->İ, ı->I) ilk harfi büyütür."""
    if not text or _NO_LEADING_CAP_RE.match(text):
        return text
    i = 0
    n = len(text)
    while i < n and text[i] in " \t\r\n":
        i += 1
    if i >= n:
        return text
    # Başta markdown ** veya * varsa ilk harfe ulaş
    j = i
    while j < n and text[j] in "*_":
        j += 1
    if j >= n:
        return text
    ch = text[j]
    if ch.isalpha() and ch.islower():
        if lang != "en" and ch == "i":
            up = "İ"
        elif lang != "en" and ch == "ı":
            up = "I"
        else:
            up = ch.upper()
        return text[:j] + up + text[j + 1 :]
    return text


def clean_model_reply(reply: str, lang: str = "tr") -> str:
    text = (reply or "").strip()
    text = re.sub(r"</?(?:think|dusunce|düşünce)>", "", text, flags=re.IGNORECASE).strip()
    for turn_m in TURN_STOP_MARKERS:
        idx = text.find(turn_m)
        if idx >= 0:
            text = text[:idx].strip()
    text = re.sub(r"</?(?:start|end)_of_turn>", "", text, flags=re.IGNORECASE).strip()
    for marker in STOP_STRINGS:
        # Yeni satırla başlayan tüm işaretçilerde '\n' koru ki cümle ortasındaki normal 'YEK AI' kelimesi asla kesilmesin!
        needle = marker if marker.startswith("\n") else marker.strip()
        idx = text.find(needle)
        if idx > 8:
            text = text[:idx].strip()
    m_em = EMOJI_SPAM_RE.search(text)
    if m_em:
        text = text[: m_em.start()].strip()
    # Yapay robotik giriş kalıbı varsa ve arkasında asıl cevap duruyorsa temizle
    stripped_open = ROBOTIC_OPENER_RE.sub("", text).strip()
    if len(stripped_open) >= 12:
        text = stripped_open
    # Mesajın herhangi bir yerindeki (parantez içi veya ayrı satır) kaynak / doğrulama / imza / [1] / [Kaynak 1] notlarını temizle
    text = CITATION_PAREN_RE.sub("", text)
    if "```" not in text:
        text = INLINE_CITATION_BRACKET_RE.sub("", text)
        text = LABEL_PREFIX_RE.sub("", text)
    text = CITATION_LINE_RE.sub("", text)
    text = SIGNATURE_LINE_RE.sub("", text)
    text = re.sub(
        r"\*{0,2}\[(?:KAYNAKLAR|BAĞLAM|BAGLAM|SOURCES)(?:\s*\|[^\]]*)?\]\*{0,2}\s*:?",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"(?im)^[ \t]*\*{0,2}\[EK\b[^\]]*\]\*{0,2}[ \t]*$", "", text)
    # Kod bloğu dışında ayrı bir satırda kendi başına duran parantez içi meta/iç-ses notlarını tamamen temizle
    if "```" not in text:
        text = re.sub(
            r"(?m)^[ \t]*\([^)\n]{5,360}\)\.?[ \t\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]*$",
            "",
            text,
        )
    # Yanıt sonunda tek başına kalmış boş ``` işaretini temizle
    if text.count("```") % 2 == 1 and text.rstrip().endswith("```"):
        text = text.rstrip()[:-3].rstrip()
    # Yanıt yeterince doluysa sonuna eklenen kalıp/alışkanlık takip sorularını temizle
    if len(text) > 35:
        stripped_q = FILLER_CLOSING_Q_RE.sub("", text).strip()
        if len(stripped_q) >= 18:
            text = stripped_q
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    text = re.sub(r"(?:\n+[ \t]*[-*_]{3,}[ \t]*)+$", "", text).strip()
    text = re.sub(r"(\n\s*\*\*\s*)+$", "", text).strip()
    text = normalize_all_caps_text(text, lang=lang)
    text = capitalize_leading_char(text, lang=lang)
    return text


_LONG_DIGIT_RUN_RE = re.compile(r"\d{32,}")


def _truncate_history_content(text: str, max_chars: int) -> str:
    """Geçmişteki uzun yanıtları/sayıları (ör. 869 basamaklı 400! veya uzun kod) CPU prefill'i şişirmeden 300-400 karakterle kırpar."""
    compact = _LONG_DIGIT_RUN_RE.sub(
        lambda m: f"{m.group(0)[:16]}... [uzun sayı kısaltıldı]",
        text,
    )
    if len(compact) <= max_chars:
        return compact
    suffix = "... [kısaltıldı]"
    cut = max(40, max_chars - len(suffix))
    clipped = compact[:cut].rstrip()
    if " " in clipped[cut // 2 :]:
        clipped = clipped.rsplit(" ", 1)[0].rstrip()
    return clipped + suffix


def sanitize_chat_messages(
    system_prompt: str,
    history: List[Dict[str, str]],
    max_messages: int = 8,
    max_prev_assistant_chars: int = 350,
    max_prev_msg_chars: int = 350,
) -> List[Dict[str, str]]:
    cleaned: List[Dict[str, str]] = []
    window = history[-max_messages:]
    last_idx = len(window) - 1
    prev_user_cap = max(120, int(max_prev_msg_chars))
    prev_asst_cap = max(120, min(int(max_prev_msg_chars), int(max_prev_assistant_chars)))
    for i, m in enumerate(window):
        role = m.get("role")
        content = (m.get("content") or "").strip()
        if role not in ("user", "assistant") or not content:
            continue
        if not cleaned and role != "user":
            continue
        # Eski asistan mesajlarından imza/dipnot sızıntılarını, büyük-harf kilitlenmesini ve küçük-harf başlangıcını temizle
        if role == "assistant":
            content = SIGNATURE_LINE_RE.sub("", content).strip()
            msg_lang = detect_language(content)
            if is_runaway_allcaps(content):
                content = normalize_all_caps_text(content, lang=msg_lang)
            content = capitalize_leading_char(content, lang=msg_lang)
            if not content:
                continue
        # Aktif son kullanıcı mesajı HARİÇ geçmişteki tüm user/assistant mesajlarını karakter sınırıyla kırp -> CPU prefill koruması!
        if i < last_idx:
            cap = prev_asst_cap if role == "assistant" else prev_user_cap
            content = _truncate_history_content(content, cap)
        if cleaned and cleaned[-1]["role"] == role:
            merged = cleaned[-1]["content"] + "\n" + content
            if i < last_idx:
                cap = prev_asst_cap if role == "assistant" else prev_user_cap
                merged = _truncate_history_content(merged, cap)
            cleaned[-1]["content"] = merged
        else:
            cleaned.append({"role": role, "content": content})
    return [{"role": "system", "content": system_prompt}] + cleaned


def build_gemma2_prompt(messages: List[Dict[str, str]], lang: str = "") -> str:
    """YTÜ COSMOS Turkish-Gemma-9b-v0.1 ile birebir uyumlu Gemma-2 chat şablonu (sıfır köşeli parantez meta-sızıntısı)."""
    parts = []
    for m in messages:
        role = m["role"]
        gemma_role = "model" if role == "assistant" else role
        content = m["content"].strip()
        parts.append(f"<start_of_turn>{gemma_role}\n{content}<end_of_turn>\n")
    parts.append("<start_of_turn>model\n")
    return "".join(parts)


MODE_INSTRUCTIONS_TR = {
    "normal": "",
    "academic": " Ciddi, nesnel ve akademik bir dil kullan.",
    "coder": " Kıdemli yazılım mühendisi gibi temiz kod ve kısa teknik açıklama ver.",
    "concise": " En fazla 2-3 cümlede kısa ve öz cevap ver.",
}

MODE_INSTRUCTIONS_EN = {
    "normal": "",
    "academic": " Use a formal, objective, academic tone.",
    "coder": " Provide clean, working code and brief technical explanations.",
    "concise": " Reply briefly in 2-3 sentences max.",
}


THINK_INSTRUCTIONS_TR = {
    "low": "",
    "medium": "",
    "high": (
        "\nCevabına <think> bloğu içinde başla; soruyu ve kanıtları en fazla 3 kısa maddede analiz et, "
        "</think> ile kapat ve net cevabını ver."
    ),
}

THINK_INSTRUCTIONS_EN = {
    "low": "",
    "medium": "",
    "high": (
        "\nBegin inside a <think> block with at most 3 brief analysis bullets, "
        "close with </think>, then give your clear final answer."
    ),
}


def build_system_prompt(
    lang: str,
    context: str = "",
    mode: str = "normal",
    thinking_level: str = "medium",
    concise: bool = False,
    has_context: bool = False,
) -> str:
    """%100 sabit çekirdek system prompt (sıfır dinamik tarih/ID/RAG) -> llama-server KV prompt cache'te maksimum isabet!"""
    level = (thinking_level or "medium").lower().strip()
    mode_hint = (MODE_INSTRUCTIONS_TR if lang == "tr" else MODE_INSTRUCTIONS_EN).get(mode, "")
    think_hint = (THINK_INSTRUCTIONS_TR if lang == "tr" else THINK_INSTRUCTIONS_EN).get(level, "")
    base = (
        "Adın YEK AI; adın sorulursa her zaman YEK AI de, asla \"adım Gemma 9B\" deme. "
        "Model/altyapı/özellik sorulursa yerel Gemma 9B ile canlı RAG (web/belge tarama) ve ses (STT/TTS) desteği kullandığını belirt (başka model önerilirse kibarca düzelt).\n"
        "- Kullanıcının dilinde (TR/EN) nazik, samimi, doğal 1–3 cümle yaz; büyük harfle başla, düzgün noktala. "
        "\"tamam.\", \"anladım.\", \"kabul ettim.\" gibi soğuk tek kelimelik cevaplar, azarlama, tümü büyük harf, [KAYNAKLAR] ve site adı kullanma.\n"
        "- Bilgi sorularında yalnızca sorulan konunun net doğrulanmış bilgisini özetle; ilgisiz adaşlardan bahsetme."
    )
    if mode_hint:
        base += f"\n- {mode_hint.strip()}"
    if think_hint:
        base += think_hint
    if context:
        base += f"\n\n[KAYNAKLAR]:\n{context}"
    return base
