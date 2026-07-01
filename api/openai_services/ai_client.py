"""
AI Provider 統一介面

支援 OpenAI 和 Google Gemini 兩種 provider，
讓各分析服務透過統一函數呼叫，不需處理不同 API 的差異。

使用方式：
    from .ai_client import chat_completion, vision_completion

    # 純文字分析
    text = chat_completion(system_prompt, user_prompt, provider="openai")

    # 圖片分析
    text = vision_completion(system_prompt, user_text, images, provider="gemini")
"""

import os
import base64
import openai
from dotenv import load_dotenv

load_dotenv()

# ==================== 設定 ====================

OPENAI_CHAT_MODEL = "gpt-5-chat-latest"
GEMINI_CHAT_MODEL = "gemini-2.5-flash"

# Ollama（本地模型，走 OpenAI 相容端點 /v1；目前僅用於 RAG 問答的答案生成）
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://192.168.50.225:11434/v1")
OLLAMA_CHAT_MODEL = os.getenv("OLLAMA_CHAT_MODEL", "qwen2.5:7b")

# Gemini 格式強化提示 — 確保輸出足夠詳細
GEMINI_FORMAT_SUFFIX = """

【輸出要求 - 非常重要】
1. 描述必須至少 15 個中文字，要具體且有意義，不要只寫一兩個詞
2. 標籤必須至少 5 個，每個標籤獨立一行
3. 請嚴格遵守上方指定的格式，不要省略任何部分"""

# OpenAI 初始化
openai.api_key = os.getenv("OPENAI_API_KEY")

# Gemini 客戶端（延遲初始化）
_gemini_client = None

# Ollama 客戶端（延遲初始化，重用 openai SDK 指向本地相容端點）
_ollama_client = None


def _get_gemini_client():
    """延遲初始化 Gemini 客戶端，避免未安裝 google-genai 時報錯"""
    global _gemini_client
    if _gemini_client is None:
        try:
            from google import genai
            api_key = os.getenv("GEMINI_API_KEY")
            if not api_key:
                raise ValueError("GEMINI_API_KEY 環境變數未設定，請檢查 .env 檔案")
            _gemini_client = genai.Client(api_key=api_key)
        except ImportError:
            raise ImportError("請先安裝 google-genai：pip install google-genai")
    return _gemini_client


def _get_ollama_client():
    """
    延遲初始化 Ollama 客戶端。使用獨立的 openai.OpenAI 實例指向本地 Ollama 的
    OpenAI 相容端點，避免動到模組層全域的 openai.api_key。api_key 為佔位字串即可。
    """
    global _ollama_client
    if _ollama_client is None:
        # timeout 放寬到 300 秒，容忍本地模型首次載入（cold start）較慢的情況
        _ollama_client = openai.OpenAI(
            base_url=OLLAMA_BASE_URL, api_key="ollama", timeout=300.0
        )
    return _ollama_client


# ==================== 純文字聊天 ====================

def chat_completion(system_prompt, user_prompt, provider="openai", max_tokens=512, temperature=None):
    """
    純文字聊天完成（用於 Excel、Word、Text、PDF文字提取等分析）

    Args:
        system_prompt: 系統提示詞
        user_prompt: 使用者提示詞
        provider: "openai"、"gemini" 或 "ollama"
        max_tokens: 最大回應 token 數
        temperature: 溫度參數（可選）

    Returns:
        str: 模型回應的文字內容
    """
    if provider == "openai":
        return _openai_chat(system_prompt, user_prompt, max_tokens, temperature)
    elif provider == "gemini":
        return _gemini_chat(system_prompt, user_prompt, max_tokens, temperature)
    elif provider == "ollama":
        return _ollama_chat(system_prompt, user_prompt, max_tokens, temperature)
    else:
        raise ValueError(f"不支援的 provider: {provider}，請使用 'openai'、'gemini' 或 'ollama'")


def _openai_chat(system_prompt, user_prompt, max_tokens, temperature):
    """OpenAI 純文字聊天"""
    kwargs = {
        "model": OPENAI_CHAT_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ],
        "max_tokens": max_tokens
    }
    if temperature is not None:
        kwargs["temperature"] = temperature

    response = openai.chat.completions.create(**kwargs)
    return response.choices[0].message.content


