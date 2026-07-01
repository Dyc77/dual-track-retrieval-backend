"""
Storage Configuration Management

Centralized configuration for the storage tiering system.
Loads settings from environment variables with sensible defaults.
"""

import os
from dotenv import load_dotenv

# Load environment variables
load_dotenv()


class StorageConfig:
    """Configuration class for storage tiering system"""

    # Storage Backend: "local" or "s3"
    # - "local": Use local folders (HOT: ./uploads, COLD: ./cold_storage)
    # - "s3": Use AWS S3 for COLD tier
    STORAGE_BACKEND = os.getenv('STORAGE_BACKEND', 'local')

    # AWS S3 Configuration (only used when STORAGE_BACKEND = "s3")
    AWS_ACCESS_KEY_ID = os.getenv('AWS_ACCESS_KEY_ID')
    AWS_SECRET_ACCESS_KEY = os.getenv('AWS_SECRET_ACCESS_KEY')
    AWS_REGION = os.getenv('AWS_REGION', 'us-west-2')
    S3_BUCKET_NAME = os.getenv('S3_BUCKET_NAME', 'openai-paper-cold-storage')
    S3_COLD_PREFIX = os.getenv('S3_COLD_PREFIX', 'cold/')

    # Local Storage Configuration
    STORAGE_HOT_PATH = os.getenv('STORAGE_HOT_PATH', './upload_files/hot_storage')
    STORAGE_COLD_PATH = os.getenv('STORAGE_COLD_PATH', './upload_files/cold_storage')

    # Tiering Feature Toggle
    ENABLE_TIERING = os.getenv('STORAGE_ENABLE_TIERING', 'false').lower() == 'true'

    # Heat Score Thresholds (0-100)
    UPGRADE_THRESHOLD = float(os.getenv('STORAGE_UPGRADE_THRESHOLD', '60'))
    DOWNGRADE_THRESHOLD = float(os.getenv('STORAGE_DOWNGRADE_THRESHOLD', '30'))

    # Scheduler Configuration
    DOWNGRADE_SCHEDULE_TIME = os.getenv('STORAGE_DOWNGRADE_SCHEDULE', '02:00')

    # Heat Score Calculation Weights
    WEIGHT_ACCESS_7D = float(os.getenv('HEAT_WEIGHT_ACCESS_7D', '0.40'))
    WEIGHT_ACCESS_30D = float(os.getenv('HEAT_WEIGHT_ACCESS_30D', '0.30'))
    WEIGHT_RELATED = float(os.getenv('HEAT_WEIGHT_RELATED', '0.20'))
    WEIGHT_AGE = float(os.getenv('HEAT_WEIGHT_AGE', '0.10'))

    # Heat Score Normalization Constants
    MAX_ACCESS_7D = int(os.getenv('HEAT_MAX_ACCESS_7D', '10'))
    MAX_ACCESS_30D = int(os.getenv('HEAT_MAX_ACCESS_30D', '30'))
    MAX_RELATED_ACCESS = int(os.getenv('HEAT_MAX_RELATED_ACCESS', '5'))
    MAX_AGE_DAYS = int(os.getenv('HEAT_MAX_AGE_DAYS', '365'))

    # S3 Operation Settings
    S3_UPLOAD_TIMEOUT = int(os.getenv('S3_UPLOAD_TIMEOUT', '300'))  # 5 minutes
    S3_DOWNLOAD_TIMEOUT = int(os.getenv('S3_DOWNLOAD_TIMEOUT', '300'))
    S3_MAX_RETRIES = int(os.getenv('S3_MAX_RETRIES', '3'))
    S3_RETRY_DELAY = int(os.getenv('S3_RETRY_DELAY', '2'))  # seconds

    # Migration Settings
    MIGRATION_LOCK_TIMEOUT = int(os.getenv('MIGRATION_LOCK_TIMEOUT', '300'))  # 5 minutes
    MIN_DISK_SPACE_MB = int(os.getenv('MIN_DISK_SPACE_MB', '100'))

    # Access Log Settings
    ACCESS_LOG_TTL = int(os.getenv('ACCESS_LOG_TTL', '2678400'))  # 31 days in seconds

    # ==================== 熱度增減設定 ====================
    # 初始熱度分數
    INITIAL_HEAT_SCORE = float(os.getenv('HEAT_INITIAL_SCORE', '50'))

    # 存取類型熱度增量
    HEAT_INCREMENT_PREVIEW = int(os.getenv('HEAT_INCREMENT_PREVIEW', '5'))   # 預覽 +5
    HEAT_INCREMENT_DOWNLOAD = int(os.getenv('HEAT_INCREMENT_DOWNLOAD', '10'))  # 下載 +10

    # 熱度衰減設定
    HEAT_DECAY_DAILY = int(os.getenv('HEAT_DECAY_DAILY', '10'))  # 每天 -10
    COLD_THRESHOLD_DAYS = int(os.getenv('COLD_THRESHOLD_DAYS', '7'))  # 超過 7 天未存取直接變 COLD

    # ==================== HOT 層容量設定 ====================
    # HOT 層容量上限（MB）與即時觸發降溫比例
    # 當 HOT 層檔案總大小 / 容量上限 >= 觸發比例時，事件驅動立即降溫
    STORAGE_HOT_CAPACITY_MB = float(os.getenv('STORAGE_HOT_CAPACITY_MB', '1024'))
    HOT_CAPACITY_TRIGGER_RATIO = float(os.getenv('STORAGE_HOT_CAPACITY_TRIGGER', '0.70'))

    @classmethod
    def is_local_backend(cls):
        """Check if using local storage backend"""
        return cls.STORAGE_BACKEND.lower() == 'local'

    @classmethod
    def is_s3_backend(cls):
        """Check if using S3 storage backend"""
        return cls.STORAGE_BACKEND.lower() == 's3'

    @classmethod
    def validate(cls):
        """Validate configuration settings"""
        errors = []

        # Validate S3 config only when using S3 backend
        if cls.ENABLE_TIERING and cls.is_s3_backend():
            if not cls.AWS_ACCESS_KEY_ID:
                errors.append("AWS_ACCESS_KEY_ID is required when using S3 backend")
            if not cls.AWS_SECRET_ACCESS_KEY:
                errors.append("AWS_SECRET_ACCESS_KEY is required when using S3 backend")
            if not cls.S3_BUCKET_NAME:
                errors.append("S3_BUCKET_NAME is required when using S3 backend")

        if cls.UPGRADE_THRESHOLD < 0 or cls.UPGRADE_THRESHOLD > 100:
            errors.append("UPGRADE_THRESHOLD must be between 0 and 100")
        if cls.DOWNGRADE_THRESHOLD < 0 or cls.DOWNGRADE_THRESHOLD > 100:
            errors.append("DOWNGRADE_THRESHOLD must be between 0 and 100")

        if cls.UPGRADE_THRESHOLD <= cls.DOWNGRADE_THRESHOLD:
            errors.append("UPGRADE_THRESHOLD must be greater than DOWNGRADE_THRESHOLD")

        # Validate weights sum to 1.0
        total_weight = cls.WEIGHT_ACCESS_7D + cls.WEIGHT_ACCESS_30D + cls.WEIGHT_RELATED + cls.WEIGHT_AGE
        if abs(total_weight - 1.0) > 0.01:
            errors.append(f"Heat score weights must sum to 1.0 (current: {total_weight})")

        if errors:
            raise ValueError("Configuration validation failed:\n" + "\n".join(errors))

        return True

    @classmethod
    def get_config_summary(cls):
        """Get configuration summary for logging"""
        return {
            "tiering_enabled": cls.ENABLE_TIERING,
            "upgrade_threshold": cls.UPGRADE_THRESHOLD,
            "downgrade_threshold": cls.DOWNGRADE_THRESHOLD,
            "weights": {
                "access_7d": cls.WEIGHT_ACCESS_7D,
                "access_30d": cls.WEIGHT_ACCESS_30D,
                "related": cls.WEIGHT_RELATED,
                "age": cls.WEIGHT_AGE
            },
            "storage_backend": cls.STORAGE_BACKEND,
            "hot_path": cls.STORAGE_HOT_PATH,
            "cold_path": cls.STORAGE_COLD_PATH if cls.is_local_backend() else f"s3://{cls.S3_BUCKET_NAME}",
            "schedule_time": cls.DOWNGRADE_SCHEDULE_TIME,
            "hot_capacity_mb": cls.STORAGE_HOT_CAPACITY_MB,
            "hot_capacity_trigger_ratio": cls.HOT_CAPACITY_TRIGGER_RATIO
        }


# Validate configuration on import
if StorageConfig.ENABLE_TIERING:
    try:
        StorageConfig.validate()
        print(f"[StorageConfig] Configuration validated successfully")
        print(f"[StorageConfig] Tiering enabled: {StorageConfig.ENABLE_TIERING}")
    except ValueError as e:
        print(f"[StorageConfig] Warning: {e}")
