import base64
import os
import re
from typing import Optional

import requests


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
                # 允许 UTF-8 BOM：如 "\ufeffKIMI_API_KEY=..."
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
    """Read an image file and return base64 string."""
    with open(image_path, "rb") as f:
        return base64.b64encode(f.read()).decode("utf-8")


def _post_no_proxy(*, url: str, headers: dict, json_payload: dict, timeout_s: int) -> requests.Response:
    """
    不读取系统/环境代理，避免本机/他机被 127.0.0.1 本地代理劫持导致失败。
    """
    session = requests.Session()
    session.trust_env = False
    session.proxies = {}
    return session.post(url, headers=headers, json=json_payload, timeout=timeout_s)


def ask_kimi_vision(
    image_path: str,
    prompt: str,
    model: str = "kimi-k2.5",
    base_url: str = "https://api.moonshot.cn/v1",
    timeout_s: int = 60,
) -> str:
    """
    Send image + text prompt to Kimi (Moonshot) multimodal API and return response text.
    Uses OpenAI-compatible Chat Completions endpoint.
    """
    # Prefer environment variable; fallback to .env in project root.
    api_key = os.getenv("KIMI_API_KEY", "").strip()
    if not api_key:
        project_root = os.path.dirname(os.path.abspath(__file__))
        dotenv_path = os.path.join(project_root, ".env")
        api_key = _load_kimi_api_key_from_dotenv(dotenv_path).strip()

    if not api_key:
        raise RuntimeError("Missing KIMI_API_KEY environment variable.")
    if not api_key.isascii():
        raise RuntimeError(
            "KIMI_API_KEY contains non-ASCII characters. "
            "Please set it to the real key value from Moonshot console."
        )

    if not os.path.exists(image_path):
        raise FileNotFoundError(f"Image not found: {image_path}")

    # Placeholder verification logs (required by Step 3)
    print("[Step3] Encoding image to base64...", flush=True)
    b64 = encode_image_to_base64(image_path)
    print(f"[Step3] Base64 length: {len(b64)}", flush=True)
    print(f"[Step3] Sending request to model: {model}", flush=True)

    url = f"{base_url.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{b64}"},
                    },
                ],
            }
        ],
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

    text = (text or "").strip()
    print("[Step3] Kimi response received.", flush=True)
    return text


if __name__ == "__main__":
    # Minimal local smoke test for Step 3 only.
    # Replace image path and prompt as needed.
    test_image = "debug_temp.png"
    test_prompt = "Please briefly describe what is shown in this screenshot."

    try:
        result = ask_kimi_vision(test_image, test_prompt)
        print("\n=== Kimi Result ===")
        print(result or "(empty response)")
    except Exception as exc:
        print(f"[Step3] Request failed: {exc}")