def _ollama_chat(system_prompt, user_prompt, max_tokens, temperature):
    """Ollama 本地模型純文字聊天（走 OpenAI 相容端點，訊息格式同 _openai_chat）"""
    client = _get_ollama_client()

    kwargs = {
        "model": OLLAMA_CHAT_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ],
        "max_tokens": max_tokens
    }
    if temperature is not None:
        kwargs["temperature"] = temperature

    response = client.chat.completions.create(**kwargs)
    return response.choices[0].message.content


def _gemini_chat(system_prompt, user_prompt, max_tokens, temperature):
    """Gemini 純文字聊天"""
    from google.genai import types

    client = _get_gemini_client()

    # Gemini 的 token 計算與 OpenAI 不同（中文佔更多 token），給予更多空間
    gemini_max_tokens = max(max_tokens * 2, 1024)

    # 強化 system prompt，讓 Gemini 更遵守格式要求
    enhanced_system = (system_prompt or "") + "\n你必須嚴格按照使用者指定的格式回答，提供完整且詳細的描述和標籤。不要省略、不要簡化。"

    config = types.GenerateContentConfig(
        max_output_tokens=gemini_max_tokens,
        system_instruction=enhanced_system,
        temperature=temperature if temperature is not None else 0.7,
    )

    # 在 user prompt 末尾加上格式強化提示
    enhanced_prompt = user_prompt + GEMINI_FORMAT_SUFFIX

    response = client.models.generate_content(
        model=GEMINI_CHAT_MODEL,
        contents=enhanced_prompt,
        config=config,
    )
    return response.text


# ==================== 圖片+文字分析（Vision） ====================

def vision_completion(system_prompt, user_text, images, provider="openai", max_tokens=512):
    """
    圖片+文字分析（Vision）

    Args:
        system_prompt: 系統提示詞
        user_text: 使用者文字提示
        images: base64 編碼的圖片列表（list of str）
        provider: "openai" 或 "gemini"
        max_tokens: 最大回應 token 數

    Returns:
        str: 模型回應的文字內容
    """
    if provider == "openai":
        return _openai_vision(system_prompt, user_text, images, max_tokens)
    elif provider == "gemini":
        return _gemini_vision(system_prompt, user_text, images, max_tokens)
    elif provider == "ollama":
        raise ValueError(
            f"Ollama 模型（{OLLAMA_CHAT_MODEL}）不支援圖片分析，圖片 / 掃描版 PDF / PPT 投影片"
            "請改用 provider='openai' 或 'gemini'。Ollama 目前僅用於 RAG 問答的文字生成。"
        )
    else:
        raise ValueError(f"不支援的 provider: {provider}，請使用 'openai' 或 'gemini'")


def _openai_vision(system_prompt, user_text, images, max_tokens):
    """OpenAI Vision API 呼叫"""
    content_parts = [{"type": "text", "text": user_text}]
    for img_b64 in images:
        content_parts.append({
            "type": "image_url",
            "image_url": {"url": f"data:image/png;base64,{img_b64}"}
        })

    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": content_parts})

    response = openai.chat.completions.create(
        model=OPENAI_CHAT_MODEL,
        messages=messages,
        max_tokens=max_tokens
    )
    return response.choices[0].message.content


def _gemini_vision(system_prompt, user_text, images, max_tokens):
    """Gemini Vision API 呼叫"""
    from google.genai import types

    client = _get_gemini_client()

    # Gemini 的 token 計算與 OpenAI 不同，給予更多空間
    gemini_max_tokens = max(max_tokens * 2, 1024)

    # 強化 system prompt
    enhanced_system = None
    if system_prompt:
        enhanced_system = system_prompt + "\n你必須嚴格按照使用者指定的格式回答，提供完整且詳細的描述和標籤。不要省略、不要簡化。"
    else:
        enhanced_system = "你必須嚴格按照使用者指定的格式回答，提供完整且詳細的描述和標籤。不要省略、不要簡化。"

    # 在 user text 末尾加上格式強化提示
    enhanced_text = user_text + GEMINI_FORMAT_SUFFIX

    # 組合內容：強化文字 + 圖片
    parts = [types.Part.from_text(text=enhanced_text)]
    for img_b64 in images:
        img_bytes = base64.b64decode(img_b64)
        parts.append(types.Part.from_bytes(data=img_bytes, mime_type="image/png"))

    config = types.GenerateContentConfig(
        max_output_tokens=gemini_max_tokens,
        system_instruction=enhanced_system,
        temperature=0.7,
    )

    response = client.models.generate_content(
        model=GEMINI_CHAT_MODEL,
        contents=[types.Content(parts=parts)],
        config=config,
    )
    return response.text
