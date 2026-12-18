"""大模型调用层。DeepSeek 兼容 OpenAI 接口；换模型只需改这里的三个常量。"""

from __future__ import annotations

import json
import os

import requests

BASE_URL = "https://api.deepseek.com"
MODEL = "deepseek-chat"
API_KEY_ENV = "DEEPSEEK_API_KEY"  # 不要用 ANTHROPIC_* 变量名，否则会影响 Claude Code


def _secret(name: str) -> str | None:
    """云端部署时 key 放在 Streamlit secrets 里。"""
    try:
        import streamlit as st
        return st.secrets.get(name)
    except Exception:  # noqa: BLE001  本地没有 secrets.toml 时会抛错
        return None


def chat(messages: list[dict], json_mode: bool = False, temperature: float = 0.3) -> str:
    key = os.environ.get(API_KEY_ENV) or _secret(API_KEY_ENV)
    if not key:
        raise RuntimeError(f"未找到 {API_KEY_ENV}，请在环境变量或 Streamlit secrets 中设置 DeepSeek API key")
    body = {"model": MODEL, "messages": messages, "temperature": temperature}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    resp = requests.post(
        f"{BASE_URL}/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json=body,
        timeout=120,
    )
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"]


def chat_json(messages: list[dict], temperature: float = 0.3) -> dict:
    return json.loads(chat(messages, json_mode=True, temperature=temperature))
