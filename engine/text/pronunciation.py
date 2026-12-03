"""
engine/text/pronunciation.py - Dual-Layer Speak-vs-Show Span-ID & Pre-TTS Normalizer
Converts numbers, currency (₹500 Cr), percentages (45%), years (2026), and English/acronyms
(Supreme Court, CJI, NASA) into pure phonetic Devanagari for IndicF5 & ctc-forced-aligner,
while keeping compact Hinglish/numeric `show` spans intact and chunk-locked for subtitles.
"""
import re
from typing import Any, Dict, List, Tuple

from engine.text.devanagari import normalize_devanagari
from engine.text.humanizer import strip_inline_tags

# Complete authentic Hindi number words (0-99) so numbers never stumble in Hindi TTS
_HINDI_0_TO_99: Tuple[str, ...] = (
    "शून्य", "एक", "दो", "तीन", "चार", "पाँच", "छह", "सात", "आठ", "नौ",
    "दस", "ग्यारह", "बारह", "तेरह", "चौदह", "पंद्रह", "सोलह", "सत्रह", "अठारह", "उन्नीस",
    "बीस", "इक्कीस", "बाईस", "तेईस", "चौबीस", "पच्चीस", "छब्बीस", "सत्ताईस", "अट्ठाईस", "उनतीस",
    "तीस", "इकतीस", "बत्तीस", "तैंतीस", "चौंतीस", "पैंतीस", "छत्तीस", "सैंतीस", "अड़तीस", "उनतालीस",
    "चालीस", "इकतालीस", "बयालीस", "तैंतालीस", "चौवालीस", "पैंतालीस", "छियालीस", "सैंतालीस", "अड़तालीस", "उनचास",
    "पचास", "इक्यावन", "बावन", "तिरपन", "चौवन", "पचपन", "छप्पन", "सत्तावन", "अट्ठावन", "उनसठ",
    "साठ", "इकसठ", "बासठ", "तिरसठ", "चौंसठ", "पैंसठ", "छियासठ", "सड़सठ", "अड़सठ", "उनहत्तर",
    "सत्तर", "इकहत्तर", "बहत्तर", "तिहत्तर", "चौहत्तर", "पचहत्तर", "छिहत्तर", "सतहत्तर", "अठहत्तर", "उनासी",
    "अस्सी", "इक्यासी", "बयासी", "तिरासी", "चौरासी", "पचासी", "छियासी", "सत्तासी", "अट्ठासी", "नवासी",
    "नब्बे", "इक्यानवे", "बानवे", "तिरानवे", "चौरानवे", "पचानवे", "छियानवे", "सत्तानवे", "अट्ठानवे", "निन्यानवे",
)

