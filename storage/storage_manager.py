"""
Storage Manager

Core orchestrator for storage tier operations. Manages file migrations
between local SSD (HOT) and COLD storage (local folder or AWS S3)
with distributed locking and error handling.

Supports two backends:
- "local": Uses local ./cold_storage folder (for testing)
- "s3": Uses AWS S3 bucket (for production)
"""

import os
import time
import shutil
import tempfile
import logging
from typing import Optional, Union
import redis

from .config import StorageConfig

logger = logging.getLogger(__name__)


class StorageManager:
    """Orchestrates storage tier operations"""

    def __init__(self,
                 cold_storage_service,
                 redis_client: redis.Redis,
                 local_base_path: Optional[str] = None,
                 cold_prefix: Optional[str] = None):
        """
        Initialize storage manager

        Args:
            cold_storage_service: S3Service or LocalStorageService instance
            redis_client: Redis client for distributed locking
            local_base_path: Base path for local (HOT) storage
            cold_prefix: Prefix for COLD storage keys
        """
        self.cold_storage_service = cold_storage_service
        self.redis_client = redis_client
        self.local_base_path = local_base_path or StorageConfig.STORAGE_HOT_PATH
        self.cold_prefix = cold_prefix or (StorageConfig.S3_COLD_PREFIX if StorageConfig.is_s3_backend() else '')
        self.is_local_backend = StorageConfig.is_local_backend()

        # Ensure local base path exists
        os.makedirs(self.local_base_path, exist_ok=True)

        backend_type = "Local" if self.is_local_backend else "S3"
        logger.info(f"[StorageManager] Initialized with backend: {backend_type}")
        logger.info(f"[StorageManager] HOT path: {self.local_base_path}")
        if self.is_local_backend:
            logger.info(f"[StorageManager] COLD path: {StorageConfig.STORAGE_COLD_PATH}")
        else:
            logger.info(f"[StorageManager] COLD bucket: s3://{StorageConfig.S3_BUCKET_NAME}/{self.cold_prefix}")

    def migrate_to_cold(self, file_uuid: str, local_path: str) -> Optional[str]:
        """
        Migrate file from HOT (local) to COLD (local folder or S3)

        Steps:
        1. Acquire distributed lock
        2. Upload/Copy to COLD storage
        3. Verify upload
        4. Delete local copy
        5. Release lock

        Args:
            file_uuid: File UUID
            local_path: Current local file path

        Returns:
            Storage key if successful, None otherwise
        """
        lock_key = f"migration_lock:{file_uuid}"
        lock = self.redis_client.lock(
            lock_key,
            timeout=StorageConfig.MIGRATION_LOCK_TIMEOUT,
            blocking_timeout=5
        )

        try:
            # Acquire lock
            if not lock.acquire(blocking=False):
                logger.warning(f"[StorageManager] Could not acquire lock for {file_uuid}, migration in progress")
                return None

            logger.info(f"[StorageManager] Migrating to COLD: {file_uuid}")

            # Check if file exists
            if not os.path.exists(local_path):
                logger.error(f"[StorageManager] Local file not found: {local_path}")
                return None

            # Generate storage key
            file_extension = os.path.splitext(local_path)[1]
            storage_key = f"{self.cold_prefix}{file_uuid}{file_extension}"

            # Upload/Copy to COLD storage
            upload_success = self.cold_storage_service.upload_file(
                local_path=local_path,
                storage_key=storage_key,
                metadata={
                    'file_uuid': file_uuid,
                    'migration_time': str(time.time())
                }
            )

            if not upload_success:
                logger.error(f"[StorageManager] Failed to upload {file_uuid} to COLD storage")
                return None

            # Verify upload
            if not self.cold_storage_service.file_exists(storage_key):
                logger.error(f"[StorageManager] COLD storage upload verification failed for {file_uuid}")
                return None

            # Delete local copy
            try:
                os.remove(local_path)
                logger.info(f"[StorageManager] Deleted local copy: {local_path}")
            except Exception as e:
                logger.warning(f"[StorageManager] Could not delete local file: {str(e)}")
                # Continue anyway, COLD upload was successful

            logger.info(f"[StorageManager] Migration to COLD successful: {file_uuid} -> {storage_key}")
            return storage_key

        except Exception as e:
            logger.error(f"[StorageManager] Error migrating to COLD: {str(e)}")
            return None

        finally:
            # Release lock
            try:
                lock.release()
            except:
                pass

    def migrate_to_hot(self, file_uuid: str, storage_key: str) -> Optional[str]:
        """
        Migrate file from COLD (local folder or S3) to HOT (local)

        Steps:
        1. Acquire distributed lock
        2. Check disk space
        3. Download from COLD storage
        4. Verify download
        5. Delete from COLD storage
        6. Release lock

        Args:
            file_uuid: File UUID
            storage_key: COLD storage key

        Returns:
            Local file path if successful, None otherwise
        """
        lock_key = f"migration_lock:{file_uuid}"
        lock = self.redis_client.lock(
            lock_key,
            timeout=StorageConfig.MIGRATION_LOCK_TIMEOUT,
            blocking_timeout=5
        )

        try:
            # Acquire lock
            if not lock.acquire(blocking=False):
                logger.warning(f"[StorageManager] Could not acquire lock for {file_uuid}, migration in progress")
                return None

            logger.info(f"[StorageManager] Migrating to HOT: {file_uuid}")

            # Check disk space
            if not self._check_disk_space():
                logger.error(f"[StorageManager] Insufficient disk space for migration")
                return None

            # Generate local path
            file_extension = os.path.splitext(storage_key)[1]
            local_path = os.path.join(self.local_base_path, f"{file_uuid}{file_extension}")

            # Download from COLD storage
            download_success = self.cold_storage_service.download_file(
                storage_key=storage_key,
                local_path=local_path
            )

            if not download_success:
                logger.error(f"[StorageManager] Failed to download {file_uuid} from COLD storage")
                return None

            # Verify download
            if not os.path.exists(local_path):
                logger.error(f"[StorageManager] Download verification failed for {file_uuid}")
                return None

            # Delete from COLD storage
            delete_success = self.cold_storage_service.delete_file(storage_key)
            if not delete_success:
                logger.warning(f"[StorageManager] Could not delete COLD file: {storage_key}")
                # Continue anyway, local download was successful

            logger.info(f"[StorageManager] Migration to HOT successful: {file_uuid} -> {local_path}")
            return local_path

        except Exception as e:
            logger.error(f"[StorageManager] Error migrating to HOT: {str(e)}")
            return None

        finally:
            # Release lock
            try:
                lock.release()
            except:
                pass

    def serve_file(self, file_uuid: str, storage_tier: str, path_or_key: str) -> Optional[str]:
        """
        Serve file regardless of storage tier

        For HOT files: Return local path directly
        For COLD files: Download to temp location and return temp path

        Args:
            file_uuid: File UUID
            storage_tier: "HOT" or "COLD"
            path_or_key: Local path (HOT) or storage key (COLD)

        Returns:
            Accessible file path, or None if error
        """
        try:
            if storage_tier == "HOT":
                # File is on local storage
                if os.path.exists(path_or_key):
                    return path_or_key
                else:
                    logger.error(f"[StorageManager] HOT file not found: {path_or_key}")
                    return None

            elif storage_tier == "COLD":
                # File is in COLD storage, download to temp location
                logger.info(f"[StorageManager] Serving COLD file: {file_uuid}")

                # Create temp file
                file_extension = os.path.splitext(path_or_key)[1]
                temp_path = os.path.join(
                    tempfile.gettempdir(),
                    f"cold_serve_{file_uuid}{file_extension}"
                )

                # Download from COLD storage
                download_success = self.cold_storage_service.download_file(
                    storage_key=path_or_key,
                    local_path=temp_path
                )

                if download_success and os.path.exists(temp_path):
                    logger.info(f"[StorageManager] COLD file downloaded to: {temp_path}")
                    return temp_path
                else:
                    logger.error(f"[StorageManager] Failed to serve COLD file: {file_uuid}")
                    return None

            else:
                logger.error(f"[StorageManager] Unknown storage tier: {storage_tier}")
                return None

        except Exception as e:
            logger.error(f"[StorageManager] Error serving file: {str(e)}")
            return None

    def delete_file(self, file_uuid: str, storage_tier: str, path_or_key: str) -> bool:
        """
        Delete file from appropriate storage tier

        Args:
            file_uuid: File UUID
            storage_tier: "HOT" or "COLD"
            path_or_key: Local path (HOT) or storage key (COLD)

        Returns:
            True if deletion successful, False otherwise
        """
        try:
            if storage_tier == "HOT":
                # Delete from local storage
                if os.path.exists(path_or_key):
                    os.remove(path_or_key)
                    logger.info(f"[StorageManager] Deleted HOT file: {path_or_key}")
                    return True
                else:
                    logger.warning(f"[StorageManager] HOT file not found: {path_or_key}")
                    return True  # Already deleted

            elif storage_tier == "COLD":
                # Delete from COLD storage
                success = self.cold_storage_service.delete_file(path_or_key)
                if success:
                    logger.info(f"[StorageManager] Deleted COLD file: {path_or_key}")
                return success

            else:
                logger.error(f"[StorageManager] Unknown storage tier: {storage_tier}")
                return False

        except Exception as e:
            logger.error(f"[StorageManager] Error deleting file: {str(e)}")
            return False

    def _check_disk_space(self, required_mb: Optional[int] = None) -> bool:
        """
        Check if sufficient disk space is available

        Args:
            required_mb: Required space in MB (default: MIN_DISK_SPACE_MB from config)

        Returns:
            True if sufficient space available, False otherwise
        """
        try:
            required_mb = required_mb or StorageConfig.MIN_DISK_SPACE_MB

            # Use shutil.disk_usage for cross-platform compatibility
            usage = shutil.disk_usage(self.local_base_path)
            available_mb = usage.free / (1024 * 1024)

            if available_mb < required_mb:
                logger.warning(f"[StorageManager] Insufficient disk space: {available_mb:.2f}MB available, {required_mb}MB required")
                return False

            return True

        except Exception as e:
            logger.error(f"[StorageManager] Error checking disk space: {str(e)}")
            return True  # Assume OK if check fails

    def get_storage_stats(self) -> dict:
        """
        Get storage statistics

        Returns:
            Dict with storage statistics
        """
        try:
            # HOT storage stats (local)
            total_size_hot = 0
            file_count_hot = 0

            if os.path.exists(self.local_base_path):
                for root, dirs, files in os.walk(self.local_base_path):
                    for file in files:
                        file_path = os.path.join(root, file)
                        if os.path.exists(file_path):
                            total_size_hot += os.path.getsize(file_path)
                            file_count_hot += 1

            # COLD storage stats
            total_size_cold = self.cold_storage_service.get_storage_size(self.cold_prefix)
            file_count_cold = len(self.cold_storage_service.list_files(self.cold_prefix))

            # Disk space
            usage = shutil.disk_usage(self.local_base_path)
            available_space_mb = usage.free / (1024 * 1024)

            return {
                'backend': 'local' if self.is_local_backend else 's3',
                'hot_tier': {
                    'path': self.local_base_path,
                    'file_count': file_count_hot,
                    'total_size_bytes': total_size_hot,
                    'total_size_mb': round(total_size_hot / (1024 * 1024), 2)
                },
                'cold_tier': {
                    'path': StorageConfig.STORAGE_COLD_PATH if self.is_local_backend else f"s3://{StorageConfig.S3_BUCKET_NAME}",
                    'file_count': file_count_cold,
                    'total_size_bytes': total_size_cold,
                    'total_size_mb': round(total_size_cold / (1024 * 1024), 2)
                },
                'disk_space': {
                    'available_mb': round(available_space_mb, 2)
                }
            }

        except Exception as e:
            logger.error(f"[StorageManager] Error getting storage stats: {str(e)}")
            return {}


def create_storage_manager(redis_client: redis.Redis) -> StorageManager:
    """
    Factory function to create StorageManager with correct backend

    Args:
        redis_client: Redis client instance

    Returns:
        Configured StorageManager instance
    """
    if StorageConfig.is_local_backend():
        # Use local storage service
        from .local_storage_service import LocalStorageService
        cold_service = LocalStorageService()
        logger.info("[StorageManager] Using LOCAL backend for COLD storage")
    else:
        # Use S3 service
        from .s3_service import S3Service
        cold_service = S3Service()
        logger.info("[StorageManager] Using S3 backend for COLD storage")

    return StorageManager(
        cold_storage_service=cold_service,
        redis_client=redis_client
    )
