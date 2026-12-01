"""
engine/llm_client.py - Multi-Tier Cloud & Local LLM Router with Key Rotation
Supports 3-Tier Priority Auto-Failover:
  - Priority 1 (Official OpenAI): OPENAI_API_KEYS (https://api.openai.com/v1)
  - Priority 2 (ApiNex Gateway): APINEX_API_KEYS (https://apinex.bond/v1)
  - Priority 3 (100% Free Fallback):
      * GitHub Models (GITHUB_TOKEN via https://models.inference.ai.azure.com)
        - heavy (Script / Creative Director): gpt-4o -> DeepSeek-R1 -> Meta-Llama-3.3-70B-Instruct
        - fast (Research / Tags / Subtitles): gpt-4o-mini -> Mistral-Large-2411
      * Groq (GROQ_API_KEYS), Cerebras (CEREBRAS_API_KEYS), Gemini (GEMINI_API_KEYS)
      * Local Gemma-3 GGUF / llama-server (optional CUDA GPU)
"""
import gc
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("llm_client")

DEFAULT_GEMMA_T4_REPO = "bartowski/google_gemma-3-12b-it-GGUF"
DEFAULT_GEMMA_T4_FILE = "*Q4_K_M.gguf"
DEFAULT_GEMMA_L4_REPO = "bartowski/google_gemma-3-27b-it-GGUF"
DEFAULT_GEMMA_L4_FILE = "*Q4_K_M.gguf"

GITHUB_MODELS_BASE_URL = "https://models.inference.ai.azure.com"
GITHUB_MODELS_HEAVY: Tuple[str, ...] = (
    "gpt-4o",
    "DeepSeek-R1",
    "Meta-Llama-3.3-70B-Instruct",
)
GITHUB_MODELS_FAST: Tuple[str, ...] = (
    "gpt-4o-mini",
    "Mistral-Large-2411",
)


def parse_api_keys(*raw_values: Optional[str]) -> List[str]:
    """Parse comma/newline/semicolon-separated API keys preserving order without duplicates."""
    seen = set()
    keys: List[str] = []
    for raw in raw_values:
        if not raw:
            continue
        for token in re.split(r"[,;\s\n]+", str(raw).strip()):
            cleaned = token.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                keys.append(cleaned)
    return keys