ENGLISH_TO_DEVANAGARI: Dict[str, str] = {
    "supreme court": "सुप्रीम कोर्ट",
    "high court": "हाई कोर्ट",
    "supreme": "सुप्रीम",
    "court": "कोर्ट",
    "cji": "सी जे आई",
    "bjp": "बी जे पी",
    "congress": "कांग्रेस",
    "election commission": "इलेक्शन कमीशन",
    "evm": "ई वी एम",
    "rti": "आर टी आई",
    "fir": "एफ आई आर",
    "cbi": "सी बी आई",
    "ed": "ई डी",
    "pib": "पी आई बी",
    "nasa": "नासा",
    "isro": "इसरो",
    "ai": "ए आई",
    "gpu": "जी पी यू",
    "cpu": "सी पी यू",
    "gdp": "जी डी पी",
    "ceo": "सी ई ओ",
    "dna": "डी एन ए",
    "usa": "यू एस ए",
    "uk": "यू के",
    "un": "यू एन",
    "pm": "पी एम",
    "cm": "सी एम",
    "mp": "एम पी",
    "mla": "एम एल ए",
    "dr": "डॉक्टर",
    "mr": "मिस्टर",
    "scandal": "स्कैंडल",
    "protest": "प्रोटेस्ट",
    "report": "रिपोर्ट",
    "data": "डेटा",
    "system": "सिस्टम",
    "record": "रिकॉर्ड",
    "government": "गवर्नमेंट",
    "ministry": "मिनिस्ट्री",
    "parliament": "पार्लियामेंट",
    "election": "इलेक्शन",
    "commission": "कमीशन",
    "police": "पोलिस",
    "nvidia": "एनवीडिया",
    "youtube": "यूट्यूब",
    "google": "गूगल",
    "whatsapp": "व्हाट्सएप",
    "skype": "स्काइप",
    "twitter": "ट्विटर",
    "trai": "ट्राई",
    "dot": "डी ओ टी",
    "mha": "एम एच ए",
    "i4c": "आई फोर सी",
    "rbi": "आर बी आई",
    "cyber": "साइबर",
    "cybercrime": "साइबर क्राइम",
    "digital": "डिजिटल",
    "arrest": "अरेस्ट",
    "digital arrest": "डिजिटल अरेस्ट",
    "cloning": "क्लोनिंग",
    "voice": "वॉइस",
    "scam": "स्कैम",
    "narcotics": "नारकोटिक्स",
    "customs": "कस्टम्स",
    "money": "मनी",
    "laundering": "लॉन्ड्रिंग",
    "video": "वीडियो",
    "call": "कॉल",
    "ludhiana": "लुधियाना",
    "livelaw": "लाइवलॉ",
    "bar": "बार",
    "bench": "बेंच",
    "aadhaar": "आधार",
    "oswal": "ओसवाल",
    "vardhman": "वर्धमान",
    "mcafee": "मैकएफ़ी",
    "sanchar": "संचार",
    "saathi": "साथी",
    "chakshu": "चक्षु",
    "escrow": "एस्क्रो",
    "deepfake": "डीपफेक",
    "instagram": "इंस्टाग्राम",
    "reel": "रील",
    "reels": "रील्स",
    "isolation": "आइसोलेशन",
    "authority": "अथॉरिटी",
    "urgency": "अर्जेंसी",
    "codeword": "कोडवर्ड",
    "golden": "गोल्डन",
    "hour": "आवर",
    "mule": "म्यूल",
    "account": "अकाउंट",
    "accounts": "अकाउंट्स",
    "mulehunter": "म्यूल हंटर",
    "interpol": "इंटरपोल",
    "dacoity": "डकैती",
    "memo": "मेमो",
    "leaked": "लीक",
    "voip": "वी ओ आई पी",
    "cfcfrms": "सी एफ सी एफ आर एम एस",
    "cybercrime.gov.in": "साइबरक्राइम डॉट गव डॉट इन",
    "bnss": "बी एन एस एस",
    "rtgs": "आर टी जी एस",
    "upi": "यू पी आई",
    "otp": "ओ टी पी",
    "kyc": "के वाई सी",
    "apk": "ए पी के",
    "ips": "आई पी एस",
    "fd": "एफ डी",
    "sim": "सिम",
    "safe": "सेफ",
    "secret": "सीक्रेट",
    "family": "फ़ैमिली",
    "check": "चेक",
    "rule": "रूल",
    "portal": "पोर्टल",
    "card": "कार्ड",
    "gov": "गव",
    "in": "इन",
    "i4c": "आई फोर सी",
    "fedex": "फ़ेडएक्स",
    "dhl": "डी एच एल",
    "sp": "एस पी",
    "surveillance": "सर्वेलेंस",
    "imposter": "इम्पोस्टर",
    "impersonation": "इम्पर्सोनेशन",
    "smart": "स्मार्ट",
    "lock": "लॉक",
    "phone": "फ़ोन",
    "transfer": "ट्रांसफर",
    "verification": "वेरिफ़िकेशन",
    "shield": "शील्ड",
    "checklist": "चेकलिस्ट",
    "red": "रेड",
    "flag": "फ़्लैग",
    "panic": "पैनिक",
    "trap": "ट्रैप",
    "click": "क्लिक",
    "link": "लिंक",
    "app": "ऐप",
    "apps": "ऐप्स",
    "pdf": "पी डी एफ",
    "pan": "पैन",
    "id": "आई डी",
    "shorts": "शॉर्ट्स",
    "media": "मीडिया",
    "viral": "वायरल",
    "breaking": "ब्रेकिंग",
    "news": "न्यूज़",
    "live": "लाइव",
    "cr": "करोड़",
    "crore": "करोड़",
    "lakh": "लाख",
    "lac": "लाख",
    "million": "मिलियन",
    "billion": "बिलियन",
    # English month names & abbreviations (case-insensitive via lookup)
    "jan": "जनवरी",
    "january": "जनवरी",
    "feb": "फरवरी",
    "fev": "फरवरी",
    "february": "फरवरी",
    "mar": "मार्च",
    "march": "मार्च",
    "apr": "अप्रैल",
    "april": "अप्रैल",
    "may": "मई",
    "jun": "जून",
    "june": "जून",
    "jul": "जुलाई",
    "july": "जुलाई",
    "aug": "अगस्त",
    "august": "अगस्त",
    "sep": "सितंबर",
    "sept": "सितंबर",
    "september": "सितंबर",
    "oct": "अक्टूबर",
    "october": "अक्टूबर",
    "nov": "नवंबर",
    "november": "नवंबर",
    "dec": "दिसंबर",
    "december": "दिसंबर",
}

