"""
Local Storage Service

Provides file operations for local COLD storage (./cold_storage).
This is an alternative to S3Service for testing without AWS.
Interface is compatible with S3Service for easy switching.
"""

import os
import shutil
import logging
from typing import Optional, Dict, Any

from .config import StorageConfig

logger = logging.getLogger(__name__)


class LocalStorageService:
    """Local file storage service (S3-compatible interface)"""

    def __init__(self, cold_storage_path: Optional[str] = None):
        """
        Initialize local storage service

        Args:
            cold_storage_path: Path for COLD storage (defaults to config)
        """
        self.cold_storage_path = cold_storage_path or StorageConfig.STORAGE_COLD_PATH

        # Ensure cold storage directory exists
        os.makedirs(self.cold_storage_path, exist_ok=True)

        logger.info(f"[LocalStorageService] Initialized with cold path: {self.cold_storage_path}")

    def _get_full_path(self, storage_key: str) -> str:
        """Get full local path from storage key"""
        return os.path.join(self.cold_storage_path, storage_key)

    def upload_file(self,
                    local_path: str,
                    storage_key: str,
                    metadata: Optional[Dict[str, str]] = None) -> bool:
        """
        Copy file to COLD storage

        Args:
            local_path: Source file path (from HOT storage)
            storage_key: Destination key (relative path in cold storage)
            metadata: Optional metadata (stored as .meta file)

        Returns:
            True if successful, False otherwise
        """
        try:
            if not os.path.exists(local_path):
                logger.error(f"[LocalStorageService] Source file not found: {local_path}")
                return False

            dest_path = self._get_full_path(storage_key)

            # Create destination directory if needed
            os.makedirs(os.path.dirname(dest_path), exist_ok=True)

            # Copy file
            shutil.copy2(local_path, dest_path)

            logger.info(f"[LocalStorageService] Copied {local_path} to {dest_path}")

            # Save metadata if provided
            if metadata:
                self._save_metadata(storage_key, metadata)

            return True

        except Exception as e:
            logger.error(f"[LocalStorageService] Upload failed: {str(e)}")
            return False

    def download_file(self, storage_key: str, local_path: str) -> bool:
        """
        Copy file from COLD storage to HOT storage

        Args:
            storage_key: Source key in cold storage
            local_path: Destination local path

        Returns:
            True if successful, False otherwise
        """
        try:
            src_path = self._get_full_path(storage_key)

            if not os.path.exists(src_path):
                logger.error(f"[LocalStorageService] File not found in cold storage: {storage_key}")
                return False

            # Create destination directory if needed
            os.makedirs(os.path.dirname(local_path), exist_ok=True)

            # Copy file
            shutil.copy2(src_path, local_path)

            logger.info(f"[LocalStorageService] Copied {src_path} to {local_path}")
            return True

        except Exception as e:
            logger.error(f"[LocalStorageService] Download failed: {str(e)}")
            return False

    def delete_file(self, storage_key: str) -> bool:
        """
        Delete file from COLD storage

        Args:
            storage_key: Key of file to delete

        Returns:
            True if successful, False otherwise
        """
        try:
            file_path = self._get_full_path(storage_key)

            if os.path.exists(file_path):
                os.remove(file_path)
                logger.info(f"[LocalStorageService] Deleted: {file_path}")

            # Also delete metadata file if exists
            meta_path = file_path + '.meta'
            if os.path.exists(meta_path):
                os.remove(meta_path)

            return True

        except Exception as e:
            logger.error(f"[LocalStorageService] Delete failed: {str(e)}")
            return False

    def file_exists(self, storage_key: str) -> bool:
        """
        Check if file exists in COLD storage

        Args:
            storage_key: Key to check

        Returns:
            True if exists, False otherwise
        """
        file_path = self._get_full_path(storage_key)
        return os.path.exists(file_path)

    def get_file_metadata(self, storage_key: str) -> Optional[Dict[str, Any]]:
        """
        Get file metadata

        Args:
            storage_key: Storage key

        Returns:
            Metadata dict or None
        """
        try:
            file_path = self._get_full_path(storage_key)

            if not os.path.exists(file_path):
                return None

            stat = os.stat(file_path)
            metadata = {
                'size': stat.st_size,
                'last_modified': stat.st_mtime,
                'metadata': {}
            }

            # Load custom metadata if exists
            meta_path = file_path + '.meta'
            if os.path.exists(meta_path):
                import json
                with open(meta_path, 'r') as f:
                    metadata['metadata'] = json.load(f)

            return metadata

        except Exception as e:
            logger.error(f"[LocalStorageService] Error getting metadata: {str(e)}")
            return None

    def list_files(self, prefix: str = '', max_keys: int = 1000) -> list:
        """
        List files in COLD storage

        Args:
            prefix: Key prefix for filtering
            max_keys: Maximum number of keys to return

        Returns:
            List of storage keys
        """
        try:
            files = []
            for root, dirs, filenames in os.walk(self.cold_storage_path):
                for filename in filenames:
                    # Skip metadata files
                    if filename.endswith('.meta'):
                        continue

                    full_path = os.path.join(root, filename)
                    rel_path = os.path.relpath(full_path, self.cold_storage_path)

                    # Convert to forward slashes for consistency
                    storage_key = rel_path.replace('\\', '/')

                    if storage_key.startswith(prefix):
                        files.append(storage_key)

                        if len(files) >= max_keys:
                            return files

            return files

        except Exception as e:
            logger.error(f"[LocalStorageService] Error listing files: {str(e)}")
            return []

    def get_storage_size(self, prefix: str = '') -> int:
        """
        Get total size of files in COLD storage

        Args:
            prefix: Key prefix for filtering

        Returns:
            Total size in bytes
        """
        try:
            total_size = 0

            for root, dirs, filenames in os.walk(self.cold_storage_path):
                for filename in filenames:
                    if filename.endswith('.meta'):
                        continue

                    full_path = os.path.join(root, filename)
                    rel_path = os.path.relpath(full_path, self.cold_storage_path)
                    storage_key = rel_path.replace('\\', '/')

                    if storage_key.startswith(prefix):
                        total_size += os.path.getsize(full_path)

            return total_size

        except Exception as e:
            logger.error(f"[LocalStorageService] Error calculating storage size: {str(e)}")
            return 0

    def _save_metadata(self, storage_key: str, metadata: Dict[str, str]):
        """Save metadata to .meta file"""
        try:
            import json
            meta_path = self._get_full_path(storage_key) + '.meta'
            with open(meta_path, 'w') as f:
                json.dump(metadata, f)
        except Exception as e:
            logger.warning(f"[LocalStorageService] Could not save metadata: {str(e)}")
