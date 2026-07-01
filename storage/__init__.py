"""
Storage Tiering System for OpenAI Paper Project

This module implements a smart hot-cold storage tiering mechanism that automatically
migrates files between local SSD (HOT) and COLD storage based on access patterns.

Supports two backends:
- "local": Uses local ./cold_storage folder (for testing without AWS)
- "s3": Uses AWS S3 bucket (for production)

Core Components:
- StorageManager: Orchestrates file migrations between tiers
- LocalStorageService: Local folder operations for COLD tier (testing)
- S3Service: AWS S3 operations wrapper (production)
- HeatCalculator: Calculates heat scores based on access patterns
- AccessTracker: Tracks file access and triggers upgrades
- TierScheduler: Scheduled downgrade jobs
- StorageConfig: Configuration management

Usage:
    from storage import (
        StorageConfig,
        create_storage_manager,
        HeatCalculator,
        AccessTracker,
        TierScheduler
    )

    # Create storage manager (auto-selects backend based on STORAGE_BACKEND env var)
    storage_manager = create_storage_manager(redis_client)
"""

from .config import StorageConfig
from .heat_calculator import HeatCalculator
from .storage_manager import StorageManager, create_storage_manager
from .access_tracker import AccessTracker
from .tier_scheduler import TierScheduler
from .local_storage_service import LocalStorageService

# Only import S3Service if boto3 is available
try:
    from .s3_service import S3Service
    _S3_AVAILABLE = True
except ImportError:
    _S3_AVAILABLE = False
    S3Service = None

__all__ = [
    'StorageConfig',
    'StorageManager',
    'create_storage_manager',
    'HeatCalculator',
    'AccessTracker',
    'TierScheduler',
    'LocalStorageService',
    'S3Service',
]

__version__ = '1.1.0'