_LETTER_PHONETICS = {
    "A": "ए", "B": "बी", "C": "सी", "D": "डी", "E": "ई", "F": "एफ", "G": "जी",
    "H": "एच", "I": "आई", "J": "जे", "K": "के", "L": "एल", "M": "एम", "N": "एन",
    "O": "ओ", "P": "पी", "Q": "क्यू", "R": "आर", "S": "एस", "T": "टी", "U": "यू",
    "V": "वी", "W": "डब्ल्यू", "X": "एक्स", "Y": "वाई", "Z": "ज़ेड",
}

_DIGRAPH_MAP = (
    ("tion", "शन"), ("sion", "ज़न"), ("sh", "श"), ("ch", "च"), ("th", "थ"),
    ("ph", "फ"), ("oo", "ऊ"), ("ee", "ई"), ("ea", "ई"), ("ai", "ऐ"),
    ("ay", "ए"), ("ow", "ओ"), ("ou", "आउ"), ("ng", "ंग"), ("ck", "क"),
)
_CHAR_MAP = {
    "a": "अ", "b": "ब", "c": "क", "d": "ड", "e": "ए", "f": "फ", "g": "ग",
    "h": "ह", "i": "इ", "j": "ज", "k": "क", "l": "ल", "m": "म", "n": "न",
    "o": "ओ", "p": "प", "q": "क", "r": "र", "s": "स", "t": "ट", "u": "उ",
    "v": "व", "w": "व", "x": "क्स", "y": "य", "z": "ज़",
}


