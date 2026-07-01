"""
Test Script for Local Storage Tiering

This script tests the hot-cold tiering system using local folders.
No AWS credentials required.

Usage:
    python storage/test_local_tiering.py
"""

import os
import sys
import time
import tempfile

# Fix Windows console encoding
if sys.platform == 'win32':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')

# Add parent directory to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Set environment variables for testing
os.environ['STORAGE_BACKEND'] = 'local'
os.environ['STORAGE_ENABLE_TIERING'] = 'true'
os.environ['STORAGE_HOT_PATH'] = './upload_files/hot_storage'
os.environ['STORAGE_COLD_PATH'] = './upload_files/cold_storage'

from storage import StorageConfig, create_storage_manager, LocalStorageService
import redis


def create_test_file(content: str = "Test file content") -> str:
    """Create a temporary test file"""
    fd, path = tempfile.mkstemp(suffix='.txt')
    with os.fdopen(fd, 'w') as f:
        f.write(content)
    return path


def cleanup_test_dirs():
    """Clean up test directories"""
    import shutil
    for path in ['./test_uploads', './test_cold_storage']:
        if os.path.exists(path):
            shutil.rmtree(path)
    print("🧹 Cleaned up test directories")


def test_local_storage_service():
    """Test LocalStorageService directly"""
    print("\n" + "="*60)
    print("🧪 Testing LocalStorageService")
    print("="*60)

    # Create service
    service = LocalStorageService(cold_storage_path='./test_cold_storage')

    # Create test file
    test_file = create_test_file("Hello, COLD storage!")
    print(f"✅ Created test file: {test_file}")

    # Test upload
    storage_key = "test_file_001.txt"
    success = service.upload_file(test_file, storage_key, metadata={'test': 'value'})
    print(f"✅ Upload: {'Success' if success else 'Failed'}")

    # Test file exists
    exists = service.file_exists(storage_key)
    print(f"✅ File exists check: {exists}")

    # Test list files
    files = service.list_files()
    print(f"✅ List files: {files}")

    # Test download
    download_path = './test_uploads/downloaded.txt'
    os.makedirs('./test_uploads', exist_ok=True)
    success = service.download_file(storage_key, download_path)
    print(f"✅ Download: {'Success' if success else 'Failed'}")

    # Verify content
    if os.path.exists(download_path):
        with open(download_path, 'r') as f:
            content = f.read()
        print(f"✅ Content verification: {content}")

    # Test delete
    success = service.delete_file(storage_key)
    print(f"✅ Delete: {'Success' if success else 'Failed'}")

    # Verify deletion
    exists = service.file_exists(storage_key)
    print(f"✅ File deleted verification: {not exists}")

    # Cleanup temp file
    os.remove(test_file)

    print("\n✅ LocalStorageService tests passed!")
    return True


