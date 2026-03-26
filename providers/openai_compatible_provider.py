import base64
import os
import re
from typing import Any, Dict, List, Optional

import requests

from .base_provider import BaseProvider


def encode_image_to_base64(image_path: str) -> str:
    with open(image_path, "rb") as f:
        return base64.b64encode(f.read()).decode("utf-8")


def _post_no_proxy(*, url: str, headers: Dict[str, str], json_payload: Dict[str, Any], timeout_s: int) -> requests.Response:
    """
    不读取系统/环境代理，避免被 127.0.0.1:7897 这类本地代理劫持导致连接失败。
    """
    session = requests.Session()
    session.trust_env = False
    session.proxies = {}
    return session.post(url, headers=headers, json=json_payload, timeout=timeout_s)


class OpenAICompatibleProvider(BaseProvider):
    """
    OpenAI-compatible vision via chat/completions and data URL image_url.
    """

    def __init__(self) -> None:
        pass

    def _get_api_key(self) -> str:
        api_key = os.getenv("OPENAI_API_KEY", "").strip()
        if api_key:
            return api_key
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        dotenv_path = os.path.join(project_root, ".env")
        try:
            with open(dotenv_path, "r", encoding="utf-8") as f:
                for raw_line in f:
                    line = raw_line.strip()
                    if not line or line.startswith("#"):
                        continue
                    m = re.match(r"^OPENAI_API_KEY\s*=\s*(.*)\s*$", line)
                    if m:
                        value = m.group(1).strip().strip('"').strip("'")
                        return value
        except FileNotFoundError:
            pass
        return ""

    def _get_base_url(self) -> str:
        base_url = os.getenv("OPENAI_BASE_URL", "").strip()
        if base_url:
            return base_url.rstrip("/")
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        dotenv_path = os.path.join(project_root, ".env")
        try:
            with open(dotenv_path, "r", encoding="utf-8") as f:
                for raw_line in f:
                    line = raw_line.strip()
                    if not line or line.startswith("#"):
                        continue
                    m = re.match(r"^OPENAI_BASE_URL\s*=\s*(.*)\s*$", line)
                    if m:
                        value = m.group(1).strip().strip('"').strip("'")
                        return value.rstrip("/")
        except FileNotFoundError:
            pass
        return ""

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
        # This project UI can inject api_key/base_url through kwargs.
        # By design, we do NOT silently fall back to env/.env to enforce
        # "must input api" behavior.
        api_key = (kwargs.get("api_key") or kwargs.get("openai_api_key") or "").strip()
        if not api_key:
            raise RuntimeError("Missing OPENAI_API_KEY: please input it in the UI.")
        if not api_key.isascii():
            raise RuntimeError("OPENAI_API_KEY contains non-ASCII characters.")

        base_url = (kwargs.get("base_url") or kwargs.get("openai_base_url") or "").strip()
        base_url = (base_url or "").strip()
        if not base_url:
            raise RuntimeError("Missing OPENAI_BASE_URL: please input it in the UI.")

        is_deepseek = "deepseek" in base_url.lower()

        if not os.path.exists(image_path):
            raise FileNotFoundError(f"Image not found: {image_path}")

        # DeepSeek chat/completions (at least for current API schema) does not
        # accept OpenAI-style multimodal content variants like `image_url`.
        # If we send them, the server returns:
        #   "unknown variant `image_url`, expected text"
        #
        # So for DeepSeek we degrade gracefully to text-only requests.
        #
        # NOTE: this means the model won't be able to see the screenshot when
        # using DeepSeek provider in this "OpenAI compatible" mode.
        if is_deepseek:
            messages: List[Dict[str, Any]] = []
            for h in history:
                role = h.get("role", "user")
                content_text = h.get("content", "")
                if not content_text:
                    continue
                messages.append({"role": role, "content": content_text})
            messages.append(
                {
                    "role": "user",
                    "content": f"{prompt}\n\n[Notice] You attached an image, but DeepSeek chat/completions vision via image_url is not supported by this endpoint, so the image is ignored.",
                }
            )

            url = f"{base_url}/chat/completions"
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }
            payload: Dict[str, Any] = {"model": model, "messages": messages}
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

        b64 = encode_image_to_base64(image_path)

        url = f"{base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        messages: List[Dict[str, Any]] = []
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

        payload: Dict[str, Any] = {"model": model, "messages": messages}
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