def integer_to_hindi_words(n: int, as_year: bool = False) -> str:
    """Convert non-negative integers (up to crores/arabs) into natural spoken Hindi words."""
    if n < 0:
        return "माइनस " + integer_to_hindi_words(abs(n))
    if n < 100:
        return _HINDI_0_TO_99[n]

    # Spoken Indian year format (1947 -> उन्नीस सौ सैंतालीस; 2000-2099 -> दो हज़ार ...)
    if as_year and 1100 <= n <= 1999:
        hundreds = n // 100
        rem = n % 100
        res = f"{_HINDI_0_TO_99[hundreds]} सौ"
        if rem:
            res += f" {_HINDI_0_TO_99[rem]}"
        return res

    parts: List[str] = []
    if n >= 100_000_00:  # >= 1 Crore
        crores = n // 10_000_000
        parts.append(f"{integer_to_hindi_words(crores)} करोड़")
        n %= 10_000_000
    if n >= 100_000:  # Lakh
        lakhs = n // 100_000
        parts.append(f"{integer_to_hindi_words(lakhs)} लाख")
        n %= 100_000
    if n >= 1000:  # Thousand
        thousands = n // 1000
        parts.append(f"{integer_to_hindi_words(thousands)} हज़ार")
        n %= 1000
    if n >= 100:
        hundreds = n // 100
        parts.append(f"{_HINDI_0_TO_99[hundreds]} सौ")
        n %= 100
    if n > 0:
        parts.append(_HINDI_0_TO_99[n])
    return " ".join(parts)


def number_str_to_hindi(num_str: str, is_year: bool = False, allow_year_heuristic: bool = True) -> str:
    """Convert numeric strings including commas and decimals (18.5 -> अठारह दशमलव पाँच)."""
    cleaned = num_str.replace(",", "").strip()
    if "." in cleaned:
        int_part, dec_part = cleaned.split(".", 1)
        left = integer_to_hindi_words(int(int_part or 0))
        right = " ".join(_HINDI_0_TO_99[int(d)] for d in dec_part if d.isdigit())
        return f"{left} दशमलव {right}".strip() if right else left
    val = int(cleaned or 0)
    likely_year = is_year or (allow_year_heuristic and 1800 <= val <= 2099 and "," not in num_str)
    return integer_to_hindi_words(val, as_year=likely_year)


def english_word_to_devanagari(word: str, fallback_transliterate: bool = True) -> str:
    """Convert any English word or acronym into speakable Devanagari (optionally preserving unknown words)."""
    clean = re.sub(r"[^A-Za-z]", "", word)
    if not clean:
        return word
    low = clean.lower()
    if low in ENGLISH_TO_DEVANAGARI:
        return ENGLISH_TO_DEVANAGARI[low]
    if clean.isupper() and 2 <= len(clean) <= 5:
        return " ".join(_LETTER_PHONETICS.get(ch, ch) for ch in clean)
    if not fallback_transliterate:
        return word

    # Lightweight phonetic syllable transliteration fallback (for CTC forced aligner only)
    out: List[str] = []
    i = 0
    while i < len(low):
        matched = False
        for dg, dv in _DIGRAPH_MAP:
            if low.startswith(dg, i):
                out.append(dv)
                i += len(dg)
                matched = True
                break
        if not matched:
            out.append(_CHAR_MAP.get(low[i], low[i]))
            i += 1
    return "".join(out)


_MONTH_MAP: Dict[str, str] = {
    "jan": "जनवरी", "january": "जनवरी",
    "feb": "फरवरी", "fev": "फरवरी", "february": "फरवरी",
    "mar": "मार्च", "march": "मार्च",
    "apr": "अप्रैल", "april": "अप्रैल",
    "may": "मई",
    "jun": "जून", "june": "जून",
    "jul": "जुलाई", "july": "जुलाई",
    "aug": "अगस्त", "august": "अगस्त",
    "sep": "सितंबर", "sept": "सितंबर", "september": "सितंबर",
    "oct": "अक्टूबर", "october": "अक्टूबर",
    "nov": "नवंबर", "november": "नवंबर",
    "dec": "दिसंबर", "december": "दिसंबर",
}

_HELPLINE_CONTEXT_RE = re.compile(
    r"\b(?:helpline|cyber|cybercrime|call|dial|number|toll[\s-]*free|emergency)\b|हेल्पलाइन|साइबर|कॉल|डायल|नंबर|टोल",
    flags=re.IGNORECASE,
)

