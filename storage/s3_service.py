"""
AWS S3 Service Wrapper

Provides a clean interface for S3 operations with retry logic,
error handling, and logging.
"""

import os
import time
import logging
from typing import Optional, Dict, Any
import boto3
from botocore.exceptions import ClientError, NoCredentialsError
from .config import StorageConfig

logger = logging.getLogger(__name__)


class S3Service:
    """AWS S3 operations wrapper with retry logic"""

    def __init__(self,
                 bucket_name: Optional[str] = None,
                 aws_access_key: Optional[str] = None,
                 aws_secret_key: Optional[str] = None,
                 region: Optional[str] = None):
        """
        Initialize S3 service client

        Args:
            bucket_name: S3 bucket name (defaults to config)
            aws_access_key: AWS access key ID (defaults to config)
            aws_secret_key: AWS secret access key (defaults to config)
            region: AWS region (defaults to config)
        """
        self.bucket_name = bucket_name or StorageConfig.S3_BUCKET_NAME
        self.region = region or StorageConfig.AWS_REGION

        # Initialize S3 client
        try:
            self.s3_client = boto3.client(
                's3',
                aws_access_key_id=aws_access_key or StorageConfig.AWS_ACCESS_KEY_ID,
                aws_secret_access_key=aws_secret_key or StorageConfig.AWS_SECRET_ACCESS_KEY,
                region_name=self.region
            )
            logger.info(f"[S3Service] Initialized with bucket: {self.bucket_name}, region: {self.region}")
        except NoCredentialsError:
            logger.error("[S3Service] AWS credentials not found")
            raise

    def upload_file(self,
                    local_path: str,
                    s3_key: str,
                    metadata: Optional[Dict[str, str]] = None) -> bool:
        """
        Upload file to S3 with retry logic

        Args:
            local_path: Path to local file
            s3_key: S3 object key (path in bucket)
            metadata: Optional metadata dict

        Returns:
            True if upload successful, False otherwise
        """
        if not os.path.exists(local_path):
            logger.error(f"[S3Service] File not found: {local_path}")
            return False

        extra_args = {}
        if metadata:
            extra_args['Metadata'] = metadata

        # Retry logic with exponential backoff
        for attempt in range(StorageConfig.S3_MAX_RETRIES):
            try:
                logger.info(f"[S3Service] Uploading {local_path} to s3://{self.bucket_name}/{s3_key} (attempt {attempt + 1})")

                self.s3_client.upload_file(
                    Filename=local_path,
                    Bucket=self.bucket_name,
                    Key=s3_key,
                    ExtraArgs=extra_args if extra_args else None
                )

                logger.info(f"[S3Service] Upload successful: {s3_key}")
                return True

            except ClientError as e:
                error_code = e.response.get('Error', {}).get('Code', 'Unknown')
                logger.warning(f"[S3Service] Upload failed (attempt {attempt + 1}): {error_code} - {str(e)}")

                if attempt < StorageConfig.S3_MAX_RETRIES - 1:
                    delay = StorageConfig.S3_RETRY_DELAY ** attempt
                    logger.info(f"[S3Service] Retrying in {delay} seconds...")
                    time.sleep(delay)
                else:
                    logger.error(f"[S3Service] Upload failed after {StorageConfig.S3_MAX_RETRIES} attempts")
                    return False

            except Exception as e:
                logger.error(f"[S3Service] Unexpected error during upload: {str(e)}")
                return False

        return False

    def download_file(self, s3_key: str, local_path: str) -> bool:
        """
        Download file from S3 with retry logic

        Args:
            s3_key: S3 object key
            local_path: Destination local file path

        Returns:
            True if download successful, False otherwise
        """
        # Create directory if it doesn't exist
        os.makedirs(os.path.dirname(local_path), exist_ok=True)

        # Retry logic with exponential backoff
        for attempt in range(StorageConfig.S3_MAX_RETRIES):
            try:
                logger.info(f"[S3Service] Downloading s3://{self.bucket_name}/{s3_key} to {local_path} (attempt {attempt + 1})")

                self.s3_client.download_file(
                    Bucket=self.bucket_name,
                    Key=s3_key,
                    Filename=local_path
                )

                logger.info(f"[S3Service] Download successful: {s3_key}")
                return True

            except ClientError as e:
                error_code = e.response.get('Error', {}).get('Code', 'Unknown')
                logger.warning(f"[S3Service] Download failed (attempt {attempt + 1}): {error_code} - {str(e)}")

                if error_code == 'NoSuchKey':
                    logger.error(f"[S3Service] File not found in S3: {s3_key}")
                    return False

                if attempt < StorageConfig.S3_MAX_RETRIES - 1:
                    delay = StorageConfig.S3_RETRY_DELAY ** attempt
                    logger.info(f"[S3Service] Retrying in {delay} seconds...")
                    time.sleep(delay)
                else:
                    logger.error(f"[S3Service] Download failed after {StorageConfig.S3_MAX_RETRIES} attempts")
                    return False

            except Exception as e:
                logger.error(f"[S3Service] Unexpected error during download: {str(e)}")
                return False

        return False

    def delete_file(self, s3_key: str) -> bool:
        """
        Delete file from S3

        Args:
            s3_key: S3 object key to delete

        Returns:
            True if deletion successful, False otherwise
        """
        try:
            logger.info(f"[S3Service] Deleting s3://{self.bucket_name}/{s3_key}")

            self.s3_client.delete_object(
                Bucket=self.bucket_name,
                Key=s3_key
            )

            logger.info(f"[S3Service] Deletion successful: {s3_key}")
            return True

        except ClientError as e:
            error_code = e.response.get('Error', {}).get('Code', 'Unknown')
            logger.error(f"[S3Service] Deletion failed: {error_code} - {str(e)}")
            return False

        except Exception as e:
            logger.error(f"[S3Service] Unexpected error during deletion: {str(e)}")
            return False

    def file_exists(self, s3_key: str) -> bool:
        """
        Check if file exists in S3

        Args:
            s3_key: S3 object key

        Returns:
            True if file exists, False otherwise
        """
        try:
            self.s3_client.head_object(
                Bucket=self.bucket_name,
                Key=s3_key
            )
            return True

        except ClientError as e:
            error_code = e.response.get('Error', {}).get('Code', 'Unknown')
            if error_code == '404':
                return False
            logger.warning(f"[S3Service] Error checking file existence: {error_code}")
            return False

        except Exception as e:
            logger.error(f"[S3Service] Unexpected error checking file existence: {str(e)}")
            return False

    def get_file_metadata(self, s3_key: str) -> Optional[Dict[str, Any]]:
        """
        Get file metadata from S3

        Args:
            s3_key: S3 object key

        Returns:
            Metadata dict or None if not found
        """
        try:
            response = self.s3_client.head_object(
                Bucket=self.bucket_name,
                Key=s3_key
            )

            return {
                'size': response.get('ContentLength'),
                'last_modified': response.get('LastModified'),
                'content_type': response.get('ContentType'),
                'metadata': response.get('Metadata', {})
            }

        except ClientError as e:
            error_code = e.response.get('Error', {}).get('Code', 'Unknown')
            logger.warning(f"[S3Service] Failed to get metadata: {error_code}")
            return None

        except Exception as e:
            logger.error(f"[S3Service] Unexpected error getting metadata: {str(e)}")
            return None

    def list_files(self, prefix: str = '', max_keys: int = 1000) -> list:
        """
        List files in S3 bucket with optional prefix

        Args:
            prefix: S3 key prefix for filtering
            max_keys: Maximum number of keys to return

        Returns:
            List of S3 object keys
        """
        try:
            response = self.s3_client.list_objects_v2(
                Bucket=self.bucket_name,
                Prefix=prefix,
                MaxKeys=max_keys
            )

            if 'Contents' not in response:
                return []

            return [obj['Key'] for obj in response['Contents']]

        except ClientError as e:
            error_code = e.response.get('Error', {}).get('Code', 'Unknown')
            logger.error(f"[S3Service] Failed to list files: {error_code}")
            return []

        except Exception as e:
            logger.error(f"[S3Service] Unexpected error listing files: {str(e)}")
            return []

    def get_bucket_size(self, prefix: str = '') -> int:
        """
        Get total size of files in bucket (or with prefix)

        Args:
            prefix: S3 key prefix for filtering

        Returns:
            Total size in bytes
        """
        try:
            response = self.s3_client.list_objects_v2(
                Bucket=self.bucket_name,
                Prefix=prefix
            )

            if 'Contents' not in response:
                return 0

            total_size = sum(obj.get('Size', 0) for obj in response['Contents'])
            return total_size

        except Exception as e:
            logger.error(f"[S3Service] Error calculating bucket size: {str(e)}")
            return 0
