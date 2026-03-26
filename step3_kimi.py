from step3_gemini import ask_kimi_vision, encode_image_to_base64


__all__ = ["ask_kimi_vision", "encode_image_to_base64"]


if __name__ == "__main__":
    # Convenience entrypoint pointing to the Kimi implementation.
    # Set KIMI_API_KEY then run: python step3_kimi.py
    result = ask_kimi_vision("debug_temp.png", "请用一句话描述这张截图。")
    print(result)
