"""
engine/config.py - Centralized configuration, validation, and profile management
"""
import os
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

MAX_DURATION_SECONDS = 1500  # 25 minutes max runtime
MIN_DURATION_SECONDS = 10

SUPPORTED_STYLES: Tuple[str, ...] = (
    "Auto",
    "Documentary",
    "2D Animation",
    "Vox Explainer",
    "Historical",
    "Scientific",
    "Biographical",
)


def infer_primary_style_for_topic(topic: str, resolution: str = "1080p") -> str:
    """Infer the best primary documentary tone from topic keywords & aspect ratio."""
    low = (topic or "").lower()
    if any(k in low for k in (
        "constitution", "article", "history", "historical", "war", "ancient",
        "empire", "king", "independence", "1947", "1950", "delimitation", "इतिहास",
        "संविधान", "अनुच्छेद", "साम्राज्य", "युद्ध", "आजादी",
    )):
        return "Historical"
    if any(k in low for k in (
        "science", "scientific", "space", "nasa", "isro", "quantum", "physics",
        "biology", "rocket", "planet", "black hole", "विज्ञान", "अंतरिक्ष",
    )):
        return "Scientific"
    if any(k in low for k in (
        "biography", "biographical", "life story", "founder", "ambedkar",
        "gandhi", "bose", "kalam", "जीवनी", "कहानी",
    )):
        return "Biographical"
    if resolution == "shorts" or any(k in low for k in (
        "scam", "fraud", "upi", "cyber", "budget", "bill", "tax", "explained",
        "how ", "why ", "क्यों", "कैसे", "बिल", "घोटाला", "नुकसान", "फायदे",
    )):
        return "Vox Explainer"
    return "Documentary"

SUPPORTED_SUBTITLE_STYLES: Tuple[str, ...] = (
    "auto",
    "karaoke_word_highlight",
    "cinematic_clean_box",
    "bold_impact_pop",
    "yellow_documentary_classic",
    "minimal_lower_third",
    "ass_karaoke",
    "glow_karaoke",
    "pill_box",
    "srt_classic",
)

SUPPORTED_VOICE_ENGINES: Tuple[str, ...] = (
    "auto",
    "voicestudio",
    "fish",
    "sarvam",
    "cartesia",
    "elevenlabs",
    "indicf5",
    "indic_parler",
    "qwen3_tts",
    "omnivoice",
    "piper",
    "edge",
)

SUPPORTED_LLM_MODES: Tuple[str, ...] = (
    "auto",
    "openai",
    "apinex",
    "github_models",
    "local_gemma3",
    "gemini",
    "groq",
    "cerebras",
    "deterministic",
)


@dataclass
class ResolutionProfile:
    name: str
    width: int
    height: int
    video_bitrate: str
    crf: int
    fps: int = 25


PROFILES: Dict[str, ResolutionProfile] = {
    "1080p": ResolutionProfile(name="1080p", width=1920, height=1080, video_bitrate="6M", crf=22, fps=25),
    "4k": ResolutionProfile(name="4k", width=3840, height=2160, video_bitrate="20M", crf=20, fps=25),
    "720p": ResolutionProfile(name="720p", width=1280, height=720, video_bitrate="3M", crf=24, fps=25),
    "shorts": ResolutionProfile(name="shorts", width=1080, height=1920, video_bitrate="6M", crf=22, fps=25),
}


def load_dotenv_file(env_path: str = ".env") -> int:
    """Load key=value pairs from local .env without overwriting existing OS environment vars."""
    if not os.path.exists(env_path):
        return 0
    loaded = 0
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
                    loaded += 1
    except OSError:
        return loaded
    return loaded

VOICE_CONFIGS: Dict[str, Dict[str, Any]] = {
    "en": {
        "primary": "en-US-ChristopherNeural",
        "secondary": "en-US-EricNeural",
        "female": "en-US-AriaNeural",
        "words_per_minute": 140,
        "piper_model": "en_US-lessac-medium",
        "piper_onnx_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx",
        "piper_json_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx.json",
    },
    "hi": {
        "primary": "hi-IN-MadhurNeural",
        "secondary": "hi-IN-SwaraNeural",
        "female": "hi-IN-SwaraNeural",
        "words_per_minute": 165,
        "piper_model": "hi_IN-rohan-medium",
        "piper_onnx_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/hi/hi_IN/rohan/medium/hi_IN-rohan-medium.onnx",
        "piper_json_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/hi/hi_IN/rohan/medium/hi_IN-rohan-medium.onnx.json",
    },
}


