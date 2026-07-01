from .response_parser import parse_description_and_tags
from .ai_client import chat_completion

try:
    from redis_db.redis_service import get_redis_service
except ImportError:
    get_redis_service = None

DEFAULT_WORD_PROMPT = """請嚴格按照以下格式分析這份 Word 文件（請勿在內容中再次使用「描述」或「標籤」等關鍵字）：

文件描述：
用簡單的描述，形容這個檔案，符合人的日常口語描述，不需太過詳細與複雜，e.g."一份關於市場分析的業務報告"。

標籤：
[列出5個最重要的標籤，每行一個標籤，不要編號]

文件內容：
{text}"""


def convert_doc_to_docx(file_path):
    """
    使用 Windows COM (Word) 將 .doc 轉為 .docx

    Returns:
        str: 轉換後的 .docx 暫存路徑，失敗則回傳 None
    """
    import tempfile
    import os
    from pathlib import Path

    try:
        import comtypes.client

        abs_path = str(Path(file_path).resolve())
        temp_docx = os.path.join(tempfile.gettempdir(), f"_converted_{os.getpid()}.docx")

        word = comtypes.client.CreateObject("Word.Application")
        word.Visible = 0

        doc = word.Documents.Open(abs_path, ReadOnly=True)
        # SaveAs2 format 16 = docx
        doc.SaveAs2(temp_docx, 16)
        doc.Close()
        word.Quit()

        print(f"COM 轉換成功: {abs_path} -> {temp_docx}")
        return temp_docx

    except ImportError:
        print("comtypes 未安裝，無法使用 COM 轉換")
        return None
    except Exception as e:
        print(f"COM 轉換失敗: {e}")
        try:
            word.Quit()
        except:
            pass
        return None


def extract_text_from_docx(file_path):
    """
    使用 python-docx 從 .docx 提取文字內容

    Returns:
        str: 提取的文字，失敗回傳 None
    """
    from docx import Document

    doc = Document(file_path)

    text = ""
    for paragraph in doc.paragraphs:
        if paragraph.text.strip():
            text += paragraph.text + "\n"

    # 提取表格內容
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                if cell.text.strip():
                    text += cell.text + " "
        text += "\n"

    return text.strip() if text.strip() else None


def analyze_doc(file_path, provider="openai"):
    """
    分析 DOC/DOCX 檔案，返回檔案描述和標籤

    策略：
    1. .docx → python-docx 直接提取文字
    2. .doc → COM 轉換為 .docx → python-docx 提取文字

    Args:
        file_path: DOC/DOCX 檔案路徑
        provider: AI provider ("openai" 或 "gemini")

    Returns:
        dict: {"description": str, "tags": list}
    """
    import os
    from pathlib import Path

    ext = Path(file_path).suffix.lower()
    temp_docx = None

    try:
        # .doc 舊格式：先用 COM 轉換
        if ext == '.doc':
            print(f"偵測到舊格式 .doc，嘗試 COM 轉換...")
            temp_docx = convert_doc_to_docx(file_path)
            if temp_docx:
                target_path = temp_docx
            else:
                raise Exception("無法轉換 .doc 檔案：COM 轉換失敗，請確認已安裝 Microsoft Word")
        else:
            target_path = file_path

        # 用 python-docx 提取文字
        text = extract_text_from_docx(target_path)

        if not text:
            raise Exception("無法從文件中提取文字內容")

        # 限制文字長度以避免 token 限制
        if len(text) > 8000:
            text = text[:8000] + "..."

        print(f"📄 已提取 {len(text)} 個字元的文字內容")

        # 使用 AI 分析文字內容
        try:
            redis_svc = get_redis_service() if get_redis_service else None
            prompt_data = redis_svc.get_prompt("word") if redis_svc else None
            prompt_template = prompt_data["prompt"] if prompt_data else DEFAULT_WORD_PROMPT
        except Exception:
            prompt_template = DEFAULT_WORD_PROMPT
        user_prompt = prompt_template.replace("{text}", text)

        raw_content = chat_completion(
            system_prompt="你是一個專業的文件分析助理，擅長提供結構化的分析結果。",
            user_prompt=user_prompt,
            provider=provider,
            max_tokens=512
        )

        # 使用統一的解析函數
        result = parse_description_and_tags(raw_content, file_type="Word文件")

        print(f"✅ Word文件分析完成")
        return result

    except ImportError:
        print("❌ python-docx 未安裝，無法處理 Word 文件")
        raise Exception("無法處理Word文件：缺少 python-docx 套件")
    except Exception as e:
        print(f"❌ Word文件分析錯誤: {str(e)}")
        raise
    finally:
        # 清理暫存檔
        if temp_docx and os.path.exists(temp_docx):
            os.remove(temp_docx)
