import json
import re

def fix_tags_format(input_file, output_file=None):
    """
    將 JSON 檔案中的 tags 從 [tag1/tag2/tag3] 格式
    轉換為 ["tag1", "tag2", "tag3"] 格式
    """
    if output_file is None:
        output_file = input_file

    # 讀取檔案內容
    with open(input_file, 'r', encoding='utf-8') as f:
        content = f.read()

    # 使用正則表達式找到所有 tags 欄位並轉換
    # 匹配模式: "tags": [內容]
    def replace_tags(match):
        tags_content = match.group(1).strip()

        # 如果是空的，保持為 []
        if not tags_content:
            return '"tags": []'

        # 分割標籤並加上引號
        tags = tags_content.split('/')
        tags = [tag.strip() for tag in tags if tag.strip()]

        # 轉換為正確的 JSON 格式
        formatted_tags = ', '.join([f'"{tag}"' for tag in tags])
        return f'"tags": [{formatted_tags}]'

    # 替換所有的 tags 欄位
    # 匹配 "tags": [任何非]字元]
    pattern = r'"tags":\s*\[([^\]]*)\]'
    fixed_content = re.sub(pattern, replace_tags, content)

    # 寫回檔案
    with open(output_file, 'w', encoding='utf-8') as f:
        f.write(fixed_content)

    # 驗證 JSON 格式是否正確
    try:
        with open(output_file, 'r', encoding='utf-8') as f:
            json.load(f)
        print(f"✓ 成功修正 tags 格式！")
        print(f"✓ 輸出檔案: {output_file}")
        return True
    except json.JSONDecodeError as e:
        print(f"✗ JSON 格式錯誤: {e}")
        return False

if __name__ == "__main__":
    input_file = r"c:\Users\Xin\Desktop\Dyc Projects\openAI_Paper\evaluation\20260104\analysis_results_manual_20260104.json"

    print(f"正在修正檔案: {input_file}")
    fix_tags_format(input_file)