@dataclass
class PipelineConfig:
    topic: str
    style: str = "Documentary"
    duration: int = 60
    language: str = "en"
    resolution: str = "1080p"
    output_path: str = "output/documentary.mp4"
    work_dir: str = ".workspace"
    enable_qc: bool = True
    burn_subtitles: bool = True
    subtitle_style: str = "ass_karaoke"
    voice_engine: str = "auto"
    storyboard_file: Optional[str] = None

    # v3.0 / v4.0 Modular, Human-Voice & Python-to-Video Studio parameters
    llm_mode: str = "auto"
    script_only: bool = False
    external_voice_audio: Optional[str] = None
    enable_xfade: bool = True
    voice_bank_dir: Optional[str] = None
    voice_ref_file: Optional[str] = None
    voice_ref_text: Optional[str] = None
    elevenlabs_voice_id: Optional[str] = None
    bgm_bank_dir: Optional[str] = None
    enable_ai_video: bool = True
    preview_only: bool = False
    generate_thumbnail: bool = True
    thumbnail_path: Optional[str] = None

    # API Keys & Tokens loaded safely from environment (all optional)
    openai_api_keys: Optional[str] = field(default=None)
    openai_base_url: str = "https://api.openai.com/v1"
    apinex_api_keys: Optional[str] = field(default=None)
    apinex_base_url: str = "https://apinex.bond/v1"
    github_token: Optional[str] = field(default=None)
    pexels_api_key: Optional[str] = field(default=None)
    pixabay_api_key: Optional[str] = field(default=None)
    nasa_api_key: Optional[str] = field(default=None)
    gemini_api_key: Optional[str] = field(default=None)
    groq_api_key: Optional[str] = field(default=None)
    cerebras_api_keys: Optional[str] = field(default=None)
    hf_token: Optional[str] = field(default=None)
    sarvam_api_key: Optional[str] = field(default=None)
    sarvam_speaker: Optional[str] = field(default=None)
    fish_api_key: Optional[str] = field(default=None)
    fish_reference_id: Optional[str] = field(default=None)
    cartesia_api_key: Optional[str] = field(default=None)
    cartesia_voice_id: Optional[str] = field(default=None)
    elevenlabs_api_key: Optional[str] = field(default=None)
    voicestudio_api_url: Optional[str] = field(default=None)
    omnivoice_device: str = "auto"  # "auto", "cuda", "mps", "cpu"
    omnivoice_dtype: str = "auto"   # "auto" → float16 on GPU, float32 on CPU
    auto_cleanup: bool = True
    telegram_bot_token: Optional[str] = field(default=None)
    telegram_chat_ids: Optional[str] = field(default=None)

    # Network & Retry limits
    http_timeout: int = 15
    max_retries: int = 3

    def __post_init__(self):
        self.topic = self.sanitize_topic(self.topic)

        if self.duration < MIN_DURATION_SECONDS:
            self.duration = MIN_DURATION_SECONDS
        elif self.duration > MAX_DURATION_SECONDS:
            self.duration = MAX_DURATION_SECONDS

        if (self.style or "").strip().lower() == "auto":
            self.style = "Auto"

        self.language = self.language.lower()
        if self.language not in ("en", "hi"):
            self.language = "en"

        self.resolution = (self.resolution or "1080p").lower()
        if self.resolution in ("9:16", "vertical", "reel", "reels", "short"):
            self.resolution = "shorts"
        if self.resolution not in PROFILES:
            self.resolution = "1080p"

        if self.subtitle_style not in SUPPORTED_SUBTITLE_STYLES:
            self.subtitle_style = "ass_karaoke"

        self.voice_engine = self.voice_engine.lower()
        if self.voice_engine not in SUPPORTED_VOICE_ENGINES:
            self.voice_engine = "auto"

        self.llm_mode = (self.llm_mode or "auto").lower()
        if self.llm_mode not in SUPPORTED_LLM_MODES:
            self.llm_mode = "auto"

        env_map = (
            ("openai_api_keys", "OPENAI_API_KEYS"),
            ("openai_api_keys", "OPENAI_API_KEY"),
            ("apinex_api_keys", "APINEX_API_KEYS"),
            ("apinex_api_keys", "APINEX_API_KEY"),
            ("github_token", "GITHUB_TOKEN"),
            ("github_token", "GH_MODELS_TOKEN"),
            ("pexels_api_key", "PEXELS_API_KEY"),
            ("pixabay_api_key", "PIXABAY_API_KEY"),
            ("nasa_api_key", "NASA_API_KEY"),
            ("gemini_api_key", "GEMINI_API_KEYS"),
            ("gemini_api_key", "GEMINI_API_KEY"),
            ("groq_api_key", "GROQ_API_KEYS"),
            ("groq_api_key", "GROQ_API_KEY"),
            ("cerebras_api_keys", "CEREBRAS_API_KEYS"),
            ("cerebras_api_keys", "CEREBRAS_API_KEY"),
            ("hf_token", "HF_TOKEN"),
            ("sarvam_api_key", "SARVAM_API_KEY"),
            ("sarvam_speaker", "SARVAM_SPEAKER"),
            ("fish_api_key", "FISH_API_KEY"),
            ("fish_reference_id", "FISH_REFERENCE_ID"),
            ("cartesia_api_key", "CARTESIA_API_KEY"),
            ("cartesia_voice_id", "CARTESIA_VOICE_ID"),
            ("elevenlabs_api_key", "ELEVENLABS_API_KEY"),
            ("elevenlabs_voice_id", "ELEVENLABS_VOICE_ID"),
            ("voicestudio_api_url", "VOICESTUDIO_API_URL"),
            ("telegram_bot_token", "TELEGRAM_BOT_TOKEN"),
            ("telegram_chat_ids", "TELEGRAM_CHAT_IDS"),
        )
        for attr_name, env_key in env_map:
            if not getattr(self, attr_name, None):
                setattr(self, attr_name, os.environ.get(env_key, "").strip() or None)

        env_openai_url = os.environ.get("OPENAI_BASE_URL", "").strip()
        if env_openai_url:
            self.openai_base_url = env_openai_url
        env_apinex_url = os.environ.get("APINEX_BASE_URL", "").strip()
        if env_apinex_url:
            self.apinex_base_url = env_apinex_url

        if not self.thumbnail_path:
            base_no_ext = os.path.splitext(self.output_path)[0]
            self.thumbnail_path = f"{base_no_ext}_thumbnail.jpg"

        Path(self.work_dir).mkdir(parents=True, exist_ok=True)
        Path(self.output_path).parent.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def sanitize_topic(topic: str) -> str:
        """Preserve Unicode letters & Devanagari matras (Mn/Mc) while stripping control/shell metacharacters."""
        if not topic:
            return "General Documentary"
        normalized = unicodedata.normalize("NFC", re.sub(r"[\r\n\t]+", " ", str(topic)))
        kept_chars = []
        for ch in normalized:
            cat = unicodedata.category(ch)
            if cat[0] in ("L", "M", "N", "Z") or ch in "-.,':?!₹%()/":
                kept_chars.append(ch)
        cleaned = " ".join("".join(kept_chars).split())
        return cleaned[:150].strip() or "General Documentary"

    @property
    def is_auto_style(self) -> bool:
        """Return True when Auto Hybrid style mixing is active."""
        return (self.style or "").strip().lower() == "auto"

    @property
    def resolved_primary_style(self) -> str:
        """Resolve Auto style into concrete primary tone from topic while keeping 'Auto' hybrid enabled."""
        if self.is_auto_style:
            return infer_primary_style_for_topic(self.topic, self.resolution)
        return self.style

    @property
    def is_2d_style(self) -> bool:
        """Return True when explicit 2D Animation or Vox Explainer production mode is active."""
        s = self.style.lower()
        return "2d" in s or "vox" in s or "explainer" in s

    @property
    def profile(self) -> ResolutionProfile:
        return PROFILES[self.resolution]

    @property
    def voice_settings(self) -> Dict[str, Any]:
        return VOICE_CONFIGS.get(self.language, VOICE_CONFIGS["en"])
