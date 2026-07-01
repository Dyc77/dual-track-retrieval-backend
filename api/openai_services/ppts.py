from .ai_client import chat_completion, vision_completion
from .response_parser import parse_description_and_tags

try:
    from redis_db.redis_service import get_redis_service
except ImportError:
    get_redis_service = None

DEFAULT_PPT_PROMPT = """請嚴格按照以下格式分析這份包含{slide_count}張slides的PowerPoint簡報（請勿在內容中再次使用「描述」或「標籤」等關鍵字）：

檔案描述：
[用簡單的描述，形容這個檔案，符合人的日常口語描述，不需太過詳細與複雜，e.g."一個穿著灰色T恤的美女，在房間自拍"。
格式：[簡報類型] [主題] [關鍵內容]
例如：「產品行銷策略商業簡報市場分析」而不是「這是一份關於產品行銷策略的商業簡報」]

標籤：
[在這裡提供5個最重要的關鍵標籤，去除那些目錄大綱標題或是轉場的標籤以及沒有意義的字元（e.g: '```'），僅留下重要且重複率最高的專有名詞。每行一個標籤，不要編號，不要前綴符號]

範例格式：
檔案描述：
產品行銷策略商業簡報市場分析

標籤：
產品行銷
市場分析
競爭對手
商業策略
發展規劃
目標客群
品牌定位
銷售渠道"""


# ==================== 圖片匯出方式 ====================

def convert_slides_to_images_via_com(file_path):
    """
    使用 Windows COM (PowerPoint) 將每張 slide 匯出為 PNG 圖片
    支援所有格式: .pptx, .ppt, .pps, .ppsx

    Returns:
        list[str]: base64 編碼的圖片列表，失敗回傳 []
    """
    import tempfile
    import os
    import base64
    from pathlib import Path

    try:
        import comtypes.client

        abs_path = str(Path(file_path).resolve())
        temp_dir = tempfile.mkdtemp(prefix="ppt_slides_")

        print(f"使用 PowerPoint COM 匯出 slides...")

        powerpoint = comtypes.client.CreateObject("PowerPoint.Application")
        powerpoint.Visible = 1

        # 開啟簡報 (ReadOnly=True, WithWindow=False)
        presentation = powerpoint.Presentations.Open(abs_path, ReadOnly=True, WithWindow=False)

        # 匯出所有 slides 為 PNG (指定寬度1920 高度1080)
        presentation.Export(temp_dir, "PNG", 1920, 1080)

        presentation.Close()
        powerpoint.Quit()

        # 收集匯出的 PNG 檔案
        png_files = sorted(Path(temp_dir).rglob("*.PNG"))
        if not png_files:
            png_files = sorted(Path(temp_dir).rglob("*.png"))

        images = []
        for png_file in png_files:
            with open(png_file, 'rb') as f:
                img_data = base64.b64encode(f.read()).decode()
                images.append(img_data)

        # 清理暫存
        import shutil
        shutil.rmtree(temp_dir, ignore_errors=True)

        print(f"PowerPoint COM 成功匯出 {len(images)} 張 slide 圖片")
        return images

    except ImportError:
        print("comtypes 未安裝，無法使用 PowerPoint COM")
        return []
    except Exception as e:
        print(f"PowerPoint COM 匯出失敗: {e}")
        # 嘗試關閉殘留的 PowerPoint 程序
        try:
            powerpoint.Quit()
        except:
            pass
        return []


def convert_slides_to_images_via_libreoffice(file_path):
    """
    使用 LibreOffice 將簡報轉為 PNG 圖片（備選方案）

    Returns:
        list[str]: base64 編碼的圖片列表，失敗回傳 []
    """
    import subprocess
    import tempfile
    from pathlib import Path
    import base64

    with tempfile.TemporaryDirectory() as temp_dir:
        temp_path = Path(temp_dir)

        try:
            print("使用 LibreOffice 轉換簡報...")
            subprocess.run([
                'libreoffice', '--headless', '--convert-to', 'png',
                '--outdir', str(temp_path), file_path
            ], check=True, timeout=60)

            png_files = sorted(list(temp_path.glob("*.png")))

            if not png_files:
                raise Exception("LibreOffice 轉換失敗，沒有產出 PNG")

            images = []
            for png_file in png_files:
                with open(png_file, 'rb') as f:
                    img_data = base64.b64encode(f.read()).decode()
                    images.append(img_data)

            print(f"LibreOffice 成功轉換 {len(images)} 張圖片")
            return images

        except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired) as e:
            print(f"LibreOffice 不可用: {e}")
            return []


# ==================== 文字提取方式（最終 fallback） ====================

