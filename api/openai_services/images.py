import base64
from .response_parser import parse_description_and_tags
from .ai_client import vision_completion

try:
    from redis_db.redis_service import get_redis_service
except ImportError:
    get_redis_service = None

DEFAULT_IMAGE_PROMPT = """請嚴格按照以下格式分析這張圖片（請勿在內容中再次使用「描述」或「標籤」等關鍵字）：

圖片描述：
角色設定：你是一個一般人，正在整理手機裡的照片並加上簡單的說明。

任務：請用台灣繁體中文，以「直觀、描述主題」的方式說明這張圖片內容。
長度：15字以內。

風格指南（重要）：
1. 核心是「名詞」：告訴我畫面中「主要的東西/場景」是什麼，而不是強調他們正在做的動作。
   - 錯誤：樹葉都變紅了 (這是動作/狀態變化)
   - 正確：一條佈滿楓樹的小路 (這是場景核心)
   - 錯誤：大家坐好等音樂會開始 (這是事件進程)
   - 正確：音樂會場的座位區 (這是空間描述)

2. 定義「身分」與「氛圍」：如果人物有明顯特徵，直接點出他的屬性。
   - 錯誤：他穿黑衣看著前面 (太表象的視覺描述)
   - 正確：一個帥氣的偶像站在舞台上 (直接點出身分與氣質)

3. 語氣自然但具體：不要寫詩，也不要太像流水帳，要像是在介紹這張照片的主題。

範例學習：
[圖片：秋天森林] -> 一條佈滿楓樹的小路，路上充滿著楓樹落葉
[圖片：嬰兒特寫] -> 一張戴著帽子的嬰兒照片
[圖片：演唱會歌手] -> 一個帥氣的偶像站在舞台上
[圖片：演藝廳內部] -> 音樂會場正對舞台的座位區
[圖片：食物] -> 錯誤：桌上放著好吃的壽司 / 正確：一盤擺盤精緻的壽司拼盤

請依照上述邏輯描述這張圖片：]

標籤：
[列出3至5個最重要的標籤。如果圖片內容簡單，則列出3個核心標籤即可。
1. 主要物體/主題（如：木頭、建築、人物）
2. 視覺特徵（如：年輪、紋理、光影）
3. 場景/環境（如：室內、自然、橫切面）
每行一個標籤，不要編號]

"""

def analyze_image(file_path, provider="openai"):
    """
    分析圖片，返回檔案描述和標籤

    Args:
        file_path: 圖片檔案路徑
        provider: AI provider ("openai" 或 "gemini")

    Returns:
        dict: {
            "description": str,  # 檔案描述
            "tags": list         # 標籤列表
        }
    """
    with open(file_path, "rb") as file:
        file_content = file.read()
    encoded_image = base64.b64encode(file_content).decode("utf-8")

    system_prompt = "你是一個專業的圖片分析助理，擅長提供結構化的分析結果。"

    try:
        redis_svc = get_redis_service() if get_redis_service else None
        prompt_data = redis_svc.get_prompt("image") if redis_svc else None
        user_text = prompt_data["prompt"] if prompt_data else DEFAULT_IMAGE_PROMPT
    except Exception:
        user_text = DEFAULT_IMAGE_PROMPT

    raw_content = vision_completion(
        system_prompt=system_prompt,
        user_text=user_text,
        images=[encoded_image],
        provider=provider,
        max_tokens=512
    )

    # 使用統一的解析函數
    return parse_description_and_tags(raw_content, file_type="圖片")