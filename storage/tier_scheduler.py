"""
Tier Scheduler

Scheduled task runner for automatic tier management. Runs daily at configured
time to migrate files between HOT and COLD tiers based on heat scores.

降級規則（簡化版）:
- heat_score <= 30 → 降級至 COLD 層
- 不需要檢查存取時間，因為持續有存取的檔案熱度不會降到 30 以下

升級規則:
- heat_score > 30 且 storage_tier == COLD → 升級至 HOT 層
- 在存取時自動觸發（下載或預覽）
"""

import json
import logging
from datetime import datetime
from typing import Optional
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from .heat_calculator import HeatCalculator
from .storage_manager import StorageManager
from .config import StorageConfig

logger = logging.getLogger(__name__)


def resolve_file_path(relative_path: str) -> str:
    """
    將 DB 中的相對路徑轉換為實體絕對路徑

    Args:
        relative_path: DB 中儲存的路徑 (可能是相對路徑如 /uploads/hot_storage/uuid.jpg
                       或絕對路徑如 C:/.../uuid.jpg)

    Returns:
        實體檔案的絕對路徑
    """
    import os

    if not relative_path:
        return ''

    # 如果已經是絕對路徑，直接返回
    if os.path.isabs(relative_path) and not relative_path.startswith('/uploads'):
        return relative_path

    # 如果是相對路徑 (/uploads/...)，轉換為絕對路徑
    if relative_path.startswith('/uploads'):
        # 從 STORAGE_HOT_PATH 推導 public 資料夾路徑
        hot_path = StorageConfig.STORAGE_HOT_PATH
        path_parts = hot_path.replace('\\', '/').split('/')

        try:
            public_index = path_parts.index('public')
            public_path = '/'.join(path_parts[:public_index + 1])
            # 組合成絕對路徑
            return os.path.join(public_path, relative_path.lstrip('/'))
        except ValueError:
            # 找不到 public，嘗試用 HOT_PATH 的父目錄
            parent_dir = os.path.dirname(os.path.dirname(hot_path))
            return os.path.join(parent_dir, 'public', relative_path.lstrip('/'))

    return relative_path


