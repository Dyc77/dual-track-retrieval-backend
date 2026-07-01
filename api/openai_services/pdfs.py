import re
import base64
import os
from .response_parser import parse_description_and_tags
from .ai_client import chat_completion, vision_completion

try:
    from redis_db.redis_service import get_redis_service
except ImportError:
    get_redis_service = None

DEFAULT_PDF_PROMPT = """請嚴格按照以下格式分析這個PDF文件的所有頁面（共{max_pages}頁）（請勿在內容中再次使用「描述」或「標籤」等關鍵字）：

檔案描述：
[用簡單的描述，形容這個檔案，符合人的日常口語描述，不需太過詳細與複雜，e.g."一個穿著灰色T恤的美女，在房間自拍"。
格式：[文件類型] [主題] [關鍵內容]
例如：「機器學習技術文件監督式學習」而不是「這是一份關於機器學習基礎的技術文件」]

標籤：
[在這裡列出5個最相關的標籤，每行一個標籤，不要編號，不要前綴符號]

範例格式：
檔案描述：
機器學習技術文件監督式學習神經網路

標籤：
機器學習
監督式學習
深度神經網路
技術文件
數據處理"""

def analyze_pdf(file_path, provider="openai"):
    """
    將PDF轉換為圖片，然後使用Vision API一次性分析所有頁面
    """
    try:
        import fitz  # PyMuPDF
        import base64
        
        # 打開PDF文件
        doc = fitz.open(file_path)
        
        # 處理每一頁（最多處理前5頁以避免token限制）
        max_pages = min(5, len(doc))
        print(f"開始處理PDF，共{max_pages}頁")
        
        # 準備所有頁面圖片
        images = []
        for page_num in range(max_pages):
            try:
                page = doc[page_num]
                mat = fitz.Matrix(2.0, 2.0)  # 2倍縮放提高清晰度
                pix = page.get_pixmap(matrix=mat)
                img_data = pix.tobytes("png")
                encoded_image = base64.b64encode(img_data).decode("utf-8")
                images.append(encoded_image)
                print(f"第{page_num+1}頁轉換完成")
            except Exception as e:
                print(f"處理第{page_num+1}頁時出錯: {e}")
                continue

        doc.close()

        system_prompt = "你是一個專業的文件分析助理，擅長提供結構化的分析結果。"
        try:
            redis_svc = get_redis_service() if get_redis_service else None
            prompt_data = redis_svc.get_prompt("pdf") if redis_svc else None
            prompt_template = prompt_data["prompt"] if prompt_data else DEFAULT_PDF_PROMPT
        except Exception:
            prompt_template = DEFAULT_PDF_PROMPT
        user_text = prompt_template.replace("{max_pages}", str(max_pages))

        # 一次性發送所有圖片給 Vision API
        raw_content = vision_completion(
            system_prompt=system_prompt,
            user_text=user_text,
            images=images,
            provider=provider,
            max_tokens=512
        )

        # 使用統一的解析函數
        result = parse_description_and_tags(raw_content, file_type="PDF")

        print(f"PDF分析完成")
        return result
        
    except ImportError:
        print("PyMuPDF未安裝，回退到文字提取方式")
        return analyze_pdf_text_extraction(file_path, provider=provider)
    except Exception as e:
        print(f"PDF圖片分析錯誤: {str(e)}")
        # 如果圖片分析失敗，回退到文字提取方式
        return analyze_pdf_text_extraction(file_path, provider=provider)


def analyze_pdf_check(file_path, provider="openai"):
    """
    智能PDF分析：首先嘗試圖片分析，如果超過10頁則使用文字提取
    """
    try:
        import PyPDF2

        # 檢查PDF頁數
        with open(file_path, 'rb') as file:
            pdf_reader = PyPDF2.PdfReader(file)
            page_count = len(pdf_reader.pages)

            print(f"PDF總頁數: {page_count}")

            # 如果頁數超過10頁，使用文字提取方式
            if page_count > 10:
                print("PDF超過10頁，使用文字提取方式")
                return analyze_pdf_text_extraction(file_path, provider=provider)
            else:
                print("PDF不超過10頁，使用圖片分析方式")
                return analyze_pdf(file_path, provider=provider)

    except Exception as e:
        print(f"PDF頁數檢查錯誤: {str(e)}")
        # 如果無法檢查頁數，回退到圖片分析方式
        return analyze_pdf(file_path, provider=provider)

def analyze_pdf_text_extraction(file_path, provider="openai"):
    """
    文字提取方式分析PDF
    """
    try:
        import PyPDF2

        # 提取PDF文字
        with open(file_path, 'rb') as file:
            pdf_reader = PyPDF2.PdfReader(file)
            text = ""

            # 檢查PDF是否有效
            if len(pdf_reader.pages) == 0:
                raise Exception("PDF文件沒有頁面")

            for page_num in range(len(pdf_reader.pages)):
                try:
                    page = pdf_reader.pages[page_num]
                    page_text = page.extract_text()
                    if page_text:
                        text += page_text + "\n"
                except Exception as e:
                    print(f"提取第{page_num+1}頁文字時出錯: {e}")
                    continue

        # 如果沒有提取到文字，返回錯誤
        if not text.strip():
            raise Exception("無法從PDF中提取文字內容")

        # 限制文字長度
        if len(text) > 8000:
            text = text[:8000] + "..."

        system_prompt = "你是一個專業的文件分析助理，擅長提供結構化的分析結果。"
        user_prompt = f"""請嚴格按照以下格式分析這份PDF文件（請勿在內容中再次使用「描述」或「標籤」等關鍵字）：

檔案描述：
[在這裡用1-2句話描述PDF的主要內容、主題和整體特徵，描述內容不要包含「描述」「標籤」等字眼]

標籤：
[在這裡列出5-10個最相關的標籤，每行一個標籤，不要編號，不要前綴符號]

範例格式：
檔案描述：
這是一份關於機器學習基礎的技術文件，涵蓋監督式學習和深度神經網路的理論與應用。

標籤：
機器學習
監督式學習
深度神經網路
技術文件

文件內容：
{text}"""

        # 使用標準Chat API
        raw_content = chat_completion(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            provider=provider,
            max_tokens=512
        )

        # 使用統一的解析函數
        return parse_description_and_tags(raw_content, file_type="PDF文字")
        
    except Exception as e:
        print(f"PDF文字提取錯誤: {str(e)}")
        # 如果文字提取失敗，回退到直接傳送PDF文件的方式
        return analyze_pdf(file_path, provider=provider)