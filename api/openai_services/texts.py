import os
import json
from .response_parser import parse_description_and_tags
from .ai_client import chat_completion

def analyze_text(file_path, provider="openai"):
    """
    分析 TXT/JSON 檔案，返回檔案描述和標籤

    Args:
        file_path: TXT/JSON 檔案路徑
        provider: AI provider ("openai" 或 "gemini")

    Returns:
        dict: {
            "description": str,  # 檔案描述
            "tags": list         # 標籤列表
        }
    """
    try:
        # 判斷檔案類型
        is_json = file_path.lower().endswith('.json')

        # 讀取檔案內容
        with open(file_path, 'r', encoding='utf-8') as f:
            if is_json:
                # JSON 檔案：先解析再轉為格式化文字
                try:
                    json_data = json.load(f)
                    # 將 JSON 轉為格式化的字串
                    text = json.dumps(json_data, ensure_ascii=False, indent=2)
                    file_type_name = "JSON"
                except json.JSONDecodeError as e:
                    print(f"⚠️ JSON 解析錯誤: {e}，將作為純文字處理")
                    f.seek(0)  # 重置檔案指標
                    text = f.read()
                    file_type_name = "文字檔案（無效JSON）"
            else:
                # TXT 檔案：直接讀取
                text = f.read()
                file_type_name = "文字檔案"

        # 如果沒有內容，返回錯誤
        if not text.strip():
            raise Exception("檔案內容為空")

        # 限制文字長度以避免 token 限制
        original_length = len(text)
        if len(text) > 8000:
            text = text[:8000] + "..."

        print(f"📄 已讀取 {original_length} 個字元的內容（顯示前 {min(8000, original_length)} 字元）")

        # 根據檔案類型決定提示詞
        if is_json:
            prompt = f"""請嚴格按照以下格式分析這份 JSON 檔案（請勿在內容中再次使用「描述」或「標籤」等關鍵字）：

檔案描述：
[用簡單的描述，形容這個JSON檔案，符合人的日常口語描述，不需太過詳細與複雜，e.g."一個包含用戶資料的配置檔，含有API設定與權限資訊"。
格式：[資料類型] [主要內容] [用途/目的]]

標籤：
[列出5個最重要的標籤，包含資料類型、主要欄位和用途領域，每行一個標籤，不要編號]

JSON 內容：
{text}"""
        else:
            prompt = f"""請嚴格按照以下格式分析這份文字檔案（請勿在內容中再次使用「描述」或「標籤」等關鍵字）：

檔案描述：
[用簡單的描述，形容這個文字檔案，符合人的日常口語描述，不需太過詳細與複雜，e.g."一份會議記錄，記載了專案討論要點與待辦事項"。
格式：[文件性質] [主題] [內容摘要]]

標籤：
[列出5個最重要的標籤，包含文件性質、主題領域和內容特徵，每行一個標籤，不要編號]

文字內容：
{text}"""

        # 使用 AI 分析文字內容
        raw_content = chat_completion(
            system_prompt="你是一個專業的文件分析助理，擅長提供結構化的分析結果。",
            user_prompt=prompt,
            provider=provider,
            max_tokens=512
        )

        # 使用統一的解析函數
        result = parse_description_and_tags(raw_content, file_type=file_type_name)

        print(f"✅ {file_type_name}分析完成")
        return result

    except FileNotFoundError:
        print(f"❌ 檔案不存在: {file_path}")
        return {
            "description": "檔案不存在",
            "tags": ["錯誤", "檔案不存在"]
        }
    except UnicodeDecodeError as e:
        print(f"❌ 檔案編碼錯誤: {e}")
        return {
            "description": "檔案編碼錯誤，無法讀取",
            "tags": ["錯誤", "編碼問題"]
        }
    except Exception as e:
        print(f"❌ 文字檔案分析錯誤: {str(e)}")
        return {
            "description": f"文字檔案分析失敗: {str(e)}",
            "tags": ["錯誤", "分析失敗"]
        }