def extract_text_from_pptx(file_path):
    """
    使用 python-pptx 從 .pptx 提取所有文字內容（僅限 .pptx 格式）

    Returns:
        list[dict]: 每個 slide 的文字資料
    """
    from pptx import Presentation

    prs = Presentation(file_path)
    slides_text = []

    for slide_idx, slide in enumerate(prs.slides, 1):
        texts = []
        for shape in slide.shapes:
            if hasattr(shape, "text") and shape.text.strip():
                texts.append(shape.text.strip())

            # 提取表格內容
            if shape.has_table:
                table = shape.table
                for row in table.rows:
                    row_texts = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                    if row_texts:
                        texts.append(" | ".join(row_texts))

        if texts:
            slides_text.append({
                "slide": slide_idx,
                "content": "\n".join(texts)
            })

    return slides_text


def analyze_ppt_by_text(slides_text, provider="openai"):
    """
    使用提取的文字內容分析簡報（chat completion，不需圖片）
    注意：此方法無法分析 slide 中的圖片/圖表內容

    Args:
        slides_text: extract_text_from_pptx 回傳的 slides 資料
        provider: AI provider

    Returns:
        dict: {"description": str, "tags": list}
    """
    # 組合所有 slide 文字，限制總長度避免 token 爆炸
    combined = []
    total_chars = 0
    max_chars = 6000

    for slide_data in slides_text:
        slide_content = f"[Slide {slide_data['slide']}]\n{slide_data['content']}"
        if total_chars + len(slide_content) > max_chars:
            remaining = max_chars - total_chars
            if remaining > 100:
                combined.append(slide_content[:remaining] + "...")
            break
        combined.append(slide_content)
        total_chars += len(slide_content)

    all_text = "\n\n".join(combined)

    print(f"提取文字共 {len(slides_text)} 張slides，{total_chars} 字")

    user_prompt = f"""請嚴格按照以下格式分析這份 PowerPoint 簡報的文字內容（請勿在內容中再次使用「描述」或「標籤」等關鍵字）：

檔案描述：
[用簡單的描述，形容這個檔案，符合人的日常口語描述，不需太過詳細與複雜，e.g."一個穿著灰色T恤的美女，在房間自拍"。
格式：[簡報類型] [主題] [關鍵內容]
例如：「產品行銷策略商業簡報市場分析」而不是「這是一份關於產品行銷策略的商業簡報」]

標籤：
[在這裡提供5個最重要的關鍵標籤，去除那些目錄大綱標題或是轉場的標籤以及沒有意義的字元，僅留下重要且重複率最高的專有名詞。每行一個標籤，不要編號，不要前綴符號]

以下是簡報的文字內容：

{all_text}"""

    raw_content = chat_completion(
        system_prompt="你是一個專業的簡報分析助理，擅長從簡報文字中提取重點摘要和關鍵標籤。",
        user_prompt=user_prompt,
        provider=provider,
        max_tokens=512
    )

    result = parse_description_and_tags(raw_content, file_type="PPT")
    result['tags'] = clean_tags_list(result['tags'], target_count=5)

    return result


# ==================== Vision API 分析 ====================

def analyze_slide_images(images, provider="openai"):
    """分析 slide 圖片並生成標籤"""
    total_images = len(images)
    print(f"準備分析 {total_images} 張 slides 圖片")

    if total_images <= 8:
        print("使用單次處理模式（5個標籤）")
        return process_all_slides_at_once(images, provider=provider)
    else:
        print("使用批次處理模式（每批2-3個標籤）")
        return process_slides_in_batches(images, provider=provider)


def process_all_slides_at_once(images, provider="openai"):
    """一次處理所有slides - 提供描述和5-10個標籤"""
    try:
        redis_svc = get_redis_service() if get_redis_service else None
        prompt_data = redis_svc.get_prompt("ppt") if redis_svc else None
        prompt_template = prompt_data["prompt"] if prompt_data else DEFAULT_PPT_PROMPT
    except Exception:
        prompt_template = DEFAULT_PPT_PROMPT
    user_text = prompt_template.replace("{slide_count}", str(len(images)))

    raw_content = vision_completion(
        system_prompt=None,
        user_text=user_text,
        images=images,
        provider=provider,
        max_tokens=512
    )

    result = parse_description_and_tags(raw_content, file_type="PPT")
    result['tags'] = clean_tags_list(result['tags'], target_count=5)

    return result


