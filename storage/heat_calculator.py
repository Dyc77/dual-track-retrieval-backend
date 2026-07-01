"""
Heat Score Calculator

Calculates heat scores for files based on access patterns, file age,
related file access, and time since last access.

升降溫因素:
1. 時間因素：上傳時間、最後存取時間
2. 存取頻率：7天內、30天內存取次數
3. 關聯性：相關檔案存取、標籤搜尋熱度

存取行為 (access_type):
1. semantic_search - 語意搜尋檔案
2. tag_search - 標籤搜尋檔案
3. preview - 檔案預覽
4. download - 檔案下載

自動降溫規則:
- 超過 7 天未存取 → 熱度下降 (heat_score * 0.8)
- 超過 30 天未存取 → 直接設為 COLD 層
"""

import time
import logging
import struct
from datetime import datetime, timedelta
from typing import Tuple, Optional
import redis

from .config import StorageConfig

logger = logging.getLogger(__name__)


class HeatCalculator:
    """Calculate heat scores based on access patterns"""

    def __init__(self,
                 max_access_7d: int = None,
                 max_access_30d: int = None,
                 max_related_access: int = None,
                 max_age_days: int = None):
        """
        Initialize heat calculator

        Args:
            max_access_7d: Max access count for 7-day normalization (default from config)
            max_access_30d: Max access count for 30-day normalization (default from config)
            max_related_access: Max related file access for normalization (default from config)
            max_age_days: Max age in days for normalization (default from config)
        """
        self.MAX_ACCESS_7D = max_access_7d or StorageConfig.MAX_ACCESS_7D
        self.MAX_ACCESS_30D = max_access_30d or StorageConfig.MAX_ACCESS_30D
        self.MAX_RELATED_ACCESS = max_related_access or StorageConfig.MAX_RELATED_ACCESS
        self.MAX_AGE_DAYS = max_age_days or StorageConfig.MAX_AGE_DAYS

        self.WEIGHT_7D = StorageConfig.WEIGHT_ACCESS_7D
        self.WEIGHT_30D = StorageConfig.WEIGHT_ACCESS_30D
        self.WEIGHT_RELATED = StorageConfig.WEIGHT_RELATED
        self.WEIGHT_AGE = StorageConfig.WEIGHT_AGE

        logger.info(f"[HeatCalculator] Initialized with weights: 7d={self.WEIGHT_7D}, "
                   f"30d={self.WEIGHT_30D}, related={self.WEIGHT_RELATED}, age={self.WEIGHT_AGE}")

    def calculate_heat_score(self,
                           access_count_7d: int,
                           access_count_30d: int,
                           related_access_count: int,
                           file_age_days: float) -> float:
        """
        Calculate heat score based on weighted formula

        Args:
            access_count_7d: Number of accesses in last 7 days
            access_count_30d: Number of accesses in last 30 days
            related_access_count: Number of related files accessed
            file_age_days: Days since file upload

        Returns:
            Heat score (0-100)
        """
        # Normalize access counts (cap at max values)
        score_7d = min(access_count_7d / self.MAX_ACCESS_7D, 1.0) * 100
        score_30d = min(access_count_30d / self.MAX_ACCESS_30D, 1.0) * 100
        score_related = min(related_access_count / self.MAX_RELATED_ACCESS, 1.0) * 100

        # Age score: newer files get higher scores
        age_score = max(0, 100 - (file_age_days / self.MAX_AGE_DAYS * 100))

        # Weighted sum
        heat_score = (
            (score_7d * self.WEIGHT_7D) +
            (score_30d * self.WEIGHT_30D) +
            (score_related * self.WEIGHT_RELATED) +
            (age_score * self.WEIGHT_AGE)
        )

        # Clamp to 0-100 range
        heat_score = max(0.0, min(100.0, heat_score))

        logger.debug(f"[HeatCalculator] Calculated heat score: {heat_score:.2f} "
                    f"(7d:{access_count_7d}/{self.MAX_ACCESS_7D}, "
                    f"30d:{access_count_30d}/{self.MAX_ACCESS_30D}, "
                    f"related:{related_access_count}/{self.MAX_RELATED_ACCESS}, "
                    f"age:{file_age_days:.1f}d)")

        return round(heat_score, 2)

    def get_access_counts(self,
                         redis_client: redis.Redis,
                         file_uuid: str,
                         current_time: Optional[float] = None) -> Tuple[int, int]:
        """
        Query access logs for 7-day and 30-day rolling windows

        Args:
            redis_client: Redis client instance
            file_uuid: File UUID
            current_time: Current timestamp (default: now)

        Returns:
            Tuple of (access_count_7d, access_count_30d)
        """
        if current_time is None:
            current_time = time.time()

        access_log_key = f"access_log:{file_uuid}"

        try:
            # Calculate time boundaries
            time_7d_ago = current_time - (7 * 24 * 60 * 60)
            time_30d_ago = current_time - (30 * 24 * 60 * 60)

            # Count accesses in 7-day window
            count_7d = redis_client.zcount(
                access_log_key,
                time_7d_ago,
                current_time
            )

            # Count accesses in 30-day window
            count_30d = redis_client.zcount(
                access_log_key,
                time_30d_ago,
                current_time
            )

            logger.debug(f"[HeatCalculator] Access counts for {file_uuid}: 7d={count_7d}, 30d={count_30d}")
            return (count_7d, count_30d)

        except Exception as e:
            logger.error(f"[HeatCalculator] Error querying access logs: {str(e)}")
            return (0, 0)

    def calculate_related_access_count(self,
                                      redis_service,
                                      file_uuid: str,
                                      similarity_threshold: float = 0.8) -> int:
        """
        Calculate number of related files (similar vectors) that were accessed

        Args:
            redis_service: RedisService instance
            file_uuid: File UUID
            similarity_threshold: Minimum cosine similarity (default: 0.8)

        Returns:
            Count of related files accessed
        """
        try:
            # Get the file's vector
            file_data = redis_service.get_file_data(file_uuid)
            if not file_data or 'vector' not in file_data:
                logger.debug(f"[HeatCalculator] No vector found for {file_uuid}")
                return 0

            file_vector = file_data['vector']

            # Get all files
            all_files = redis_service.list_all_files()

            related_count = 0
            current_time = time.time()
            time_30d_ago = current_time - (30 * 24 * 60 * 60)

            for other_file in all_files:
                # Skip self
                if other_file.get('uuid') == file_uuid:
                    continue

                # Check if other file has vector
                other_vector = other_file.get('vector')
                if not other_vector:
                    continue

                # Calculate cosine similarity
                similarity = self._cosine_similarity(file_vector, other_vector)

                # If similar enough, check if it was accessed in last 30 days
                if similarity >= similarity_threshold:
                    other_uuid = other_file.get('uuid')
                    access_log_key = f"access_log:{other_uuid}"

                    # Check if accessed in last 30 days
                    access_count = redis_service.redis_client.zcount(
                        access_log_key,
                        time_30d_ago,
                        current_time
                    )

                    if access_count > 0:
                        related_count += 1

            logger.debug(f"[HeatCalculator] Found {related_count} related files accessed for {file_uuid}")
            return related_count

        except Exception as e:
            logger.error(f"[HeatCalculator] Error calculating related access: {str(e)}")
            return 0

    def _cosine_similarity(self, vec1: list, vec2: list) -> float:
        """
        Calculate cosine similarity between two vectors

        Args:
            vec1: First vector
            vec2: Second vector

        Returns:
            Cosine similarity (-1 to 1)
        """
        try:
            # Ensure vectors are same length
            if len(vec1) != len(vec2):
                return 0.0

            # Calculate dot product and magnitudes
            dot_product = sum(a * b for a, b in zip(vec1, vec2))
            magnitude1 = sum(a * a for a in vec1) ** 0.5
            magnitude2 = sum(b * b for b in vec2) ** 0.5

            # Avoid division by zero
            if magnitude1 == 0 or magnitude2 == 0:
                return 0.0

            similarity = dot_product / (magnitude1 * magnitude2)
            return similarity

        except Exception as e:
            logger.error(f"[HeatCalculator] Error calculating cosine similarity: {str(e)}")
            return 0.0

    def calculate_file_age_days(self, analysis_time: str) -> float:
        """
        Calculate file age in days from analysis_time

        Args:
            analysis_time: ISO format datetime string

        Returns:
            Age in days (float)
        """
        try:
            upload_time = datetime.fromisoformat(analysis_time)
            age = datetime.now() - upload_time
            return age.total_seconds() / (24 * 60 * 60)

        except Exception as e:
            logger.error(f"[HeatCalculator] Error calculating file age: {str(e)}")
            return 0.0

    def calculate_days_since_last_access(self, last_access_time: str) -> float:
        """
        Calculate days since last access

        Args:
            last_access_time: ISO format datetime string

        Returns:
            Days since last access (float)
        """
        try:
            if not last_access_time:
                return 999.0  # Very long time if no access record

            last_access = datetime.fromisoformat(last_access_time)
            delta = datetime.now() - last_access
            return delta.total_seconds() / (24 * 60 * 60)

        except Exception as e:
            logger.error(f"[HeatCalculator] Error calculating days since last access: {str(e)}")
            return 999.0

    def apply_time_decay(self, heat_score: float, days_since_last_access: float) -> tuple:
        """
        Apply time-based decay to heat score

        Rules:
        - 超過 7 天未存取 → 熱度下降 (heat_score * 0.8)
        - 超過 30 天未存取 → 直接設為 COLD 層 (返回特殊標記)

        Args:
            heat_score: Current heat score
            days_since_last_access: Days since last access

        Returns:
            Tuple of (decayed_heat_score, should_force_cold)
        """
        should_force_cold = False

        if days_since_last_access > 30:
            # 超過 30 天未存取 → 直接設為 COLD
            should_force_cold = True
            decayed_score = min(heat_score * 0.5, 20.0)  # 大幅降低分數
            logger.info(f"[HeatCalculator] File inactive >30 days, forcing COLD tier")

        elif days_since_last_access > 7:
            # 超過 7 天未存取 → 熱度下降 20%
            decay_factor = 0.8
            decayed_score = heat_score * decay_factor
            logger.debug(f"[HeatCalculator] Applied 7-day decay: {heat_score:.2f} -> {decayed_score:.2f}")

        else:
            # 7 天內有存取 → 不衰減
            decayed_score = heat_score

        return (round(decayed_score, 2), should_force_cold)

    def get_last_access_time(self, redis_client: redis.Redis, file_uuid: str) -> Optional[str]:
        """
        Get the last access time from access log

        Args:
            redis_client: Redis client instance
            file_uuid: File UUID

        Returns:
            ISO format datetime string or None
        """
        try:
            access_log_key = f"access_log:{file_uuid}"

            # Get the most recent access (highest score)
            entries = redis_client.zrevrange(access_log_key, 0, 0, withscores=True)

            if entries:
                _, timestamp = entries[0]
                return datetime.fromtimestamp(timestamp).isoformat()

            return None

        except Exception as e:
            logger.error(f"[HeatCalculator] Error getting last access time: {str(e)}")
            return None

    def recalculate_all_heat_scores(self, redis_service) -> dict:
        """
        Recalculate heat scores for all files with time decay

        Args:
            redis_service: RedisService instance

        Returns:
            Dict with statistics
        """
        logger.info("[HeatCalculator] Recalculating heat scores for all files...")

        all_files = redis_service.list_all_files()
        stats = {
            'total_files': len(all_files),
            'updated': 0,
            'errors': 0,
            'avg_heat_score': 0,
            'force_cold_count': 0,
            'decayed_count': 0
        }

        total_heat = 0

        for file_data in all_files:
            try:
                file_uuid = file_data.get('uuid')
                if not file_uuid:
                    continue

                # Get access counts
                access_7d, access_30d = self.get_access_counts(
                    redis_service.redis_client,
                    file_uuid
                )

                # Get related access count
                related_count = self.calculate_related_access_count(
                    redis_service,
                    file_uuid
                )

                # Calculate file age
                analysis_time = file_data.get('analysis_time', datetime.now().isoformat())
                file_age = self.calculate_file_age_days(analysis_time)

                # Calculate base heat score
                base_heat_score = self.calculate_heat_score(
                    access_7d,
                    access_30d,
                    related_count,
                    file_age
                )

                # Apply time decay based on last access time
                last_access_time = file_data.get('last_access_time') or \
                                   self.get_last_access_time(redis_service.redis_client, file_uuid)
                days_since_access = self.calculate_days_since_last_access(last_access_time)
                final_heat_score, should_force_cold = self.apply_time_decay(base_heat_score, days_since_access)

                if should_force_cold:
                    stats['force_cold_count'] += 1
                elif final_heat_score < base_heat_score:
                    stats['decayed_count'] += 1

                # Update Redis
                redis_service.update_heat_score(
                    file_uuid,
                    final_heat_score,
                    access_7d,
                    access_30d,
                    related_count
                )

                stats['updated'] += 1
                total_heat += final_heat_score

            except Exception as e:
                logger.error(f"[HeatCalculator] Error updating file {file_uuid}: {str(e)}")
                stats['errors'] += 1

        if stats['updated'] > 0:
            stats['avg_heat_score'] = round(total_heat / stats['updated'], 2)

        logger.info(f"[HeatCalculator] Recalculation complete: {stats}")
        return stats