_COUNT_NOUN_AFTER_RE = re.compile(
    r"^\s*(?:लोग|लोगों|आदमी|व्यक्ति|महिलाएं|महिलाओं|बच्चे|बच्चों|छात्र|छात्रों|कर्मचारी|कर्मचारियों|"
    r"किसान|किसानों|सैनिक|सैनिकों|मरीज|मरीजों|करोड़|लाख|हज़ार|हजार|रुपये|रुपए|रुपया|डॉलर|"
    r"वोट|मतदाता|मतदाताओं|सीट|सीटें|सीटों|किलो|किलोमीटर|मीटर|ग्राम|लीटर|टन|एकड़|प्रतिशत|"
    r"साल|सालों|वर्ष|वर्षों|महीने|महीनों|दिन|दिनों|घंटे|घंटों|बार|मामले|मामलों|केस|शिकायतें|शिकायतों|"
    r"परिवार|परिवारों|गांव|गाँव|गाँवों|शहर|शहरों|जिले|राज्यों|देशों|कंपनियां|कंपनियों|खाते|खातों|सदस्य|सदस्यों|"
    r"people|persons|men|women|students|workers|employees|farmers|soldiers|patients|cases|complaints|"
    r"rupees|dollars|votes|voters|seats|years|months|days|hours|times|percent|crore|lakh|thousand|"
    r"kg|km|meters|liters|tons|acres|families|villages|cities|states|countries|companies|accounts|members)\b",
    flags=re.IGNORECASE,
)

_MONTH_PATTERN = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Fev|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sep(?:t|tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"

# Multi-word & special patterns grouped as single non-breakable display spans
_GROUP_TOKEN_RE = re.compile(
    rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH_PATTERN}\.?,?\s+\d{{4}}\b"
    rf"|\b{_MONTH_PATTERN}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}\b"
    r"|(?:₹|Rs\.?\s*)?\d[\d,]*(?:\.\d+)?\s*(?:Cr|Crore|Lakh|Lac|करोड़|लाख)\b"
    r"|\d[\d,]*(?:\.\d+)?%"
    r"|(?:₹|Rs\.?\s*)\d[\d,]*(?:\.\d+)?"
    r"|\b(?:Supreme\s+Court|High\s+Court|Election\s+Commission|Social\s+Media|Sanchar\s+Saathi|Digital\s+Arrest|Golden\s+Hour|Bar\s+and\s+Bench)\b"
    r"|\bI4C\b|\bS\.P\."
    r"|\+\d{1,4}\b"
    r"|\b\d[\d,]*(?:\.\d+)?\b"
    r"|\b[A-Za-z][A-Za-z.]*\b",
    flags=re.IGNORECASE,
)