def process_slides_in_batches(images, provider="openai"):
    """分批處理大量slides - 每批3-5個標籤和描述，最後整合"""
    batch_size = 6
    all_batch_tags = []
    all_batch_descriptions = []

    for i in range(0, len(images), batch_size):
        batch = images[i:i+batch_size]
        batch_num = i // batch_size + 1

        user_text = f"""分析這些PowerPoint slides（批次{batch_num}，第{i+1}-{i+len(batch)}張），請嚴格按照以下格式回答：

批次描述：
[在這裡用1-2句話描述這批slides的主要內容]

標籤：
[在這裡提供2-3個相關的關鍵標籤，去除那些目錄大綱標題或是轉場的標籤以及沒有意義的字元，僅留下重要且重複率最高的專有名詞。每行一個標籤，不要編號，不要前綴符號]"""

        batch_content = vision_completion(
            system_prompt=None,
            user_text=user_text,
            images=batch,
            provider=provider,
            max_tokens=200
        )

        batch_result = parse_description_and_tags(batch_content, file_type=f"PPT批次{batch_num}")
        batch_tags = clean_tags_list(batch_result['tags'], target_count=3)
        all_batch_tags.extend(batch_tags)

        if batch_result['description']:
            all_batch_descriptions.append(f"批次{batch_num}：{batch_result['description']}")

        print(f"批次 {batch_num} 完成，標籤: {batch_tags}, 描述: {batch_result['description']}")

    # 合併標籤
    tags_text = "\n".join(all_batch_tags)

    final_tags_content = chat_completion(
        system_prompt="你是一個專業的簡報分析助理，擅長提供結構化的分析結果。",
        user_prompt=f"""根據以下從簡報各批次中提取的標籤，請從中選出5個最重要且不重複的標籤。

要求：
- 去除那些目錄大綱標題或是轉場的標籤以及沒有意義的字元
- 僅留下重要且重複率最高的專有名詞
- 每行一個標籤，不要編號，不要前綴符號

標籤列表：
{tags_text}""",
        provider=provider,
        max_tokens=200
    )

    final_tags = clean_tags(final_tags_content, target_count=5)
    combined_description = " ".join(
        [desc.split("：", 1)[1] if "：" in desc else desc for desc in all_batch_descriptions]
    )

    return {
        "description": combined_description,
        "tags": final_tags
    }


# ==================== 工具函數 ====================

def clean_tags_list(tags, target_count=5):
    """清理標籤列表（過濾無意義字元）"""
    cleaned = []
    for tag in tags:
        if (tag and
            len(tag.strip()) >= 2 and
            len(tag.strip()) <= 20 and
            not any(skip_word in tag for skip_word in ['分析', '標籤', '關鍵', '```', '提供'])):
            cleaned.append(tag.strip())

    seen = set()
    unique_tags = []
    for tag in cleaned:
        if tag.lower() not in seen:
            seen.add(tag.lower())
            unique_tags.append(tag)

    return unique_tags[:target_count]


def clean_tags(content, target_count=5):
    """清理和格式化標籤"""
    import re

    lines = content.strip().split('\n')
    tags = []

    for line in lines:
        tag = line.strip()
        tag = re.sub(r'^\d+[\.\)\s]*', '', tag)
        tag = re.sub(r'^[-\*\•\s]+', '', tag)
        tag = tag.split('：')[0].split(':')[0]

        if (tag and
            len(tag.strip()) >= 2 and
            len(tag.strip()) <= 15 and
            not any(skip_word in tag for skip_word in ['分析', '標籤', '關鍵', '重要', '提供'])):
            tags.append(tag.strip())

    seen = set()
    unique_tags = []
    for tag in tags:
        if tag.lower() not in seen:
            seen.add(tag.lower())
            unique_tags.append(tag)

    return unique_tags[:target_count]


# ==================== 主函數 ====================

def analyze_ppt(file_path, provider="openai"):
    """
    分析PowerPoint文件的主函數

    策略優先順序（圖片優先，保留圖表/圖片內容）：
    1. PowerPoint COM 匯出 slide 圖片 → Vision API（所有格式皆支援）
    2. LibreOffice 匯出 slide 圖片 → Vision API（備選）
    3. python-pptx 文字提取 → chat completion（最終 fallback，僅 .pptx）

    Args:
        file_path: PPT 檔案路徑
        provider: AI provider ("openai" 或 "gemini")

    Returns:
        dict: {"description": str, "tags": list}
    """
    from pathlib import Path
    ext = Path(file_path).suffix.lower()

    # === 方法1: PowerPoint COM 匯出圖片（主要方法） ===
    images = convert_slides_to_images_via_com(file_path)

    # === 方法2: LibreOffice 匯出圖片（備選） ===
    if not images:
        images = convert_slides_to_images_via_libreoffice(file_path)

    # 有圖片就用 Vision API 分析
    if images:
        try:
            result = analyze_slide_images(images, provider=provider)
            print(f"PowerPoint 圖片分析完成")
            print(f"描述: {result.get('description', '')}")
            print(f"標籤: {result.get('tags', [])}")
            return result
        except Exception as e:
            print(f"Vision API 分析失敗: {e}")

    # === 方法3: 文字提取（最終 fallback，僅 .pptx） ===
    if ext == '.pptx':
        print("圖片方式不可用，改用文字提取方式（注意：將無法分析圖片/圖表內容）...")
        try:
            slides_text = extract_text_from_pptx(file_path)
            if slides_text:
                print(f"python-pptx 成功提取 {len(slides_text)} 張有內容的 slides")
                result = analyze_ppt_by_text(slides_text, provider=provider)
                print(f"PowerPoint 文字分析完成")
                print(f"描述: {result.get('description', '')}")
                print(f"標籤: {result.get('tags', [])}")
                return result
        except Exception as e:
            print(f"文字提取分析也失敗: {e}")

    # === 全部失敗 ===
    raise Exception(f"PowerPoint 分析失敗：圖片匯出與文字提取均無法處理此檔案 ({ext})")