class TierScheduler:
    """Scheduled tier downgrade job manager"""

    def __init__(self,
                 heat_calculator: HeatCalculator,
                 storage_manager: StorageManager,
                 redis_service,
                 downgrade_threshold: Optional[float] = None,
                 schedule_time: Optional[str] = None):
        """
        Initialize tier scheduler

        Args:
            heat_calculator: HeatCalculator instance
            storage_manager: StorageManager instance
            redis_service: RedisService instance
            downgrade_threshold: Heat score threshold for downgrade (default from config)
            schedule_time: Schedule time in HH:MM format (default from config)
        """
        self.heat_calculator = heat_calculator
        self.storage_manager = storage_manager
        self.redis_service = redis_service
        self.downgrade_threshold = downgrade_threshold or StorageConfig.DOWNGRADE_THRESHOLD
        self.schedule_time = schedule_time or StorageConfig.DOWNGRADE_SCHEDULE_TIME

        self.scheduler = BackgroundScheduler()
        self.checkpoint_key = "tier_downgrade_checkpoint"

        logger.info(f"[TierScheduler] Initialized with downgrade threshold: {self.downgrade_threshold}, "
                   f"schedule time: {self.schedule_time}")

    def start_scheduler(self):
        """
        Start the background scheduler

        Schedules daily downgrade job at configured time
        """
        try:
            # Parse schedule time (format: "HH:MM")
            hour, minute = map(int, self.schedule_time.split(':'))

            # Add job to scheduler
            self.scheduler.add_job(
                self.run_downgrade_job,
                trigger=CronTrigger(hour=hour, minute=minute),
                id='tier_downgrade_job',
                name='Tier Downgrade Job',
                replace_existing=True,
                max_instances=1  # Prevent concurrent runs
            )

            # Start scheduler
            self.scheduler.start()

            logger.info(f"[TierScheduler] Scheduler started, downgrade job will run daily at {self.schedule_time}")

        except Exception as e:
            logger.error(f"[TierScheduler] Failed to start scheduler: {str(e)}")
            raise

    def stop_scheduler(self):
        """Stop the scheduler"""
        try:
            if self.scheduler.running:
                self.scheduler.shutdown(wait=True)
                logger.info("[TierScheduler] Scheduler stopped")
        except Exception as e:
            logger.error(f"[TierScheduler] Error stopping scheduler: {str(e)}")

    def run_downgrade_job(self, force: bool = False):
        """
        Run the tier downgrade job with time-based decay

        新版降溫規則:
        - 超過 7 天未存取 → 直接設為 COLD 層
        - 超過 1 天未存取 → 熱度 -= 10 × days_since_access
        - 1 天內有存取 → 保持原熱度
        - heat_score <= 30 → 降級至 COLD 層

        Args:
            force: Force run even if already running

        Returns:
            Dict with job statistics
        """
        try:
            job_start_time = datetime.now()
            logger.info(f"[TierScheduler] Starting downgrade job at {job_start_time}")
            print(f"\n{'='*60}")
            print(f"🔄 [TierScheduler] 開始執行降級任務")
            print(f"{'='*60}")

            # Check if job is already running
            if not force and self._is_job_running():
                logger.warning("[TierScheduler] Job already running, skipping")
                return {
                    'status': 'skipped',
                    'reason': 'already_running'
                }

            # Mark job as running
            self._set_job_status('running')

            stats = {
                'total_hot_files': 0,
                'evaluated': 0,
                'downgraded': 0,
                'downgraded_by_threshold': 0,
                'downgraded_by_inactive': 0,  # 因超過 7 天未存取而降級
                'downgraded_by_median': 0,    # 因低於 HOT 層熱度中位數而降級
                'heat_decayed': 0,            # 熱度衰減的檔案數
                'no_change': 0,
                'failed': 0,
                'errors': [],
                'start_time': job_start_time.isoformat(),
                'end_time': None
            }

            # Load checkpoint (for recovery from previous failed run)
            processed = self._load_checkpoint()

            try:
                # 1. Get all HOT files
                hot_files = self.redis_service.get_files_by_tier("HOT")
                stats['total_hot_files'] = len(hot_files)

                logger.info(f"[TierScheduler] Found {len(hot_files)} HOT files")
                print(f"📂 找到 {len(hot_files)} 個 HOT 層檔案")

                # 計算 HOT 層熱度中位數（低於中位數的檔案會被相對降溫）
                median_heat = self._calculate_median_heat(hot_files)
                if median_heat is not None:
                    print(f"📊 HOT 層熱度中位數: {median_heat}")

                # 2. Evaluate each file
                for file_data in hot_files:
                    file_uuid = file_data.get('uuid')
                    if not file_uuid:
                        continue

                    # Skip if already processed in this run
                    if file_uuid in processed:
                        logger.debug(f"[TierScheduler] Skipping already processed file: {file_uuid}")
                        continue

                    try:
                        filename = file_data.get('filename', 'unknown')
                        current_heat_score = float(file_data.get('heat_score', StorageConfig.INITIAL_HEAT_SCORE))

                        print(f"\n📄 處理檔案: {filename}")
                        print(f"   - 目前熱度: {current_heat_score}")

                        stats['evaluated'] += 1

                        # ==================== 新版降級規則 ====================
                        # 1. 計算距離上次存取的天數
                        # 2. 超過 7 天 → 直接降級
                        # 3. 超過 1 天 → 熱度 -= 10 × days，更新 DB，若 <= 30 則降級
                        # 4. 1 天內有存取 → 保持不變

                        should_downgrade = False
                        new_heat_score = current_heat_score
                        # 預設為「很久沒存取」，無存取記錄或無法解析時視為符合中位數降溫條件
                        days_since_access = 999

                        # 取得上次存取時間
                        last_access_str = file_data.get('last_access_time', '')
                        if last_access_str:
                            try:
                                last_access = datetime.fromisoformat(last_access_str)
                                days_since_access = (job_start_time - last_access).days

                                print(f"   - 上次存取: {last_access_str}")
                                print(f"   - 距今天數: {days_since_access} 天")

                                # 規則 1: 超過 7 天未存取 → 直接降級
                                if days_since_access >= StorageConfig.COLD_THRESHOLD_DAYS:
                                    should_downgrade = True
                                    stats['downgraded_by_inactive'] += 1
                                    print(f"   ⚠️ 超過 {StorageConfig.COLD_THRESHOLD_DAYS} 天未存取，直接降級至 COLD")

                                # 規則 2: 超過 1 天未存取 → 熱度衰減
                                elif days_since_access >= 1:
                                    decay = 10 * days_since_access
                                    new_heat_score = max(0, current_heat_score - decay)
                                    print(f"   📉 熱度衰減: {current_heat_score} - (10 × {days_since_access}) = {new_heat_score}")

                                    # 更新 DB 中的熱度
                                    self.redis_service.redis_client.hset(
                                        f"file:{file_uuid}",
                                        "heat_score",
                                        str(new_heat_score).encode('utf-8')
                                    )
                                    stats['heat_decayed'] += 1

                                    # 衰減後熱度 <= 30 → 降級
                                    if new_heat_score <= self.downgrade_threshold:
                                        should_downgrade = True
                                        stats['downgraded_by_threshold'] += 1
                                        print(f"   ⚠️ 衰減後熱度 {new_heat_score} <= {self.downgrade_threshold}，將降級至 COLD")
                                    else:
                                        stats['no_change'] += 1
                                        print(f"   ✅ 衰減後熱度 {new_heat_score} > {self.downgrade_threshold}，保持 HOT")
                                else:
                                    # 1 天內有存取 → 保持原熱度
                                    stats['no_change'] += 1
                                    print(f"   ✅ 1 天內有存取，保持熱度 {current_heat_score}")

                            except (ValueError, TypeError) as e:
                                print(f"   ⚠️ 無法解析存取時間: {e}")
                                if current_heat_score <= self.downgrade_threshold:
                                    should_downgrade = True
                                    stats['downgraded_by_threshold'] += 1
                                else:
                                    stats['no_change'] += 1
                        else:
                            # 沒有存取記錄，使用熱度閾值判斷
                            print(f"   ⚠️ 無存取記錄")
                            if current_heat_score <= self.downgrade_threshold:
                                should_downgrade = True
                                stats['downgraded_by_threshold'] += 1
                                print(f"   ⚠️ 熱度 {current_heat_score} <= {self.downgrade_threshold}，將降級至 COLD")
                            else:
                                stats['no_change'] += 1
                                print(f"   ✅ 熱度 {current_heat_score} > {self.downgrade_threshold}，保持 HOT")

                        # 規則 4: 低於 HOT 層熱度中位數 → 相對降溫
                        # 條件: 尚未決定降級、有中位數、HOT 檔案數 >= 4（避免少量抖動）、非 1 天內存取
                        # 此分支進入時必定已計入一次 no_change，故降級時需扣回
                        if (not should_downgrade and median_heat is not None
                                and len(hot_files) >= 4 and days_since_access >= 1
                                and new_heat_score < median_heat):
                            should_downgrade = True
                            stats['no_change'] -= 1
                            stats['downgraded_by_median'] += 1
                            print(f"   📉 熱度 {new_heat_score} < 中位數 {median_heat}，低於中位數將降級至 COLD")

                        # 3. Execute downgrade if needed
                        if should_downgrade:
                            logger.info(f"[TierScheduler] Downgrading {file_uuid} (heat: {current_heat_score})")

                            if self._execute_downgrade(file_data):
                                stats['downgraded'] += 1
                            else:
                                stats['failed'] += 1
                                stats['errors'].append(f"Migration failed for {file_uuid}")

                        # Mark as processed in checkpoint
                        processed.append(file_uuid)
                        self._save_checkpoint(processed)

                    except Exception as e:
                        stats['failed'] += 1
                        error_msg = f"Error processing {file_uuid}: {str(e)}"
                        stats['errors'].append(error_msg)
                        print(f"   ❌ 處理失敗: {str(e)}")
                        logger.error(f"[TierScheduler] {error_msg}")

                # Clear checkpoint after successful completion
                self._clear_checkpoint()

            except Exception as e:
                logger.error(f"[TierScheduler] Job failed: {str(e)}")
                stats['errors'].append(str(e))

            finally:
                # Mark job as completed
                self._set_job_status('completed')

                job_end_time = datetime.now()
                stats['end_time'] = job_end_time.isoformat()
                stats['duration_seconds'] = (job_end_time - job_start_time).total_seconds()

                print(f"\n{'='*60}")
                print(f"✅ [TierScheduler] 降級任務完成")
                print(f"   - 總檔案數: {stats['total_hot_files']}")
                print(f"   - 已評估: {stats['evaluated']}")
                print(f"   - 已降級: {stats['downgraded']}")
                print(f"   - 因超時降級: {stats['downgraded_by_inactive']}")
                print(f"   - 因低熱度降級: {stats['downgraded_by_threshold']}")
                print(f"   - 因低於中位數降級: {stats['downgraded_by_median']}")
                print(f"   - 熱度衰減: {stats['heat_decayed']}")
                print(f"   - 無變化: {stats['no_change']}")
                print(f"   - 失敗: {stats['failed']}")
                print(f"{'='*60}\n")

                logger.info(f"[TierScheduler] Job completed: {stats}")

            return stats

        except Exception as e:
            logger.error(f"[TierScheduler] Unexpected error in downgrade job: {str(e)}")
            self._set_job_status('failed')
            return {
                'status': 'failed',
                'error': str(e)
            }

    def _execute_downgrade(self, file_data: dict) -> bool:
        """
        執行單一檔案的 HOT -> COLD 降級（搬移實體檔案並更新 Redis）

        Args:
            file_data: 檔案資料 dict（需含 uuid 與 file_path）

        Returns:
            True 若降級成功，否則 False
        """
        file_uuid = file_data.get('uuid')

        db_path = file_data.get('file_path', '')
        if not db_path:
            logger.warning(f"[TierScheduler] No local path for {file_uuid}, skipping")
            print(f"   ❌ 找不到檔案路徑，跳過")
            return False

        # 將相對路徑轉換為絕對路徑
        local_path = resolve_file_path(db_path)
        print(f"   📂 DB 路徑: {db_path}")
        print(f"   📂 實體路徑: {local_path}")

        # Migrate to COLD
        s3_key = self.storage_manager.migrate_to_cold(file_uuid, local_path)

        if s3_key:
            # Update Redis with new tier
            cold_relative_path = f"/uploads/cold_storage/{s3_key}"
            self.redis_service.update_storage_tier(
                file_uuid,
                "COLD",
                s3_key=s3_key,
                local_path=cold_relative_path  # 更新為 COLD 路徑
            )
            print(f"   ✅ 降級成功: HOT -> COLD")
            logger.info(f"[TierScheduler] Downgrade successful: {file_uuid} -> COLD")
            return True

        print(f"   ❌ 降級失敗")
        logger.error(f"[TierScheduler] Migration failed for {file_uuid}")
        return False

    def _calculate_median_heat(self, hot_files: list) -> Optional[float]:
        """
        計算 HOT 層檔案熱度的中位數

        Args:
            hot_files: HOT 層檔案資料 list

        Returns:
            熱度中位數，若無檔案則回傳 None
        """
        import statistics

        scores = [
            float(f.get('heat_score', StorageConfig.INITIAL_HEAT_SCORE))
            for f in hot_files
        ]
        return statistics.median(scores) if scores else None

    def check_capacity_and_trigger_cooling(self) -> dict:
        """
        即時容量觸發降溫

        當 HOT 層使用容量（檔案總大小 / STORAGE_HOT_CAPACITY_MB）達到
        HOT_CAPACITY_TRIGGER_RATIO 時，依「低於中位數」邏輯由最冷的檔案開始降級，
        直到容量回到門檻以下。事件驅動呼叫（新上傳 / 升級到 HOT 之後）。

        Returns:
            Dict 包含 triggered 與相關統計
        """
        try:
            capacity_mb = StorageConfig.STORAGE_HOT_CAPACITY_MB
            trigger_ratio = StorageConfig.HOT_CAPACITY_TRIGGER_RATIO

            # 容量上限 <= 0 視為停用此機制
            if capacity_mb <= 0:
                return {'triggered': False, 'reason': 'capacity_disabled'}

            stats = self.storage_manager.get_storage_stats()
            hot_mb = stats.get('hot_tier', {}).get('total_size_mb', 0)
            ratio_before = hot_mb / capacity_mb

            if ratio_before < trigger_ratio:
                return {
                    'triggered': False,
                    'ratio': round(ratio_before, 4),
                    'hot_mb': hot_mb,
                    'capacity_mb': capacity_mb
                }

            print(f"\n{'='*60}")
            print(f"🔥 [TierScheduler] HOT 層容量 {hot_mb}MB / {capacity_mb}MB "
                  f"= {ratio_before:.1%} >= {trigger_ratio:.0%}，觸發即時降溫")
            print(f"{'='*60}")
            logger.warning(f"[TierScheduler] Capacity trigger fired: ratio={ratio_before:.4f}")

            # 取得 HOT 檔案並計算中位數
            hot_files = self.redis_service.get_files_by_tier("HOT")
            median_heat = self._calculate_median_heat(hot_files)

            result = {
                'triggered': True,
                'ratio_before': round(ratio_before, 4),
                'capacity_mb': capacity_mb,
                'median_heat': median_heat,
                'downgraded': 0,
                'failed': 0
            }

            if median_heat is None:
                result['ratio_after'] = round(ratio_before, 4)
                return result

            # 挑出低於中位數的檔案，依熱度升冪排序（最冷的先降）
            candidates = [
                f for f in hot_files
                if float(f.get('heat_score', StorageConfig.INITIAL_HEAT_SCORE)) < median_heat
            ]
            candidates.sort(
                key=lambda f: float(f.get('heat_score', StorageConfig.INITIAL_HEAT_SCORE))
            )

            current_hot_mb = hot_mb
            for file_data in candidates:
                # 容量已回到門檻以下即停止
                if (current_hot_mb / capacity_mb) < trigger_ratio:
                    break

                heat = float(file_data.get('heat_score', StorageConfig.INITIAL_HEAT_SCORE))
                print(f"\n📄 即時降溫: {file_data.get('filename', 'unknown')} (熱度 {heat})")

                # 估算將釋放的容量（搬移前先記下實體檔案大小）
                import os
                freed_mb = 0
                local_path = resolve_file_path(file_data.get('file_path', ''))
                if local_path and os.path.exists(local_path):
                    freed_mb = os.path.getsize(local_path) / (1024 * 1024)

                if self._execute_downgrade(file_data):
                    result['downgraded'] += 1
                    current_hot_mb = max(0, current_hot_mb - freed_mb)
                else:
                    result['failed'] += 1

            ratio_after = current_hot_mb / capacity_mb
            result['ratio_after'] = round(ratio_after, 4)

            print(f"\n✅ [TierScheduler] 即時降溫完成：降級 {result['downgraded']} 個檔案，"
                  f"容量 {ratio_before:.1%} -> {ratio_after:.1%}")
            logger.info(f"[TierScheduler] Capacity cooling done: {result}")

            return result

        except Exception as e:
            logger.error(f"[TierScheduler] Error in capacity cooling: {str(e)}")
            print(f"❌ 容量觸發降溫錯誤: {e}")
            return {'triggered': False, 'error': str(e)}

    def run_manual_downgrade(self, file_uuid: str) -> bool:
        """
        Manually downgrade a specific file

        Args:
            file_uuid: File UUID to downgrade

        Returns:
            True if successful, False otherwise
        """
        try:
            logger.info(f"[TierScheduler] Manual downgrade requested for {file_uuid}")

            # Get file data
            file_data = self.redis_service.get_file_data(file_uuid)
            if not file_data:
                logger.error(f"[TierScheduler] File not found: {file_uuid}")
                return False

            # Check current tier
            current_tier = file_data.get('storage_tier', 'HOT')
            if current_tier != 'HOT':
                logger.warning(f"[TierScheduler] File {file_uuid} is not HOT (tier: {current_tier})")
                return False

            # Get local path and convert to absolute path
            db_path = file_data.get('file_path', '')
            if not db_path:
                logger.error(f"[TierScheduler] No local path for {file_uuid}")
                return False

            # 將相對路徑轉換為絕對路徑
            local_path = resolve_file_path(db_path)

            # Migrate to COLD
            s3_key = self.storage_manager.migrate_to_cold(file_uuid, local_path)

            if s3_key:
                # Update Redis
                # 計算 COLD 層的相對路徑
                cold_relative_path = f"/uploads/cold_storage/{s3_key}"
                self.redis_service.update_storage_tier(
                    file_uuid,
                    "COLD",
                    s3_key=s3_key,
                    local_path=cold_relative_path  # 更新為 COLD 路徑
                )

                logger.info(f"[TierScheduler] Manual downgrade successful: {file_uuid}")
                print(f"   DB 路徑: {cold_relative_path}")
                return True
            else:
                logger.error(f"[TierScheduler] Manual downgrade failed: {file_uuid}")
                return False

        except Exception as e:
            logger.error(f"[TierScheduler] Error in manual downgrade: {str(e)}")
            return False

    def run_manual_upgrade(self, file_uuid: str) -> bool:
        """
        Manually upgrade a specific file from COLD to HOT

        Args:
            file_uuid: File UUID to upgrade

        Returns:
            True if successful, False otherwise
        """
        try:
            logger.info(f"[TierScheduler] Manual upgrade requested for {file_uuid}")
            print(f"🔼 [TierScheduler] 手動升級請求: {file_uuid}")

            # Get file data
            file_data = self.redis_service.get_file_data(file_uuid)
            if not file_data:
                logger.error(f"[TierScheduler] File not found: {file_uuid}")
                print(f"❌ 檔案不存在: {file_uuid}")
                return False

            # Check current tier
            current_tier = file_data.get('storage_tier', 'HOT')
            if current_tier != 'COLD':
                logger.warning(f"[TierScheduler] File {file_uuid} is not COLD (tier: {current_tier})")
                print(f"⚠️ 檔案不在 COLD 層 (目前: {current_tier})")
                return False

            # Get S3 key or cold path
            s3_key = file_data.get('s3_key', '')

            # Migrate back to HOT
            local_path = self.storage_manager.migrate_to_hot(file_uuid, s3_key)

            if local_path:
                # 將絕對路徑轉換為相對路徑存入 DB
                # 例如: C:/.../public/uploads/hot_storage/uuid.jpg -> /uploads/hot_storage/uuid.jpg
                import os
                relative_path = local_path
                if 'uploads' in local_path:
                    # 找到 uploads 的位置，取其後的部分
                    parts = local_path.replace('\\', '/').split('/')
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

                logger.info(f"[TierScheduler] Manual upgrade successful: {file_uuid}")
                print(f"✅ 升級成功: {file_uuid} → HOT")
                print(f"   實體路徑: {local_path}")
                print(f"   DB 路徑: {relative_path}")
                return True
            else:
                logger.error(f"[TierScheduler] Manual upgrade failed: {file_uuid}")
                print(f"❌ 升級失敗: {file_uuid}")
                return False

        except Exception as e:
            logger.error(f"[TierScheduler] Error in manual upgrade: {str(e)}")
            print(f"❌ 升級錯誤: {e}")
            return False

    def check_and_upgrade_if_needed(self, file_uuid: str, current_heat_score: float) -> bool:
        """
        Check if file should be upgraded and perform upgrade if needed.
        Called after access tracking increases heat score.

        升級條件:
        - 檔案在 COLD 層
        - heat_score > DOWNGRADE_THRESHOLD (30)

        Args:
            file_uuid: File UUID
            current_heat_score: Current heat score after access

        Returns:
            True if upgraded, False otherwise
        """
        try:
            # 只有熱度 > 降級閾值才考慮升級
            if current_heat_score <= self.downgrade_threshold:
                return False

            # Get file data to check tier
            file_data = self.redis_service.get_file_data(file_uuid)
            if not file_data:
                return False

            current_tier = file_data.get('storage_tier', 'HOT')

            # 只有 COLD 層才需要升級
            if current_tier != 'COLD':
                return False

            print(f"\n🔼 [自動升級] 檔案 {file_uuid} 熱度 {current_heat_score} > {self.downgrade_threshold}，觸發升級")
            logger.info(f"[TierScheduler] Auto-upgrade triggered for {file_uuid} (heat: {current_heat_score})")

            return self.run_manual_upgrade(file_uuid)

        except Exception as e:
            logger.error(f"[TierScheduler] Error in check_and_upgrade: {str(e)}")
            return False

    def _is_job_running(self) -> bool:
        """Check if job is currently running"""
        try:
            status = self.redis_service.redis_client.get("tier_downgrade_status")
            return status == b'running'
        except:
            return False

    def _set_job_status(self, status: str):
        """Set job status in Redis"""
        try:
            self.redis_service.redis_client.set(
                "tier_downgrade_status",
                status,
                ex=86400  # Expire after 24 hours
            )
        except Exception as e:
            logger.error(f"[TierScheduler] Error setting job status: {str(e)}")

    def _load_checkpoint(self) -> list:
        """Load checkpoint from Redis"""
        try:
            data = self.redis_service.redis_client.get(self.checkpoint_key)
            if data:
                return json.loads(data)
            return []
        except Exception as e:
            logger.error(f"[TierScheduler] Error loading checkpoint: {str(e)}")
            return []

    def _save_checkpoint(self, processed: list):
        """Save checkpoint to Redis"""
        try:
            self.redis_service.redis_client.set(
                self.checkpoint_key,
                json.dumps(processed),
                ex=7200  # Expire after 2 hours
            )
        except Exception as e:
            logger.error(f"[TierScheduler] Error saving checkpoint: {str(e)}")

    def _clear_checkpoint(self):
        """Clear checkpoint from Redis"""
        try:
            self.redis_service.redis_client.delete(self.checkpoint_key)
            logger.info("[TierScheduler] Checkpoint cleared")
        except Exception as e:
            logger.error(f"[TierScheduler] Error clearing checkpoint: {str(e)}")

    def get_next_run_time(self) -> Optional[datetime]:
        """Get next scheduled run time"""
        try:
            job = self.scheduler.get_job('tier_downgrade_job')
            if job:
                return job.next_run_time
            return None
        except:
            return None

    def get_job_status(self) -> dict:
        """Get current job status"""
        try:
            next_run = self.get_next_run_time()
            status = self.redis_service.redis_client.get("tier_downgrade_status")

            return {
                'scheduler_running': self.scheduler.running if self.scheduler else False,
                'job_status': status.decode('utf-8') if status else 'idle',
                'next_run_time': next_run.isoformat() if next_run else None,
                'schedule': self.schedule_time,
                'downgrade_threshold': self.downgrade_threshold
            }
        except Exception as e:
            logger.error(f"[TierScheduler] Error getting job status: {str(e)}")
            return {}
