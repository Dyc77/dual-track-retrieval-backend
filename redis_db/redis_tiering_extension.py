"""
Redis Service 分層儲存擴充模組

此檔案包含需要加入 RedisService 類別的分層儲存相關方法。
請將這些方法複製到 redis_service.py 的 RedisService 類別中。
"""

from datetime import datetime
from typing import List, Dict, Any
import json


# ==================== 以下方法應加入 RedisService 類別 ====================

def update_storage_tier(self,
                       file_uuid: str,
                       new_tier: str,
                       s3_key: str = "",
                       local_path: str = "") -> bool:
    """
    更新儲存層級及相關欄位

    Args:
        file_uuid: 檔案 UUID
        new_tier: 新的儲存層級 ("HOT" 或 "COLD")
        s3_key: S3 物件鍵值（COLD 時使用）
        local_path: 本地檔案路徑（HOT 時使用）

    Returns:
        更新是否成功
    """
    try:
        file_key = self.generate_file_key(file_uuid)

        # 檢查檔案是否存在
        if not self.redis_client.exists(file_key):
            print(f"❌ 檔案不存在: {file_uuid}")
            return False

        # 獲取當前層級
        current_tier_bytes = self.redis_client.hget(file_key, "storage_tier")
        current_tier = current_tier_bytes.decode('utf-8') if current_tier_bytes else "HOT"

        # 記錄轉移歷史
        transition = {
            "from": current_tier,
            "to": new_tier,
            "timestamp": datetime.now().isoformat()
        }

        # 更新 Redis
        self.redis_client.hset(file_key, "storage_tier", new_tier.encode('utf-8'))
        self.redis_client.hset(file_key, "s3_key", s3_key.encode('utf-8'))

        if local_path:
            self.redis_client.hset(file_key, "file_path", local_path.encode('utf-8'))

        # 更新轉移歷史
        history_bytes = self.redis_client.hget(file_key, "tier_transition_history")
        history = json.loads(history_bytes.decode('utf-8') if history_bytes else "[]")
        history.append(transition)
        self.redis_client.hset(file_key, "tier_transition_history", json.dumps(history).encode('utf-8'))

        print(f"✅ 更新儲存層級成功: {file_uuid} ({current_tier} -> {new_tier})")
        return True

    except Exception as e:
        print(f"❌ 更新儲存層級失敗: {e}")
        return False


def update_heat_score(self,
                     file_uuid: str,
                     heat_score: float,
                     access_count_7d: int,
                     access_count_30d: int,
                     related_access_count: int) -> bool:
    """
    更新熱度分數及存取計數

    Args:
        file_uuid: 檔案 UUID
        heat_score: 新的熱度分數
        access_count_7d: 7天內存取次數
        access_count_30d: 30天內存取次數
        related_access_count: 相關檔案存取次數

    Returns:
        更新是否成功
    """
    try:
        file_key = self.generate_file_key(file_uuid)

        # 檢查檔案是否存在
        if not self.redis_client.exists(file_key):
            print(f"❌ 檔案不存在: {file_uuid}")
            return False

        # 更新所有欄位
        self.redis_client.hset(file_key, "heat_score", str(heat_score).encode('utf-8'))
        self.redis_client.hset(file_key, "access_count_7d", str(access_count_7d).encode('utf-8'))
        self.redis_client.hset(file_key, "access_count_30d", str(access_count_30d).encode('utf-8'))
        self.redis_client.hset(file_key, "related_access_count", str(related_access_count).encode('utf-8'))
        self.redis_client.hset(file_key, "last_access_time", datetime.now().isoformat().encode('utf-8'))

        print(f"✅ 更新熱度分數成功: {file_uuid} (heat_score: {heat_score})")
        return True

    except Exception as e:
        print(f"❌ 更新熱度分數失敗: {e}")
        return False


def get_files_by_tier(self, tier: str) -> List[Dict[str, Any]]:
    """
    取得特定層級的所有檔案

    Args:
        tier: 儲存層級 ("HOT" 或 "COLD")

    Returns:
        檔案資料列表
    """
    try:
        all_files = self.list_all_files()
        return [f for f in all_files if f.get('storage_tier') == tier]

    except Exception as e:
        print(f"❌ 取得檔案列表失敗: {e}")
        return []


# ==================== 使用說明 ====================
"""
將以上三個方法加入 redis_db/redis_service.py 的 RedisService 類別中。

加入位置建議：
- 在 update_file_tags() 方法之後
- 在 __del__() 方法之前

完整實作步驟：
1. 打開 redis_db/redis_service.py
2. 找到 RedisService 類別
3. 將上述三個方法複製到類別中（注意縮排）
4. 確保 import json 已經存在於文件頂部
5. 保存檔案
"""
