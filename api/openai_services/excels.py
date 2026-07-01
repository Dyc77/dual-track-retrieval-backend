"""
Excel/CSV 分析服務
使用 AI API 分析 Excel 和 CSV 檔案內容，生成相關標籤
支援 OpenAI 和 Gemini provider
"""

import os
import pandas as pd
from .response_parser import parse_description_and_tags
from .ai_client import chat_completion

try:
    from redis_db.redis_service import get_redis_service
except ImportError:
    get_redis_service = None

DEFAULT_EXCEL_PROMPT = """請嚴格按照以下格式分析這份 Excel/CSV 資料表（請勿在內容中再次使用「描述」或「標籤」等關鍵字）：

檔案描述：
[在這裡用1-2句話描述這份資料表的主要內容、數據類型和整體特徵。若有多個工作表，請綜合描述整份檔案的主題，描述內容不要包含「描述」「標籤」等字眼]

標籤：
[在這裡生成 5 個相關的中文標籤，每行一個標籤，不要編號，不要前綴符號]

標籤要求：
1. 請專注於這份表格的「業務領域、資料用途、欄位核心意義」
2. 使用資料表中的實際欄位名稱或業務專有名詞作為標籤（例如：不良日數、部門名稱、課程評量等）
3. 描述資料的主題焦點（例如：品質管控、月度報表、績效追蹤等）
4. 若有多個工作表，可以工作表名稱或跨表主題作為標籤
5. 嚴禁使用數字趨勢或統計描述作為標籤（禁止：「數值上升」「Q2最高」「平均值偏低」「成長率」「佔比最大」等）
6. 嚴禁對資料品質做評論（禁止：「資料量不足」「需補充」「樣本過少」等）
7. 避免使用籠統的類別詞（禁止：「資料分析」「統計資料」「數據整理」等）
8. 只描述資料的業務本質，不做任何數值趨勢或主觀評價

範例格式：
檔案描述：
這是一份包含產品銷售數據的月度報表，記錄各區域的銷售金額、數量和成長率。

標籤：
產品銷售
月度報表
銷售金額
各區域數據
成長率追蹤

資料表內容:
{content_text}"""

