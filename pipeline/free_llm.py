"""Zero-dependency OpenAI-compatible Free LLM & Vision Cascade (urllib.request).

Dormant until explicitly invoked via pipeline/ai_assist.py or user request.
Key loading order (non-overwriting for existing process env):
  1. Existing OS environment variables
  2. Local .env in project root
  3. Shared C:\\Tools\\mcp\\.env (if present)

Safety:
  - strict_free_only=True by default: raises PermissionError for any non-whitelisted
    AnyModel model (only 'am/free') or non-free OpenRouter model (only 'openrouter/free' or '*:free').
  - 45s cooldown on HTTP 429/5xx/URLError; immediate fallback on 400/401/402/404/422.
  - 1-hour cache for GET /models discovery with chat & vision ranking.
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pipeline.config_loader import ROOT_DIR

SHARED_MCP_ENV = Path(r"C:\Tools\mcp\.env")

SKIP_KEYWORDS = (
    "embed", "rerank", "guard", "shield", "whisper", "tts", "diffusion",
    "flux", "bge-", "e5-", "clip", "deplot", "paligemma", "orpheus",
    "playai", "parse", "ocr", "reward",
)

PREFERRED_KEYWORDS = (
    "gpt-oss-120b", "nemotron-3.5-super", "nemotron-3-ultra", "deepseek-v4",
    "deepseek-v3", "glm-5", "kimi-k2", "qwen3", "mistral-large",
    "llama-3.3-70b", "llama-4-maverick", "llama-4-scout", "llama-3.1-8b",
)

VISION_KEYWORDS = (
    "llama-4-scout", "llama-4-maverick", "nemotron-3.5-super-vl", "qwen3-vl",
    "qwen2.5-vl", "llama-3.2-90b-vision", "llama-3.2-11b-vision", "pixtral",
    "gemma-3-27b", "gemma-3-12b", "vision", "-vl-", "-vl", "vlm", "multimodal",
)

COOLDOWN_HTTP_CODES = {429, 500, 502, 503, 504}
FAILFAST_HTTP_CODES = {400, 401, 402, 404, 422}

_MODELS_CACHE: Dict[Tuple[str, str], Tuple[float, List[str]]] = {}
_COOLDOWNS: Dict[str, float] = {}


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    env_var: str
    base_url: str
    static_models: Tuple[str, ...] = ()
    vision_fallback: Optional[str] = None
    supports_vision: bool = False
    extra_headers: Dict[str, str] = field(default_factory=dict)


DEFAULT_CASCADE: Dict[str, ProviderSpec] = {
    "AnyModel": ProviderSpec(
        name="AnyModel",
        env_var="ANYMODEL_API_KEY",
        base_url="https://anymodel.org/v1",
        static_models=("am/free",),
        vision_fallback="am/free",
        supports_vision=True,
    ),
    "Groq": ProviderSpec(
        name="Groq",
        env_var="GROQ_API_KEY",
        base_url="https://api.groq.com/openai/v1",
        supports_vision=False,
    ),
    "NVIDIA_NIM": ProviderSpec(
        name="NVIDIA_NIM",
        env_var="NVIDIA_API_KEY",
        base_url="https://integrate.api.nvidia.com/v1",
        vision_fallback="nvidia/nemotron-3.5-super-vl-120b-a12b",
        supports_vision=True,
    ),
    "OpenRouter": ProviderSpec(
        name="OpenRouter",
        env_var="OPENROUTER_API_KEY",
        base_url="https://openrouter.ai/api/v1",
        static_models=("openrouter/free",),
        vision_fallback="openrouter/free",
        supports_vision=True,
        extra_headers={
            "HTTP-Referer": "https://localhost/photostok",
            "X-Title": "Photostok Pipeline",
        },
    ),
    "Requesty": ProviderSpec(
        name="Requesty",
        env_var="REQUESTY_API_KEY",
        base_url="https://router.requesty.ai/v1",
        supports_vision=False,
    ),
}


def _load_dotenv_non_overwriting(path: Path) -> None:
    if not path.exists():
        return
    try:
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v
    except OSError:
        pass


def load_provider_keys() -> None:
    """Load keys in strict priority: existing env -> local .env -> C:\\Tools\\mcp\\.env."""
    _load_dotenv_non_overwriting(ROOT_DIR / ".env")
    _load_dotenv_non_overwriting(SHARED_MCP_ENV)


def clean_thinking(text: str) -> str:
    """Strip <think>...</think>, unclosed <think>..., and anything before a stray </think>."""
    if not text:
        return ""
    # Remove closed <think>...</think> blocks
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    # Remove unclosed <think>... to end
    cleaned = re.sub(r"<think>.*$", "", cleaned, flags=re.DOTALL | re.IGNORECASE)
    # If a stray </think> remains, drop everything before it
    if "</think>" in cleaned.lower():
        cleaned = re.split(r"</think>", cleaned, maxsplit=1, flags=re.IGNORECASE)[-1]
    return cleaned.strip()


def extract_json_object(text: str) -> Any:
    """Strip <think> and markdown code fences, then parse JSON (falling back to first {...})."""
    cleaned = clean_thinking(text)
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    cleaned = cleaned.strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        m = re.search(r"(\{.*\}|\[.*\])", cleaned, flags=re.DOTALL)
        if not m:
            raise
        return json.loads(m.group(1))


def rank_models(model_ids: List[str], mode: str = "chat", top_n: int = 5) -> List[str]:
    """Filter out non-chat/utility models and rank by PREFERRED_KEYWORDS or VISION_KEYWORDS."""
    filtered = [
        mid for mid in model_ids
        if not any(sk in mid.lower() for sk in SKIP_KEYWORDS)
    ]
    keywords = VISION_KEYWORDS if mode == "vision" else PREFERRED_KEYWORDS

    def _score(mid: str) -> Tuple[int, str]:
        low = mid.lower()
        for idx, kw in enumerate(keywords):
            if kw in low:
                return (idx, low)
        return (len(keywords) + 1, low)

    if mode == "vision":
        filtered = [mid for mid in filtered if any(kw in mid.lower() for kw in VISION_KEYWORDS)]

    return sorted(filtered, key=_score)[:top_n]


def enforce_free_model(provider_name: str, model: str, strict_free_only: bool = True) -> None:
    if not strict_free_only:
        return
    if provider_name == "AnyModel" and model != "am/free":
        raise PermissionError(f"strict_free_only blocked paid AnyModel model: {model}")
    if provider_name == "OpenRouter" and model != "openrouter/free" and not model.endswith(":free"):
        raise PermissionError(f"strict_free_only blocked paid OpenRouter model: {model}")


def detect_task_type(
    messages: List[Dict[str, Any]],
    task_type: Optional[str] = None,
    require_vision: bool = False,
) -> str:
    if require_vision:
        return "vision"
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list) and any(
            isinstance(part, dict) and part.get("type") == "image_url" for part in content
        ):
            return "vision"
    if task_type in ("chat", "fast_json", "heavy", "vision"):
        return task_type

    full_text = "\n".join(
        m["content"] if isinstance(m.get("content"), str) else json.dumps(m.get("content", ""))
        for m in messages
    )
    if len(full_text) > 4500 or (len(full_text) > 1800 and ("```" in full_text or "Traceback (" in full_text)):
        return "heavy"
    return "chat"


def get_provider_order(task_type: str, include_requesty: bool = False) -> List[str]:
    if task_type == "vision":
        base = ["AnyModel", "NVIDIA_NIM", "OpenRouter"]
    elif task_type == "heavy":
        base = ["AnyModel", "NVIDIA_NIM", "Groq", "OpenRouter", "Requesty"]
    else:
        base = ["AnyModel", "Groq", "NVIDIA_NIM", "OpenRouter", "Requesty"]

    if not include_requesty:
        base = [p for p in base if p != "Requesty"]

    now = time.monotonic()
    healthy = [p for p in base if _COOLDOWNS.get(p, 0.0) <= now]
    cooling = [p for p in base if _COOLDOWNS.get(p, 0.0) > now]
    return healthy + cooling


class FreeLLMCascade:
    """OpenAI-compatible free LLM & Vision cascade using only Python stdlib."""

    def __init__(
        self,
        *,
        strict_free_only: bool = True,
        include_requesty: bool = False,
        cooldown_sec: float = 45.0,
        models_cache_ttl: float = 3600.0,
        retry_per_model: int = 2,
        timeout_sec: int = 60,
    ) -> None:
        load_provider_keys()
        self.strict_free_only = strict_free_only
        self.include_requesty = include_requesty
        self.cooldown_sec = cooldown_sec
        self.models_cache_ttl = models_cache_ttl
        self.retry_per_model = min(2, max(1, retry_per_model))
        self.timeout_sec = timeout_sec

    def _api_key(self, spec: ProviderSpec) -> str:
        return os.getenv(spec.env_var, "").strip()

    def _http_json(
        self,
        url: str,
        api_key: str,
        payload: Optional[Dict[str, Any]] = None,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if extra_headers:
            headers.update(extra_headers)
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _discover_models(self, spec: ProviderSpec, api_key: str, mode: str) -> List[str]:
        if spec.static_models:
            return list(spec.static_models)

        cache_key = (spec.name, mode)
        now = time.monotonic()
        cached = _MODELS_CACHE.get(cache_key)
        if cached and cached[0] > now:
            return list(cached[1])

        try:
            body = self._http_json(f"{spec.base_url}/models", api_key, None, spec.extra_headers)
            raw_ids = [str(m.get("id", "")) for m in body.get("data", []) if m.get("id")]
            ranked = rank_models(raw_ids, mode=mode, top_n=5)
        except Exception:
            ranked = []

        if mode == "vision" and spec.vision_fallback and spec.vision_fallback not in ranked:
            ranked.append(spec.vision_fallback)

        _MODELS_CACHE[cache_key] = (now + self.models_cache_ttl, ranked)
        return list(ranked)

    def chat(
        self,
        messages: List[Dict[str, Any]],
        *,
        task_type: Optional[str] = None,
        require_vision: bool = False,
        temperature: float = 0.3,
        max_tokens: int = 1200,
    ) -> Tuple[str, str, str]:
        """Return (cleaned_text, provider_name, model_name)."""
        resolved_task = detect_task_type(messages, task_type=task_type, require_vision=require_vision)
        mode = "vision" if resolved_task == "vision" else "chat"
        order = get_provider_order(resolved_task, include_requesty=self.include_requesty)

        errors: List[str] = []
        for pname in order:
            spec = DEFAULT_CASCADE[pname]
            api_key = self._api_key(spec)
            if not api_key:
                continue
            if mode == "vision" and not spec.supports_vision:
                continue

            models = self._discover_models(spec, api_key, mode)
            if not models:
                errors.append(f"{pname}: no {mode} models discovered")
                continue

            for model in models:
                enforce_free_model(pname, model, self.strict_free_only)
                payload = {
                    "model": model,
                    "messages": messages,
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                }
                for attempt in range(1, self.retry_per_model + 1):
                    try:
                        resp = self._http_json(
                            f"{spec.base_url}/chat/completions",
                            api_key,
                            payload,
                            spec.extra_headers,
                        )
                        content = (((resp.get("choices") or [{}])[0]).get("message") or {}).get("content", "")
                        cleaned = clean_thinking(str(content))
                        if not cleaned:
                            raise ValueError("empty_response")
                        _COOLDOWNS.pop(pname, None)
                        return cleaned, pname, model
                    except urllib.error.HTTPError as exc:
                        code = exc.code
                        errors.append(f"{pname}/{model}: HTTP {code}")
                        if code in COOLDOWN_HTTP_CODES:
                            _COOLDOWNS[pname] = time.monotonic() + self.cooldown_sec
                            break  # switch provider
                        if code in FAILFAST_HTTP_CODES:
                            break  # immediate exit without extra retries
                        if attempt < self.retry_per_model:
                            time.sleep(0.5)
                    except urllib.error.URLError as exc:
                        errors.append(f"{pname}/{model}: URLError {exc.reason}")
                        _COOLDOWNS[pname] = time.monotonic() + self.cooldown_sec
                        break
                    except Exception as exc:
                        errors.append(f"{pname}/{model}: {exc}")
                        if attempt < self.retry_per_model:
                            time.sleep(0.5)
                if _COOLDOWNS.get(pname, 0.0) > time.monotonic():
                    break  # provider is cooling down, move to next provider

        raise RuntimeError("All free LLM providers failed: " + " | ".join(errors[-6:]))

    def generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.2,
        max_tokens: int = 1200,
    ) -> Tuple[Any, str, str]:
        text, pname, model = self.chat(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            task_type="fast_json",
            temperature=temperature,
            max_tokens=max_tokens,
        )
        return extract_json_object(text), pname, model

    def vision_json(
        self,
        image_path: Path,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = 800,
    ) -> Tuple[Any, str, str]:
        mime = "image/jpeg" if image_path.suffix.lower() in {".jpg", ".jpeg"} else "image/png"
        b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
        messages = [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_prompt},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                ],
            },
        ]
        text, pname, model = self.chat(messages, require_vision=True, temperature=0.1, max_tokens=max_tokens)
        return extract_json_object(text), pname, model
