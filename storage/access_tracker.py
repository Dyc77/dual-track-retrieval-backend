"""
Access Tracker

Tracks file access events, updates access logs, and updates heat scores.
只有 preview 和 download 會影響熱度分數。

存取行為類型 (access_type):
1. preview - 檔案預覽 (+5 熱度)
2. download - 檔案下載 (+10 熱度)

熱度計算採用「累加模式」：
- 每次存取增加固定熱度值，而非重新計算
- 上限 100 分
"""

import time
import logging
from typing import Optional, Dict
from datetime import datetime
import redis

from .heat_calculator import HeatCalculator
from .storage_manager import StorageManager
from .config import StorageConfig

logger = logging.getLogger(__name__)

# 存取行為類型定義（只有 preview 和 download 會影響熱度）
ACCESS_TYPES = {
    'preview': {
        'name': '檔案預覽',
        'heat_increment': StorageConfig.HEAT_INCREMENT_PREVIEW,  # +5
        'description': '預覽檔案內容'
    },
    'download': {
        'name': '檔案下載',
        'heat_increment': StorageConfig.HEAT_INCREMENT_DOWNLOAD,  # +10
        'description': '下載檔案'
    }
}


class AccessTracker:
    """Track file access and trigger tier upgrades"""

    def __init__(self,
                 heat_calculator: HeatCalculator,
                 storage_manager: StorageManager,
                 redis_service,
                 upgrade_threshold: Optional[float] = None):
        """
        Initialize access tracker

        Args:
            heat_calculator: HeatCalculator instance
            storage_manager: StorageManager instance
            redis_service: RedisService instance
            upgrade_threshold: Heat score threshold for upgrade (default from config)
        """
        self.heat_calculator = heat_calculator
        self.storage_manager = storage_manager
        self.redis_service = redis_service
        # 升級閾值 = 降級閾值，只要熱度 > 30 且在 COLD 層就升級
        self.upgrade_threshold = upgrade_threshold or StorageConfig.DOWNGRADE_THRESHOLD
        self.access_types = ACCESS_TYPES

        logger.info(f"[AccessTracker] Initialized with upgrade threshold: {self.upgrade_threshold} (same as downgrade)")

    def get_heat_increment(self, access_type: str) -> int:
        """
        Get heat increment for access type

        Args:
            access_type: Type of access (preview or download)

        Returns:
            Heat increment value (0 if access type not recognized)
        """
        if access_type in self.access_types:
            return self.access_types[access_type]['heat_increment']
        return 0  # 不認識的類型不增加熱度

    def track_access(self,
                    file_uuid: str,
                    access_type: str = "preview",
                    auto_upgrade: bool = True) -> bool:
        """
        追蹤檔案存取事件並更新熱度（累加模式）

        只有 preview 和 download 會影響熱度：
        - preview: +5 熱度
        - download: +10 熱度

        Steps:
        1. 記錄存取到 Redis SortedSet
        2. 更新 last_access_time
        3. 累加熱度分數（上限 100）
        4. 更新 access_count_7d 和 access_count_30d
        5. 檢查是否需要從 COLD 升級到 HOT

        Args:
            file_uuid: File UUID
            access_type: Type of access (preview 或 download)
            auto_upgrade: Whether to automatically upgrade if threshold exceeded

        Returns:
            True if tracking successful, False otherwise
        """
        try:
            print(f"\n{'*'*60}")
            print(f"🔥 [AccessTracker.track_access] 開始追蹤存取（累加模式）")
            print(f"{'*'*60}")
            print(f"   - file_uuid: {file_uuid}")
            print(f"   - access_type: {access_type}")
            print(f"   - auto_upgrade: {auto_upgrade}")

            # 取得熱度增量
            heat_increment = self.get_heat_increment(access_type)
            print(f"   - heat_increment: +{heat_increment}")

            if heat_increment == 0:
                print(f"   ⚠️ 不認識的 access_type: {access_type}，不更新熱度")
                return False

            logger.debug(f"[AccessTracker] Tracking access: {file_uuid} ({access_type}, +{heat_increment})")

            # 1. Record access to SortedSet
            access_log_key = f"access_log:{file_uuid}"
            current_time = time.time()

            # 使用唯一的 key 避免覆蓋 (timestamp + access_type)
            access_entry = f"{access_type}:{current_time}"
            self.redis_service.redis_client.zadd(
                access_log_key,
                {access_entry: current_time}
            )
            print(f"   ✅ 已記錄存取到 access_log")

            # Set expiry (31 days)
            self.redis_service.redis_client.expire(
                access_log_key,
                StorageConfig.ACCESS_LOG_TTL
            )

            # 2. Get file data
            file_data = self.redis_service.get_file_data(file_uuid)
            if not file_data:
                print(f"   ❌ 檔案不存在: {file_uuid}")
                logger.warning(f"[AccessTracker] File not found: {file_uuid}")
                return False

            # 3. Update last_access_time in Redis
            new_access_time = datetime.now().isoformat()
            print(f"\n📝 [步驟 3] 更新 last_access_time")
            print(f"   - 新的 last_access_time: {new_access_time}")
            self.redis_service.redis_client.hset(
                f"file:{file_uuid}",
                "last_access_time",
                new_access_time.encode('utf-8')
            )
            print(f"   ✅ last_access_time 已更新到 Redis")

            # 4. 累加熱度分數（累加模式，上限 100）
            current_heat = float(file_data.get('heat_score', StorageConfig.INITIAL_HEAT_SCORE))
            new_heat_score = min(100.0, current_heat + heat_increment)
            new_heat_score = round(new_heat_score, 2)

            print(f"\n📝 [步驟 4] 累加熱度分數")
            print(f"   - 目前熱度: {current_heat}")
            print(f"   - 增加熱度: +{heat_increment}")
            print(f"   - 新熱度: {new_heat_score}")

            # 5. 計算 access_count（用於統計，不影響熱度計算）
            # 注意：此時 access_log 已經包含剛才新增的存取記錄
            access_7d, access_30d = self.heat_calculator.get_access_counts(
                self.redis_service.redis_client,
                file_uuid,
                current_time
            )

            print(f"\n📝 [步驟 5] 更新 Redis")
            print(f"   - new_heat_score: {new_heat_score}")
            print(f"   - access_7d: {access_7d} (應該 >= 1，因為剛記錄了這次存取)")
            print(f"   - access_30d: {access_30d} (應該 >= 1，因為剛記錄了這次存取)")

            update_result = self.redis_service.update_heat_score(
                file_uuid,
                new_heat_score,
                access_7d,
                access_30d,
                0  # related_access_count 不再使用
            )
            print(f"   - update_heat_score 結果: {update_result}")

            logger.info(f"[AccessTracker] Updated heat score for {file_uuid}: {current_heat} -> {new_heat_score} "
                       f"(access_type={access_type}, +{heat_increment})")

            print(f"\n✅ [AccessTracker.track_access] 追蹤完成!")
            print(f"   熱度變化: {current_heat} -> {new_heat_score} (+{heat_increment})")
            print(f"{'*'*60}\n")

            # 6. Check if upgrade needed (COLD -> HOT)
            if auto_upgrade:
                current_tier = file_data.get('storage_tier', 'HOT')
                self.trigger_upgrade_if_needed(file_uuid, current_tier, new_heat_score)

            return True

        except Exception as e:
            print(f"   ❌ 追蹤失敗: {str(e)}")
            logger.error(f"[AccessTracker] Error tracking access: {str(e)}")
            import traceback
            print(f"   詳細錯誤: {traceback.format_exc()}")
            return False

    def trigger_upgrade_if_needed(self,
                                 file_uuid: str,
                                 current_tier: str,
                                 heat_score: float) -> bool:
        """
        Trigger tier upgrade if conditions are met

        Conditions:
        - Current tier is COLD
        - Heat score > upgrade threshold (30)

        Args:
            file_uuid: File UUID
            current_tier: Current storage tier
            heat_score: Current heat score

        Returns:
            True if upgrade triggered, False otherwise
        """
        try:
            print(f"\n🔍 [步驟 6] 檢查是否需要升級")
            print(f"   - 目前層級: {current_tier}")
            print(f"   - 目前熱度: {heat_score}")
            print(f"   - 升級閾值: > {self.upgrade_threshold}")

            if current_tier != "COLD":
                print(f"   ⏭️ 跳過: 檔案已在 HOT 層")
                logger.debug(f"[AccessTracker] File {file_uuid} already HOT, no upgrade needed")
                return False

            # 使用 > 而不是 >= ，與降級條件 <= 30 對應
            if heat_score <= self.upgrade_threshold:
                print(f"   ⏭️ 跳過: 熱度 {heat_score} <= 閾值 {self.upgrade_threshold}")
                logger.debug(f"[AccessTracker] Heat score {heat_score} not above threshold {self.upgrade_threshold}")
                return False

            print(f"   ✅ 符合升級條件！開始升級...")
            logger.info(f"[AccessTracker] Triggering upgrade for {file_uuid} (heat: {heat_score})")

            # Get file data
            file_data = self.redis_service.get_file_data(file_uuid)
            if not file_data:
                print(f"   ❌ 檔案不存在: {file_uuid}")
                logger.error(f"[AccessTracker] File not found: {file_uuid}")
                return False

            s3_key = file_data.get('s3_key', '')
            if not s3_key:
                print(f"   ❌ 找不到 S3 key (COLD 路徑)")
                logger.error(f"[AccessTracker] No S3 key found for COLD file: {file_uuid}")
                return False

            print(f"   📂 COLD 路徑: {s3_key}")

            # Trigger migration to HOT
            new_local_path = self.storage_manager.migrate_to_hot(file_uuid, s3_key)

            if new_local_path:
                # 將絕對路徑轉換為相對路徑存入 DB
                # 例如: C:/.../public/uploads/hot_storage/uuid.jpg -> /uploads/hot_storage/uuid.jpg
                import os
                relative_path = new_local_path
                if 'uploads' in new_local_path:
                    parts = new_local_path.replace('\\', '/').split('/')
                    try:
                        uploads_index = parts.index('uploads')
                        relative_path = '/' + '/'.join(parts[uploads_index:])
                    except ValueError:
                        pass  # 使用原路徑

                # Update Redis with relative path
                self.redis_service.update_storage_tier(
                    file_uuid,
                    "HOT",
                    s3_key="",
                    local_path=relative_path
                )

                print(f"   🎉 升級成功！")
                print(f"   實體路徑: {new_local_path}")
                print(f"   DB 路徑: {relative_path}")
                logger.info(f"[AccessTracker] Upgrade successful: {file_uuid} -> HOT")
                return True
            else:
                print(f"   ❌ 升級失敗")
                logger.error(f"[AccessTracker] Upgrade failed for {file_uuid}")
                return False

        except Exception as e:
            print(f"   ❌ 升級錯誤: {e}")
            logger.error(f"[AccessTracker] Error triggering upgrade: {str(e)}")
            return False

    def batch_track_access(self, file_uuids: list, access_type: str = "batch") -> dict:
        """
        Track access for multiple files in batch

        Args:
            file_uuids: List of file UUIDs
            access_type: Type of access

        Returns:
            Dict with statistics
        """
        stats = {
            'total': len(file_uuids),
            'success': 0,
            'failed': 0,
            'upgraded': 0
        }

        for file_uuid in file_uuids:
            success = self.track_access(file_uuid, access_type)
            if success:
                stats['success'] += 1

                # Check if file was upgraded
                file_data = self.redis_service.get_file_data(file_uuid)
                if file_data and file_data.get('storage_tier') == 'HOT':
                    stats['upgraded'] += 1
            else:
                stats['failed'] += 1

        logger.info(f"[AccessTracker] Batch tracking complete: {stats}")
        return stats

    def cleanup_old_access_logs(self, days_threshold: int = 31) -> int:
        """
        Clean up access logs older than threshold

        Args:
            days_threshold: Delete logs older than this many days

        Returns:
            Number of entries cleaned up
        """
        try:
            logger.info(f"[AccessTracker] Cleaning up access logs older than {days_threshold} days")

            all_files = self.redis_service.list_all_files()
            total_cleaned = 0

            cutoff_time = time.time() - (days_threshold * 24 * 60 * 60)

            for file_data in all_files:
                file_uuid = file_data.get('uuid')
                if not file_uuid:
                    continue

                access_log_key = f"access_log:{file_uuid}"

                # Remove entries older than cutoff
                removed = self.redis_service.redis_client.zremrangebyscore(
                    access_log_key,
                    '-inf',
                    cutoff_time
                )

                if removed > 0:
                    total_cleaned += removed
                    logger.debug(f"[AccessTracker] Cleaned {removed} entries from {file_uuid}")

            logger.info(f"[AccessTracker] Cleanup complete: {total_cleaned} entries removed")
            return total_cleaned

        except Exception as e:
            logger.error(f"[AccessTracker] Error cleaning up access logs: {str(e)}")
            return 0

    def get_access_history(self, file_uuid: str, limit: int = 100) -> list:
        """
        Get access history for a file

        Args:
            file_uuid: File UUID
            limit: Maximum number of entries to return

        Returns:
            List of access records (newest first)
        """
        try:
            access_log_key = f"access_log:{file_uuid}"

            # Get recent accesses with scores (timestamps)
            entries = self.redis_service.redis_client.zrevrange(
                access_log_key,
                0,
                limit - 1,
                withscores=True
            )

            history = []
            for access_type, timestamp in entries:
                history.append({
                    'access_type': access_type.decode('utf-8') if isinstance(access_type, bytes) else access_type,
                    'timestamp': timestamp,
                    'datetime': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(timestamp))
                })

            return history

        except Exception as e:
            logger.error(f"[AccessTracker] Error getting access history: {str(e)}")
            return []
