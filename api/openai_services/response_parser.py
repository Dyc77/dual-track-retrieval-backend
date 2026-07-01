"""
OpenAI 回應解析工具
提供統一的描述和標籤解析功能
"""

import re


def parse_description_and_tags(raw_content, file_type="file"):
    """
    解析 OpenAI 回應中的描述和標籤

    Args:
        raw_content: OpenAI API 的原始回應內容
        file_type: 檔案類型（用於日誌）

    Returns:
        dict: {
            "description": str,
            "tags": list
        }
    """
    # 列印原始回應供除錯
    print("=" * 60)
    print(f"🤖 OpenAI 原始回應 ({file_type}):")
    print(raw_content)
    print("=" * 60)

    # 使用正則表達式切割描述和標籤區段
    description = ""
    tags = []

    # 嘗試用正則表達式匹配「描述：」和「標籤：」之間的內容
    # 模式：描述區段的各種寫法
    desc_pattern = r'(?:圖片描述|描述|檔案描述|文件描述|簡報描述|資料描述|Description)[：:]\s*\n?(.*?)(?=\n(?:標籤|标签|Tags?)[：:]|\Z)'
    tag_pattern = r'(?:標籤|标签|Tags?)[：:]\s*\n?(.*)'

    # 匹配描述
    desc_match = re.search(desc_pattern, raw_content, re.DOTALL | re.IGNORECASE)
    if desc_match:
        description = desc_match.group(1).strip()
        # 移除列表符號開頭的行
        desc_lines = []
        for line in description.split('\n'):
            line = line.strip()
            if line and not line.startswith(('-', '*', '•', '·', '》', '>', '－', '1.', '2.', '3.')):
                desc_lines.append(line)
        description = ' '.join(desc_lines)
        print(f"✅ 正則匹配到描述: {description[:100]}...")
    else:
        print("⚠️ 正則無法匹配描述")

    # 匹配標籤
    tag_match = re.search(tag_pattern, raw_content, re.DOTALL | re.IGNORECASE)
    if tag_match:
        tag_content = tag_match.group(1).strip()
        # 解析標籤
        for line in tag_content.split('\n'):
            line = line.strip()
            if not line:
                continue
            # 移除列表符號
            tag = line.lstrip('0123456789.＊*、-•·》>－').strip()
            # 處理逗號分隔
            if ',' in tag or '，' in tag:
                sub_tags = tag.replace('，', ',').split(',')
                for sub_tag in sub_tags:
                    sub_tag = sub_tag.strip()
                    if sub_tag and len(sub_tag) > 1 and len(sub_tag) < 50:
                        tags.append(sub_tag)
            elif tag and len(tag) > 1 and len(tag) < 50:
                tags.append(tag)
        print(f"✅ 正則匹配到 {len(tags)} 個標籤")
    else:
        print("⚠️ 正則無法匹配標籤")

    # 錯誤處理：如果解析失敗，嘗試降級處理
    if not description and not tags:
        print(f"⚠️ 警告：無法解析結構化回應，嘗試降級處理")
        # 嘗試將前半部作為描述，後半部作為標籤
        all_lines = [line.strip() for line in raw_content.split('\n') if line.strip()]
        if len(all_lines) > 0:
            # 假設前3行是描述
            description = " ".join(all_lines[:min(3, len(all_lines))])
            # 其餘是標籤
            if len(all_lines) > 3:
                for line in all_lines[3:]:
                    tag = line.lstrip('0123456789.＊*、-•·》>－').strip()
                    if tag and len(tag) > 1:
                        tags.append(tag)

    # 最終檢查
    if not description:
        print(f"⚠️ 警告：描述為空")
        description = f"無法取得{file_type}描述"

    if not tags:
        print(f"⚠️ 警告：標籤為空")
        tags = [file_type]

    # 限制標籤數量
    tags = tags[:5]  # 最多5個標籤

    print(f"✅ 解析結果：")
    print(f"   描述: {description[:100]}{'...' if len(description) > 100 else ''}")
    print(f"   標籤數量: {len(tags)}")
    print(f"   標籤: {tags}")

    return {
        "description": description.strip(),
        "tags": tags
    }