def _convert_grouped_token_to_speak(
    token: str,
    fallback_transliterate: bool = True,
    context_before: str = "",
    context_after: str = "",
) -> str:
    """Turn one grouped display token (e.g. '21 Feb 2026', '₹500 Cr', '45%', '2026') into spoken Devanagari."""
    t = token.strip()
    low = t.lower()

    if low in ENGLISH_TO_DEVANAGARI:
        return ENGLISH_TO_DEVANAGARI[low]

    # Full date expressions: "21 Feb 2026", "21 FEV 2026", "21st Feb, 2026"
    m_dmy = re.fullmatch(
        r"(?P<day>\d{1,2})(?:st|nd|rd|th)?\s+(?P<mon>[A-Za-z]+)\.?,?\s+(?P<yr>\d{4})",
        t,
    )
    if m_dmy and m_dmy.group("mon").lower() in _MONTH_MAP:
        day_hi = number_str_to_hindi(m_dmy.group("day"), is_year=False, allow_year_heuristic=False)
        mon_hi = _MONTH_MAP[m_dmy.group("mon").lower()]
        yr_hi = number_str_to_hindi(m_dmy.group("yr"), is_year=True)
        return f"{day_hi} {mon_hi} {yr_hi}"

    m_mdy = re.fullmatch(
        r"(?P<mon>[A-Za-z]+)\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?,?\s+(?P<yr>\d{4})",
        t,
    )
    if m_mdy and m_mdy.group("mon").lower() in _MONTH_MAP:
        mon_hi = _MONTH_MAP[m_mdy.group("mon").lower()]
        day_hi = number_str_to_hindi(m_mdy.group("day"), is_year=False, allow_year_heuristic=False)
        yr_hi = number_str_to_hindi(m_mdy.group("yr"), is_year=True)
        return f"{mon_hi} {day_hi} {yr_hi}"

    # Currency + Cr/Lakh (e.g. "₹500 Cr", "500 करोड़")
    m_cur = re.match(
        r"^(?P<sym>₹|Rs\.?\s*)?(?P<num>\d[\d,]*(?:\.\d+)?)\s*(?P<unit>Cr|Crore|Lakh|Lac|करोड़|लाख)$",
        t,
        flags=re.IGNORECASE,
    )
    if m_cur:
        num_words = number_str_to_hindi(m_cur.group("num"), is_year=False)
        unit_low = m_cur.group("unit").lower()
        unit_hi = "करोड़" if unit_low in ("cr", "crore", "करोड़") else "लाख"
        suffix = " रुपये" if m_cur.group("sym") else ""
        return f"{num_words} {unit_hi}{suffix}".strip()

    # Percentage (e.g. "45%", "18.5%")
    m_pct = re.match(r"^(\d[\d,]*(?:\.\d+)?)%$", t)
    if m_pct:
        return f"{number_str_to_hindi(m_pct.group(1), is_year=False)} परसेंट"

    # Plain ₹ amount ("₹500")
    m_rs = re.match(r"^(?:₹|Rs\.?\s*)(\d[\d,]*(?:\.\d+)?)$", t, flags=re.IGNORECASE)
    if m_rs:
        return f"{number_str_to_hindi(m_rs.group(1), is_year=False)} रुपये"

    # Multi-word English entities
    if " " in t:
        return " ".join(english_word_to_devanagari(p, fallback_transliterate=fallback_transliterate) for p in t.split())

    # International dial code (+92, +88, +1)
    if t.startswith("+") and t[1:].isdigit():
        return f"प्लस {number_str_to_hindi(t[1:], is_year=False)}"

    # Plain digits / year (only pronounce 1930 as उन्नीस तीस near helpline/cyber/call/dial context)
    if re.fullmatch(r"\d[\d,]*(?:\.\d+)?", t):
        if t == "1930" and _HELPLINE_CONTEXT_RE.search(f"{context_before} {context_after}"):
            return "उन्नीस तीस"
        has_count_noun_after = bool(context_after and _COUNT_NOUN_AFTER_RE.match(context_after))
        return number_str_to_hindi(t, is_year=False, allow_year_heuristic=(not has_count_noun_after))

    # Plain English word / acronym (or Dr.)
    return english_word_to_devanagari(t, fallback_transliterate=fallback_transliterate)


def _convert_text_with_context(text: str, fallback_transliterate: bool) -> str:
    out_parts: List[str] = []
    pos = 0
    for m in _GROUP_TOKEN_RE.finditer(text):
        out_parts.append(text[pos:m.start()])
        ctx_before = text[max(0, m.start() - 50):m.start()]
        ctx_after = text[m.end():min(len(text), m.end() + 50)]
        out_parts.append(
            _convert_grouped_token_to_speak(
                m.group(0),
                fallback_transliterate=fallback_transliterate,
                context_before=ctx_before,
                context_after=ctx_after,
            )
        )
        pos = m.end()
    out_parts.append(text[pos:])
    return "".join(out_parts)


