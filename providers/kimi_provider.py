import base64
import os
import re
from typing import Any, Dict, List, Optional

import requests

from .base_provider import BaseProvider


def _load_kimi_api_key_from_dotenv(dotenv_path: str) -> str:
    """
    Minimal .env parser:
    - Only looks for KIMI_API_KEY=...
    - Ignores blank lines and lines starting with '#'
    - Supports optional single/double quotes around the value
    """
    try:
        with open(dotenv_path, "r", encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line:
                    continue
                if line.startswith("#"):
                    continue
                m = re.match(r"^(?:\ufeff)?KIMI_API_KEY\s*=\s*(.*)\s*$", line)
                if not m:
                    continue
                value = m.group(1).strip()
                if (value.startswith('"') and value.endswith('"')) or (
                    value.startswith("'") and value.endswith("'")
                ):
                    value = value[1:-1].strip()
                return value
    except FileNotFoundError:
        pass
    return ""


def encode_image_to_base64(image_path: str) -> str:
    with open(image_path, "rb") as f:
        return base64.b64encode(f.read()).decode("utf-8")


def _post_no_proxy(*, url: str, headers: Dict[str, str], json_payload: Dict[str, Any], timeout_s: int) -> requests.Response:
    """
    不读取系统/环境代理，避免不同电脑被注入到 127.0.0.1:7897 等本地代理导致失败。
    """
    session = requests.Session()
    session.trust_env = False
    session.proxies = {}
    return session.post(url, headers=headers, json=json_payload, timeout=timeout_s)


class KimiProvider(BaseProvider):
    def __init__(
        self,
        *,
        base_url: str = "https://api.moonshot.cn/v1",
    ) -> None:
        self.base_url = base_url.rstrip("/")

    def _get_api_key(self) -> str:
        api_key = os.getenv("KIMI_API_KEY", "").strip()
        if api_key:
            return api_key

        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        dotenv_path = os.path.join(project_root, ".env")
        return _load_kimi_api_key_from_dotenv(dotenv_path).strip()

    def generate(
        self,
        *,
        image_path: str,
        prompt: str,
        history: List[Dict[str, str]],
        model: str,
        timeout_s: int = 60,
        **kwargs: Any,
    ) -> str:
        # Enforce explicit API key injection (no env/.env fallback).
        api_key = (kwargs.get("api_key") or kwargs.get("kimi_api_key") or "").strip()
        if not api_key:
            raise RuntimeError("Missing KIMI_API_KEY: please input it in the UI.")
        if not api_key.isascii():
            raise RuntimeError("KIMI_API_KEY contains non-ASCII characters.")

        if not os.path.exists(image_path):
            raise FileNotFoundError(f"Image not found: {image_path}")

        b64 = encode_image_to_base64(image_path)

        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        # Build chat messages:
        # - historical turns: text-only (no image)
        # - current turn: text + image
        messages: List[Dict[str, Any]] = []

        # If history contains a system message, keep it; otherwise a lightweight default system is ok.
        for h in history:
            role = h.get("role", "user")
            content_text = h.get("content", "")
            if not content_text:
                continue
            messages.append(
                {
                    "role": role,
                    "content": [{"type": "text", "text": content_text}],
                }
            )

        messages.append(
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                ],
            }
        )

        payload: Dict[str, Any] = {
            "model": model,
            "messages": messages,
        }

        resp = _post_no_proxy(url=url, headers=headers, json_payload=payload, timeout_s=timeout_s)
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text}")

        data = resp.json()
        text: Optional[str] = None
        try:
            text = data["choices"][0]["message"]["content"]
        except Exception:
            text = None
        return (text or "").strip()