def read_excel_content(file_path, max_rows=100):
    """
    讀取 Excel 或 CSV 檔案內容並轉換為文字

    Args:
        file_path: 檔案路徑
        max_rows: 最多讀取的行數（避免檔案過大）

    Returns:
        str: 檔案內容的文字描述
    """
    try:
        # 根據副檔名選擇讀取方式
        file_extension = os.path.splitext(file_path)[1].lower()

        if file_extension == '.csv':
            # 讀取 CSV - 嘗試多種編碼和參數組合，優先嘗試繁體中文編碼
            # Big5/CP950 是台灣最常見的編碼
            encodings = ['big5', 'cp950', 'utf-8-sig', 'utf-8', 'gb18030', 'gb2312', 'latin1']
            df = None
            last_error = None
            successful_encoding = None

            for encoding in encodings:
                try:
                    # 嘗試使用 error_bad_lines=False (舊版) 或 on_bad_lines='skip' (新版)
                    # 同時處理可能的分隔符問題
                    try:
                        df = pd.read_csv(
                            file_path,
                            nrows=max_rows,
                            encoding=encoding,
                            on_bad_lines='skip',  # pandas >= 1.3.0
                            encoding_errors='replace'  # 用 ? 替換無法解碼的字符，而不是忽略
                        )
                    except TypeError:
                        # 舊版 pandas
                        df = pd.read_csv(
                            file_path,
                            nrows=max_rows,
                            encoding=encoding,
                            error_bad_lines=False,
                            warn_bad_lines=False,
                            encoding_errors='replace'
                        )

                    successful_encoding = encoding
                    print(f"✅ 成功使用 {encoding} 編碼讀取 CSV")

                    # 清理可能的亂碼標記
                    df.columns = df.columns.str.replace('\ufeff', '')  # 移除 BOM

                    break
                except (UnicodeDecodeError, LookupError) as e:
                    last_error = e
                    continue
                except Exception as e:
                    last_error = e
                    continue

            if df is None:
                raise Exception(f"無法使用任何已知編碼讀取檔案。最後錯誤: {last_error}")
        elif file_extension in ['.xlsx', '.xls']:
            # 讀取 Excel - 支援多 Sheet，用 with 確保檔案被關閉
            with pd.ExcelFile(file_path) as xl:
                sheet_names = xl.sheet_names
                num_sheets = len(sheet_names)

                # 多 Sheet 時平均分配 max_rows
                rows_per_sheet = max(10, max_rows // num_sheets)

                content_parts = []
                content_parts.append(f"這是一個包含 {num_sheets} 個工作表的 Excel 檔案。")
                content_parts.append(f"工作表名稱: {', '.join([str(s) for s in sheet_names])}")

                for sheet_name in sheet_names:
                    df = xl.parse(sheet_name, nrows=rows_per_sheet)

                    num_rows = len(df)
                    num_cols = len(df.columns)
                    column_names = [str(col) for col in df.columns.tolist()]

                    content_parts.append(f"\n\n=== 工作表: {sheet_name} ===")
                    content_parts.append(f"包含 {num_rows} 行和 {num_cols} 列。")
                    content_parts.append(f"欄位名稱: {', '.join(column_names)}")

                    content_parts.append("資料預覽:")
                    preview_rows = min(5, len(df))
                    for idx, row in df.head(preview_rows).iterrows():
                        row_text = " | ".join([f"{str(col)}: {str(val)}" for col, val in row.items()])
                        content_parts.append(f"第 {idx+1} 行: {row_text}")

                    numeric_cols = df.select_dtypes(include=['number']).columns
                    if len(numeric_cols) > 0:
                        content_parts.append("數值欄位統計:")
                        for col in numeric_cols:
                            stats = df[col].describe()
                            col_name = str(col)
                            content_parts.append(f"{col_name}: 平均值={stats['mean']:.2f}, 最小值={stats['min']:.2f}, 最大值={stats['max']:.2f}")

            content_text = "\n".join(content_parts)
            content_text = content_text.encode('utf-8', errors='ignore').decode('utf-8')
            return content_text, None
        else:
            return None, f"不支援的檔案格式: {file_extension}"

        # 獲取基本資訊（CSV 路徑）
        num_rows = len(df)
        num_cols = len(df.columns)

        # 確保欄位名稱正確編碼為字串
        column_names = [str(col) for col in df.columns.tolist()]

        # 構建文字描述
        content_parts = []

        # 1. 基本資訊
        content_parts.append(f"這是一個包含 {num_rows} 行和 {num_cols} 列的資料表。")

        # 2. 欄位名稱
        content_parts.append(f"\n欄位名稱: {', '.join(column_names)}")

        # 3. 前幾行資料預覽（轉換為易讀格式）
        content_parts.append("\n\n資料預覽:")
        preview_rows = min(5, len(df))
        for idx, row in df.head(preview_rows).iterrows():
            # 確保每個值都正確轉換為字串
            row_text = " | ".join([f"{str(col)}: {str(val)}" for col, val in row.items()])
            content_parts.append(f"第 {idx+1} 行: {row_text}")

        # 4. 資料統計（針對數值欄位）
        numeric_cols = df.select_dtypes(include=['number']).columns
        if len(numeric_cols) > 0:
            content_parts.append(f"\n\n數值欄位統計:")
            for col in numeric_cols:
                stats = df[col].describe()
                col_name = str(col)
                content_parts.append(f"{col_name}: 平均值={stats['mean']:.2f}, 最小值={stats['min']:.2f}, 最大值={stats['max']:.2f}")

        content_text = "\n".join(content_parts)

        # 確保文字內容是有效的 UTF-8
        content_text = content_text.encode('utf-8', errors='ignore').decode('utf-8')

        return content_text, None

    except Exception as e:
        print(f"❌ 讀取檔案失敗: {e}")
        return None, str(e)


def analyze_excel(file_path, provider="openai"):
    """
    分析 Excel/CSV 檔案並生成標籤

    Args:
        file_path: Excel/CSV 檔案路徑
        provider: AI provider ("openai" 或 "gemini")

    Returns:
        dict: {"description": str, "tags": list}
    """
    try:
        print(f"📊 開始分析 Excel/CSV: {file_path}")

        # 讀取檔案內容
        content_text, error = read_excel_content(file_path)

        if error:
            print(f"❌ 讀取失敗: {error}")
            return []

        print(f"✅ 檔案讀取成功，內容長度: {len(content_text)} 字元")

        # 使用 OpenAI API 分析內容
        try:
            redis_svc = get_redis_service() if get_redis_service else None
            prompt_data = redis_svc.get_prompt("excel") if redis_svc else None
            prompt_template = prompt_data["prompt"] if prompt_data else DEFAULT_EXCEL_PROMPT
        except Exception:
            prompt_template = DEFAULT_EXCEL_PROMPT
        prompt = prompt_template.replace("{content_text}", content_text)

        raw_content = chat_completion(
            system_prompt="你是一個專業的資料分析助手，擅長分析表格數據並提取關鍵資訊，提供結構化的分析結果。",
            user_prompt=prompt,
            provider=provider,
            max_tokens=512,
            temperature=0.7
        )

        # 使用統一的解析函數
        result = parse_description_and_tags(raw_content, file_type="Excel/CSV")

        print(f"✅ Excel/CSV 分析完成")

        return result

    except Exception as e:
        print(f"❌ Excel/CSV 分析失敗: {e}")
        import traceback
        traceback.print_exc()
        return []


if __name__ == "__main__":
    # 測試
    test_file = "../../files/test.csv"  # 請替換為實際的測試檔案路徑

    if os.path.exists(test_file):
        tags = analyze_excel(test_file)
        print(f"\n最終標籤: {tags}")
    else:
        print(f"測試檔案不存在: {test_file}")