def to_tts_tagged_text(tagged_text: str, preserve_unknown: bool = True) -> str:
    """Normalize text for TTS while keeping [pause:Xs] and [emotion]...[/emotion] markup intact.

    When preserve_unknown=True (default for neural multilingual TTS like Sarvam Bulbul v3),
    unknown English words stay natural English instead of broken letter-by-letter transliteration.
    """
    if not tagged_text:
        return ""
    tag_re = re.compile(r"(\[/?[a-zA-Z0-9_:.]+\])")
    parts = tag_re.split(tagged_text)
    out: List[str] = []
    for part in parts:
        if not part:
            continue
        if tag_re.fullmatch(part):
            out.append(part)
        else:
            converted = _convert_text_with_context(part, fallback_transliterate=(not preserve_unknown))
            out.append(normalize_devanagari(converted))
    return re.sub(r"\s+", " ", " ".join(out)).replace(" [/", "[/").strip()


def build_speak_show_alignment_spec(tagged_text: str) -> Dict[str, Any]:
    """Build synchronized Dual-Layer metadata:

    - tts_tagged_text: Devanagari text with inline [pause]/[emotion] tags for expressive TTS
    - speak_words: Ordered list of bare Devanagari words fed to ctc-forced-aligner (mms-300m)
    - display_spans: List of {span_id, show, speak_words, speak_start_idx, speak_end_idx}
      ensuring compound spans like '₹500 Cr' or 'Supreme Court' never split across subtitle lines.
    """
    tts_tagged = to_tts_tagged_text(tagged_text)
    plain_display = strip_inline_tags(tagged_text)

    # Walk plain_display preserving grouped spans as single units, splitting rest on whitespace
    raw_units: List[str] = []
    cursor = 0
    for m in _GROUP_TOKEN_RE.finditer(plain_display):
        if m.start() > cursor:
            between = plain_display[cursor:m.start()].strip()
            if between:
                raw_units.extend(tok for tok in between.split(" ") if tok)
        raw_units.append(m.group(0).strip())
        cursor = m.end()
    if cursor < len(plain_display):
        tail = plain_display[cursor:].strip()
        if tail:
            raw_units.extend(tok for tok in tail.split(" ") if tok)

    # Merge any trailing punctuation orphaned onto a previous grouped unit (e.g., '2026' + '।')
    merged_units: List[str] = []
    for u in raw_units:
        if merged_units and re.fullmatch(r"[।,.?!;:\"'”’)\]]+", u):
            merged_units[-1] = merged_units[-1] + u
        else:
            merged_units.append(u)

    speak_words: List[str] = []
    display_spans: List[Dict[str, Any]] = []

    for idx, show_unit in enumerate(merged_units):
        # Strip trailing punctuation when deriving alignable speak words
        core_for_speak = re.sub(r"[।,.?!;:\"'“”‘’()]+", "", show_unit).strip()
        if not core_for_speak:
            continue
        ctx_before = " ".join(merged_units[max(0, idx - 4):idx])
        ctx_after = " ".join(merged_units[idx + 1:min(len(merged_units), idx + 5)])
        if _GROUP_TOKEN_RE.fullmatch(core_for_speak):
            spoken_phrase = _convert_grouped_token_to_speak(
                core_for_speak,
                context_before=ctx_before,
                context_after=ctx_after,
            )
        else:
            spoken_phrase = _convert_text_with_context(core_for_speak, fallback_transliterate=True)
        spoken_phrase = normalize_devanagari(spoken_phrase)
        w_list = [w for w in spoken_phrase.split(" ") if w]
        if not w_list:
            continue

        start_idx = len(speak_words)
        speak_words.extend(w_list)
        end_idx = len(speak_words) - 1

        display_spans.append({
            "span_id": f"span_{len(display_spans) + 1}",
            "show": normalize_devanagari(show_unit),
            "speak_words": w_list,
            "speak_start_idx": start_idx,
            "speak_end_idx": end_idx,
        })

    return {
        "tts_tagged_text": tts_tagged,
        "plain_speak_text": " ".join(speak_words),
        "speak_words": speak_words,
        "display_spans": display_spans,
    }