class UnifiedLLMClient:
    """Manages multi-provider key rotation, 3-tier cloud failover, and local Gemma-3 GGUF inference."""

    def __init__(
        self,
        llm_mode: str = "auto",
        openai_api_keys: Optional[str] = None,
        openai_base_url: Optional[str] = None,
        apinex_api_keys: Optional[str] = None,
        apinex_base_url: Optional[str] = None,
        github_token: Optional[str] = None,
        gemini_api_key: Optional[str] = None,
        groq_api_key: Optional[str] = None,
        cerebras_api_keys: Optional[str] = None,
        hf_token: Optional[str] = None,
        llama_server_url: Optional[str] = None,
    ):
        self.llm_mode = (llm_mode or "auto").lower()

        self.openai_keys = parse_api_keys(
            openai_api_keys,
            os.environ.get("OPENAI_API_KEYS"),
            os.environ.get("OPENAI_API_KEY"),
        )
        self.openai_base_url = (
            openai_base_url
            or os.environ.get("OPENAI_BASE_URL", "").strip()
            or "https://api.openai.com/v1"
        ).rstrip("/")

        self.apinex_keys = parse_api_keys(
            apinex_api_keys,
            os.environ.get("APINEX_API_KEYS"),
            os.environ.get("APINEX_API_KEY"),
        )
        self.apinex_base_url = (
            apinex_base_url
            or os.environ.get("APINEX_BASE_URL", "").strip()
            or "https://apinex.bond/v1"
        ).rstrip("/")

        self.github_keys = parse_api_keys(
            github_token,
            os.environ.get("GH_MODELS_TOKEN"),
            os.environ.get("GITHUB_TOKEN"),
        )
        self.groq_keys = parse_api_keys(
            groq_api_key,
            os.environ.get("GROQ_API_KEYS"),
            os.environ.get("GROQ_API_KEY"),
        )
        self.cerebras_keys = parse_api_keys(
            cerebras_api_keys,
            os.environ.get("CEREBRAS_API_KEYS"),
            os.environ.get("CEREBRAS_API_KEY"),
        )
        self.gemini_keys = parse_api_keys(
            gemini_api_key,
            os.environ.get("GEMINI_API_KEYS"),
            os.environ.get("GEMINI_API_KEY"),
        )

        # Single-key aliases retained for backward compatibility with existing callers/tests
        self.groq_api_key = self.groq_keys[0] if self.groq_keys else None
        self.gemini_api_key = self.gemini_keys[0] if self.gemini_keys else None

        self.hf_token = hf_token or os.environ.get("HF_TOKEN", "").strip() or None
        self.llama_server_url = (
            llama_server_url
            or os.environ.get("LLAMA_SERVER_URL", "").strip()
            or None
        )
        self._local_llama = None
        self._local_checked = False

        # Key rotation cursors & cooldown map {(provider, key): monotonic_timestamp}
        self._key_cursor: Dict[str, int] = {}
        self._cooldown_until: Dict[Tuple[str, str], float] = {}

    def get_provider_status(self) -> Dict[str, Any]:
        """Return safe per-provider key counts (never reveals secret values) for diagnostics / Telegram /status."""
        return {
            "openai": len(self.openai_keys),
            "apinex": len(self.apinex_keys),
            "github_models": len(self.github_keys),
            "groq": len(self.groq_keys),
            "cerebras": len(self.cerebras_keys),
            "gemini": len(self.gemini_keys),
            "llama_server": bool(self.llama_server_url),
            "local_gemma3": self._can_use_local_gemma(),
        }

    def is_llm_available(self) -> bool:
        """Return True if at least one cloud API key pool, llama-server, or GPU local Gemma is usable."""
        if self.llm_mode == "deterministic":
            return False
        mode_map = {
            "openai": bool(self.openai_keys),
            "apinex": bool(self.apinex_keys),
            "github_models": bool(self.github_keys),
            "groq": bool(self.groq_keys),
            "cerebras": bool(self.cerebras_keys),
            "gemini": bool(self.gemini_keys),
        }
        if self.llm_mode in mode_map and mode_map[self.llm_mode]:
            return True
        if self.llm_mode == "auto" and any(mode_map.values()):
            return True
        if self.llama_server_url:
            return True
        if self.llm_mode in ("local_gemma3", "auto") and self._can_use_local_gemma():
            return True
        return False

    def _detect_gpu_vram_gb(self) -> float:
        try:
            import torch
            if torch.cuda.is_available():
                props = torch.cuda.get_device_properties(0)
                return round(props.total_memory / (1024 ** 3), 1)
        except Exception:
            pass
        return 0.0

    def _can_use_local_gemma(self) -> bool:
        if self._local_llama is not None:
            return True
        try:
            import llama_cpp  # noqa: F401
            return self._detect_gpu_vram_gb() >= 11.0
        except ImportError:
            return False

    def _load_local_gemma(self):
        if self._local_checked:
            return self._local_llama
        self._local_checked = True
        try:
            from llama_cpp import Llama
        except ImportError:
            return None

        vram_gb = self._detect_gpu_vram_gb()
        if vram_gb < 11.0:
            logger.info("Skipping local Gemma-3 load (GPU VRAM < 11 GB).")
            return None

        if self.hf_token:
            os.environ["HF_TOKEN"] = self.hf_token

        use_27b = vram_gb >= 21.0
        repo_id = DEFAULT_GEMMA_L4_REPO if use_27b else DEFAULT_GEMMA_T4_REPO
        filename = DEFAULT_GEMMA_L4_FILE if use_27b else DEFAULT_GEMMA_T4_FILE

        try:
            logger.info(f"Loading local Gemma-3 ({'27B' if use_27b else '12B'} Q4_K_M) on {vram_gb} GB GPU...")
            self._local_llama = Llama.from_pretrained(
                repo_id=repo_id,
                filename=filename,
                n_gpu_layers=-1,
                n_ctx=8192,
                verbose=False,
            )
            logger.info("Local Gemma-3 ready for script generation.")
            return self._local_llama
        except Exception as e:
            logger.warning(f"Local Gemma-3 load failed: {e}")
            return None

    def unload(self) -> None:
        """Unload local GPU LLM cleanly to free VRAM for TTS / Visual stages."""
        if self._local_llama is not None:
            try:
                del self._local_llama
            except Exception:
                pass
            self._local_llama = None
        self._local_checked = False
        gc.collect()
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass

    def _ordered_keys(self, provider: str, keys: List[str]) -> List[str]:
        """Return keys rotated from current cursor, preferring keys not on cooldown."""
        if not keys:
            return []
        now = time.monotonic()
        n = len(keys)
        start = self._key_cursor.get(provider, 0) % n
        rotated = [keys[(start + i) % n] for i in range(n)]
        active = [k for k in rotated if self._cooldown_until.get((provider, k), 0.0) <= now]
        return active or rotated

    def _mark_key_used(self, provider: str, keys: List[str], used_key: str) -> None:
        if used_key in keys:
            self._key_cursor[provider] = (keys.index(used_key) + 1) % max(1, len(keys))

    def _mark_key_cooldown(self, provider: str, key: str, seconds: float = 65.0) -> None:
        self._cooldown_until[(provider, key)] = time.monotonic() + seconds

    def _select_backends(self) -> List[str]:
        """Build 3-tier priority backend chain based on configured `llm_mode`."""
        default_chain = [
            "openai",         # Tier 1: Official OpenAI
            "apinex",         # Tier 2: ApiNex Gateway
            "github_models",  # Tier 3a: Free GitHub Models
            "groq",           # Tier 3b: Free Groq
            "cerebras",       # Tier 3c: Free Cerebras
            "gemini",         # Tier 3d: Free Gemini
            "llama_server",
            "local_gemma3",
        ]
        if self.llm_mode in default_chain:
            return [self.llm_mode] + [b for b in default_chain if b != self.llm_mode]
        return default_chain

    def generate_text(
        self,
        prompt: str,
        system_prompt: str = "",
        temperature: float = 0.65,
        max_tokens: int = 3500,
        json_mode: bool = False,
        task_tier: str = "heavy",
    ) -> Optional[str]:
        """Generate completion using 3-Tier Multi-Key Rotation without crashing on quota/429."""
        if self.llm_mode == "deterministic":
            return None

        tier = (task_tier or "heavy").lower()
        backends = self._select_backends()

        for backend in backends:
            res: Optional[str] = None
            if backend == "openai" and self.openai_keys:
                models = ("gpt-4o-mini", "gpt-4o") if tier == "fast" else ("gpt-4o-mini", "gpt-4o")
                res = self._call_openai_compatible(
                    provider="openai",
                    base_url=self.openai_base_url,
                    keys=self.openai_keys,
                    models=models,
                    prompt=prompt,
                    system_prompt=system_prompt,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    json_mode=json_mode,
                )
            elif backend == "apinex" and self.apinex_keys:
                apx_models = (
                    ("free/gemini-3.8-flash", "free/deepseek-v4.1-flash", "deepseek-v4-flash", "gpt-4o-mini")
                    if tier == "fast"
                    else ("free/claude-sonnet-4.6", "free/gemini-3.8-flash", "deepseek-v4-pro", "gpt-4o-mini")
                )
                res = self._call_openai_compatible(
                    provider="apinex",
                    base_url=self.apinex_base_url,
                    keys=self.apinex_keys,
                    models=apx_models,
                    prompt=prompt,
                    system_prompt=system_prompt,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    json_mode=json_mode,
                )
            elif backend == "github_models" and self.github_keys:
                gh_models = GITHUB_MODELS_FAST if tier == "fast" else GITHUB_MODELS_HEAVY
                res = self._call_openai_compatible(
                    provider="github_models",
                    base_url=GITHUB_MODELS_BASE_URL,
                    keys=self.github_keys,
                    models=gh_models,
                    prompt=prompt,
                    system_prompt=system_prompt,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    json_mode=json_mode,
                )
            elif backend == "groq" and self.groq_keys:
                groq_models = (
                    ("qwen/qwen3.8-27b", "openai/gpt-oss-20b", "openai/gpt-oss-120b", "llama-3.3-70b-versatile")
                    if tier == "fast"
                    else ("openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b", "llama-3.3-70b-versatile")
                )
                res = self._call_openai_compatible(
                    provider="groq",
                    base_url="https://api.groq.com/openai/v1",
                    keys=self.groq_keys,
                    models=groq_models,
                    prompt=prompt,
                    system_prompt=system_prompt,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    json_mode=json_mode,
                )
            elif backend == "cerebras" and self.cerebras_keys:
                res = self._call_openai_compatible(
                    provider="cerebras",
                    base_url="https://api.cerebras.ai/v1",
                    keys=self.cerebras_keys,
                    models=("llama-3.3-70b", "llama3.1-8b"),
                    prompt=prompt,
                    system_prompt=system_prompt,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    json_mode=json_mode,
                )
            elif backend == "gemini" and self.gemini_keys:
                res = self._call_gemini(prompt, system_prompt, temperature, max_tokens, json_mode)
            elif backend == "llama_server" and self.llama_server_url:
                res = self._call_llama_server(prompt, system_prompt, temperature, max_tokens, json_mode)
            elif backend == "local_gemma3":
                res = self._call_local_gemma(prompt, system_prompt, temperature, max_tokens, json_mode)

            if res:
                return self._strip_reasoning_tags(res)
        return None

    def generate_json(
        self,
        prompt: str,
        system_prompt: str = "",
        temperature: float = 0.55,
        max_tokens: int = 4096,
        task_tier: str = "heavy",
    ) -> Optional[Any]:
        """Request strict JSON output and extract valid JSON object or array cleanly."""
        raw = self.generate_text(
            prompt=prompt,
            system_prompt=system_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=True,
            task_tier=task_tier,
        )
        if not raw:
            return None
        return self.extract_json_payload(raw)

    @staticmethod
    def _strip_reasoning_tags(raw: str) -> str:
        """Remove DeepSeek-R1 <think>...</think> reasoning blocks if present."""
        if not raw:
            return ""
        return re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL | re.IGNORECASE).strip()

    @staticmethod
    def extract_json_payload(raw: str) -> Optional[Any]:
        """Extract JSON object or array safely from raw LLM response (handles markdown fences and DeepSeek <think>)."""
        if not raw:
            return None
        cleaned = UnifiedLLMClient._strip_reasoning_tags(raw)
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned.strip(), flags=re.IGNORECASE | re.MULTILINE)
        try:
            return json.loads(cleaned)
        except Exception:
            pass

        for pattern in (r"\{.*\}", r"\[.*\]"):
            match = re.search(pattern, cleaned, re.DOTALL)
            if match:
                try:
                    return json.loads(match.group(0))
                except Exception:
                    continue
        return None

    def _call_openai_compatible(
        self,
        provider: str,
        base_url: str,
        keys: List[str],
        models: Tuple[str, ...],
        prompt: str,
        system_prompt: str,
        temperature: float,
        max_tokens: int,
        json_mode: bool,
    ) -> Optional[str]:
        """Shared OpenAI-compatible Chat Completions caller with key + model rotation."""
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        endpoint = f"{base_url.rstrip('/')}/chat/completions"
        candidate_keys = self._ordered_keys(provider, keys)

        for key in candidate_keys:
            key_dead = False
            for model in models:
                if key_dead:
                    break
                # DeepSeek-R1 & reasoning models may reject response_format=json_object or temperature
                use_json_mode = json_mode and ("deepseek" not in model.lower())
                body: Dict[str, Any] = {
                    "model": model,
                    "messages": messages,
                    "max_tokens": max_tokens,
                }
                if "deepseek-r1" not in model.lower():
                    body["temperature"] = temperature
                if use_json_mode:
                    body["response_format"] = {"type": "json_object"}

                for attempt in range(2):
                    try:
                        req = urllib.request.Request(
                            endpoint,
                            data=json.dumps(body).encode("utf-8"),
                            headers={
                                "Authorization": f"Bearer {key}",
                                "Content-Type": "application/json",
                                "User-Agent": "ai-cloud-video-engine/6.0",
                            },
                        )
                        with urllib.request.urlopen(req, timeout=50) as resp:
                            payload = json.loads(resp.read().decode("utf-8"))
                            content = payload["choices"][0]["message"]["content"]
                            if content:
                                self._mark_key_used(provider, keys, key)
                                return content
                    except urllib.error.HTTPError as e:
                        if e.code == 429:
                            if provider == "github_models":
                                logger.warning(f"{provider} ({model}) HTTP 429 rate-limited; trying next GitHub model.")
                                break
                            self._mark_key_cooldown(provider, key, seconds=180.0)
                            logger.warning(f"{provider} ({model}) HTTP 429 rate-limited; switching key/provider immediately.")
                            key_dead = True
                            break
                        if e.code in (401, 403, 402):
                            self._mark_key_cooldown(provider, key, seconds=600.0)
                            logger.warning(f"{provider} HTTP {e.code}; switching to next key/provider.")
                            key_dead = True
                            break
                        if e.code == 400 and use_json_mode:
                            body.pop("response_format", None)
                            use_json_mode = False
                            continue
                        logger.debug(f"{provider} ({model}) HTTP {e.code}: {e.reason}")
                        break
                    except Exception as e:
                        logger.debug(f"{provider} ({model}) request skipped: {e}")
                        break
        return None

    def _call_groq(
        self, prompt: str, system_prompt: str, temperature: float, max_tokens: int, json_mode: bool
    ) -> Optional[str]:
        """Backward-compatible wrapper around _call_openai_compatible for Groq."""
        if not self.groq_keys:
            return None
        return self._call_openai_compatible(
            provider="groq",
            base_url="https://api.groq.com/openai/v1",
            keys=self.groq_keys,
            models=("llama-3.3-70b-versatile",),
            prompt=prompt,
            system_prompt=system_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=json_mode,
        )

    def _call_gemini(
        self, prompt: str, system_prompt: str, temperature: float, max_tokens: int, json_mode: bool
    ) -> Optional[str]:
        full_prompt = f"{system_prompt}\n\n{prompt}".strip() if system_prompt else prompt
        gen_cfg: Dict[str, Any] = {
            "temperature": temperature,
            "maxOutputTokens": max_tokens,
        }
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"

        for key in self._ordered_keys("gemini", self.gemini_keys):
            for model in ("gemini-3-flash-preview", "gemini-3.1-flash-lite", "gemini-flash-latest", "gemini-2.5-flash"):
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
                for attempt in range(2):
                    try:
                        req = urllib.request.Request(
                            url,
                            data=json.dumps({
                                "contents": [{"parts": [{"text": full_prompt}]}],
                                "generationConfig": gen_cfg,
                            }).encode("utf-8"),
                            headers={"Content-Type": "application/json"},
                        )
                        with urllib.request.urlopen(req, timeout=45) as resp:
                            payload = json.loads(resp.read().decode("utf-8"))
                            text = payload["candidates"][0]["content"]["parts"][0]["text"]
                            if text:
                                self._mark_key_used("gemini", self.gemini_keys, key)
                                return text
                    except urllib.error.HTTPError as e:
                        if e.code == 429:
                            self._mark_key_cooldown("gemini", key, seconds=60.0)
                            if attempt == 0 and len(self.gemini_keys) == 1:
                                time.sleep(2.0)
                                continue
                            break
                        if e.code in (401, 403):
                            self._mark_key_cooldown("gemini", key, seconds=600.0)
                            break
                        logger.debug(f"Gemini {model} HTTP {e.code}")
                        break
                    except Exception as e:
                        logger.debug(f"Gemini {model} skipped: {e}")
                        break
        return None

    def _call_llama_server(
        self, prompt: str, system_prompt: str, temperature: float, max_tokens: int, json_mode: bool
    ) -> Optional[str]:
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        body: Dict[str, Any] = {
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        try:
            url = self.llama_server_url.rstrip("/") + "/v1/chat/completions"
            req = urllib.request.Request(
                url,
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=120) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                return payload["choices"][0]["message"]["content"]
        except Exception as e:
            logger.debug(f"llama-server request failed: {e}")
            return None

    def _call_local_gemma(
        self, prompt: str, system_prompt: str, temperature: float, max_tokens: int, json_mode: bool
    ) -> Optional[str]:
        llama = self._load_local_gemma()
        if llama is None:
            return None
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        kwargs: Dict[str, Any] = {
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        try:
            out = llama.create_chat_completion(**kwargs)
            return out["choices"][0]["message"]["content"]
        except Exception as e:
            logger.warning(f"Local Gemma-3 completion error: {e}")
            return None