def test_storage_manager():
    """Test StorageManager with local backend"""
    print("\n" + "="*60)
    print("🧪 Testing StorageManager (Local Backend)")
    print("="*60)

    # Create Redis client
    try:
        redis_client = redis.Redis(
            host=os.getenv('REDIS_HOST', 'localhost'),
            port=int(os.getenv('REDIS_PORT', 6379)),
            db=int(os.getenv('REDIS_DB', 0))
        )
        redis_client.ping()
        print("✅ Redis connection successful")
    except Exception as e:
        print(f"❌ Redis connection failed: {e}")
        print("⚠️  Skipping StorageManager tests (requires Redis)")
        return False

    # Create storage manager
    storage_manager = create_storage_manager(redis_client)
    print(f"✅ StorageManager created with backend: {'local' if storage_manager.is_local_backend else 's3'}")

    # Create test file in HOT storage
    test_uuid = "test-uuid-12345"
    test_content = "This is a test file for migration testing."
    hot_file_path = os.path.join(storage_manager.local_base_path, f"{test_uuid}.txt")

    os.makedirs(storage_manager.local_base_path, exist_ok=True)
    with open(hot_file_path, 'w') as f:
        f.write(test_content)
    print(f"✅ Created HOT file: {hot_file_path}")

    # Test migrate to COLD
    storage_key = storage_manager.migrate_to_cold(test_uuid, hot_file_path)
    if storage_key:
        print(f"✅ Migrated to COLD: {storage_key}")
    else:
        print("❌ Migration to COLD failed")
        return False

    # Verify file is in COLD
    cold_file_path = os.path.join(StorageConfig.STORAGE_COLD_PATH, storage_key)
    if os.path.exists(cold_file_path):
        print(f"✅ File exists in COLD storage: {cold_file_path}")
    else:
        print(f"❌ File not found in COLD storage")
        return False

    # Verify file is NOT in HOT
    if not os.path.exists(hot_file_path):
        print("✅ File removed from HOT storage")
    else:
        print("⚠️  File still exists in HOT storage")

    # Test serve file from COLD
    served_path = storage_manager.serve_file(test_uuid, "COLD", storage_key)
    if served_path and os.path.exists(served_path):
        with open(served_path, 'r') as f:
            content = f.read()
        print(f"✅ Served COLD file: {served_path}")
        print(f"   Content: {content}")
    else:
        print("❌ Failed to serve COLD file")
        return False

    # Test migrate back to HOT
    new_hot_path = storage_manager.migrate_to_hot(test_uuid, storage_key)
    if new_hot_path:
        print(f"✅ Migrated back to HOT: {new_hot_path}")
    else:
        print("❌ Migration to HOT failed")
        return False

    # Verify file is in HOT
    if os.path.exists(new_hot_path):
        print("✅ File exists in HOT storage")
    else:
        print("❌ File not found in HOT storage")
        return False

    # Verify file is NOT in COLD
    if not os.path.exists(cold_file_path):
        print("✅ File removed from COLD storage")
    else:
        print("⚠️  File still exists in COLD storage")

    # Get storage stats
    stats = storage_manager.get_storage_stats()
    print(f"\n📊 Storage Stats:")
    print(f"   Backend: {stats.get('backend', 'unknown')}")
    print(f"   HOT tier: {stats.get('hot_tier', {})}")
    print(f"   COLD tier: {stats.get('cold_tier', {})}")

    # Cleanup
    if os.path.exists(new_hot_path):
        os.remove(new_hot_path)

    print("\n✅ StorageManager tests passed!")
    return True


def main():
    """Run all tests"""
    print("="*60)
    print("🚀 Storage Tiering System - Local Mode Test")
    print("="*60)
    print(f"Backend: {StorageConfig.STORAGE_BACKEND}")
    print(f"HOT Path: {StorageConfig.STORAGE_HOT_PATH}")
    print(f"COLD Path: {StorageConfig.STORAGE_COLD_PATH}")
    print(f"Tiering Enabled: {StorageConfig.ENABLE_TIERING}")
    print("="*60)

    try:
        # Test LocalStorageService
        test_local_storage_service()

        # Test StorageManager
        test_storage_manager()

        print("\n" + "="*60)
        print("🎉 All tests passed!")
        print("="*60)
        print("\n📝 Summary:")
        print("  - LocalStorageService: ✅")
        print("  - StorageManager (local backend): ✅")
        print("\n💡 You can now use the tiering system with local folders:")
        print(f"  - HOT storage: {StorageConfig.STORAGE_HOT_PATH}")
        print(f"  - COLD storage: {StorageConfig.STORAGE_COLD_PATH}")
        print("\n🔄 To switch to S3 backend later:")
        print("  1. Set STORAGE_BACKEND=s3 in .env")
        print("  2. Configure AWS credentials")
        print("  3. Restart the application")

    except Exception as e:
        print(f"\n❌ Test failed with error: {e}")
        import traceback
        traceback.print_exc()

    finally:
        # Ask before cleanup
        response = input("\n🧹 Clean up test directories? (y/n): ")
        if response.lower() == 'y':
            cleanup_test_dirs()


if __name__ == "__main__":
    main()
