"""
Migration Script for Existing Files

This script adds tiering-related fields to existing files in Redis.
Run this before enabling the tiering feature.
"""

import sys
import os
import json
from datetime import datetime
from typing import Dict, List

# Fix Windows console encoding
if sys.platform == 'win32':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')

# Add parent directory to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from redis_db.redis_service import RedisService


class FileStorageMigration:
    """Migrate existing files to support tiering"""

    def __init__(self, redis_service: RedisService, dry_run: bool = True):
        """
        Initialize migration

        Args:
            redis_service: RedisService instance
            dry_run: If True, only simulate migration without making changes
        """
        self.redis_service = redis_service
        self.dry_run = dry_run
        self.stats = {
            'total_files': 0,
            'migrated': 0,
            'skipped': 0,
            'errors': 0,
            'error_details': []
        }

    def migrate_all_files(self) -> Dict:
        """
        Add tiering fields to all existing files

        Returns:
            Migration statistics
        """
        print("="*60)
        print("🔄 開始遷移現有檔案至分層儲存系統")
        print("="*60)
        print(f"模式: {'模擬執行 (Dry Run)' if self.dry_run else '實際執行'}")
        print()

        try:
            # Get all files
            all_files = self.redis_service.list_all_files()
            self.stats['total_files'] = len(all_files)

            print(f"📊 找到 {self.stats['total_files']} 個檔案")
            print()

            for i, file_data in enumerate(all_files, 1):
                file_uuid = file_data.get('uuid')
                filename = file_data.get('filename', 'Unknown')

                print(f"[{i}/{self.stats['total_files']}] 處理: {filename} ({file_uuid})")

                try:
                    # Check if already has tiering fields
                    if self._has_tiering_fields(file_data):
                        print(f"  ✅ 已有分層欄位，跳過")
                        self.stats['skipped'] += 1
                        continue

                    # Add tiering fields
                    success = self._add_tiering_fields(file_uuid, file_data)

                    if success:
                        self.stats['migrated'] += 1
                        print(f"  ✅ 遷移成功")
                    else:
                        self.stats['errors'] += 1
                        print(f"  ❌ 遷移失敗")

                except Exception as e:
                    self.stats['errors'] += 1
                    error_msg = f"Error processing {file_uuid}: {str(e)}"
                    self.stats['error_details'].append(error_msg)
                    print(f"  ❌ 錯誤: {str(e)}")

                print()

        except Exception as e:
            print(f"❌ 遷移過程發生錯誤: {str(e)}")
            import traceback
            traceback.print_exc()

        # Print summary
        self._print_summary()

        return self.stats

    def _has_tiering_fields(self, file_data: Dict) -> bool:
        """Check if file already has tiering fields"""
        return 'storage_tier' in file_data and 'heat_score' in file_data

    def _add_tiering_fields(self, file_uuid: str, file_data: Dict) -> bool:
        """
        Add tiering fields to a file

        Args:
            file_uuid: File UUID
            file_data: Current file data

        Returns:
            True if successful
        """
        try:
            if self.dry_run:
                print(f"  🔍 [DRY RUN] 將會新增以下欄位:")
                print(f"     - storage_tier: HOT")
                print(f"     - heat_score: 50.0")
                print(f"     - access_count_7d: 0")
                print(f"     - access_count_30d: 0")
                print(f"     - related_access_count: 0")
                print(f"     - s3_key: (空)")
                return True

            file_key = f"file:{file_uuid}"

            # Use analysis_time as last_access_time
            last_access_time = file_data.get('analysis_time', datetime.now().isoformat())

            # Add tiering fields
            fields = {
                b"storage_tier": b"HOT",
                b"heat_score": b"50.0",  # Neutral score
                b"last_access_time": last_access_time.encode('utf-8') if isinstance(last_access_time, str) else last_access_time,
                b"access_count_7d": b"0",
                b"access_count_30d": b"0",
                b"related_access_count": b"0",
                b"s3_key": b"",
                b"tier_transition_history": b"[]"
            }

            self.redis_service.redis_client.hset(file_key, mapping=fields)

            return True

        except Exception as e:
            print(f"  ❌ 新增欄位失敗: {str(e)}")
            return False

    def verify_local_files(self) -> Dict:
        """
        Verify that all HOT files exist locally

        Returns:
            Verification results
        """
        print("="*60)
        print("🔍 驗證本地檔案存在性")
        print("="*60)

        results = {
            'total_hot_files': 0,
            'found': 0,
            'missing': 0,
            'missing_files': []
        }

        try:
            hot_files = self.redis_service.get_files_by_tier("HOT")
            results['total_hot_files'] = len(hot_files)

            print(f"📊 總共 {results['total_hot_files']} 個 HOT 檔案")
            print()

            for file_data in hot_files:
                file_uuid = file_data.get('uuid')
                file_path = file_data.get('file_path', '')
                filename = file_data.get('filename', 'Unknown')

                if file_path and os.path.exists(file_path):
                    results['found'] += 1
                    print(f"  ✅ {filename}: {file_path}")
                else:
                    results['missing'] += 1
                    results['missing_files'].append({
                        'uuid': file_uuid,
                        'filename': filename,
                        'path': file_path
                    })
                    print(f"  ❌ {filename}: 檔案不存在 ({file_path})")

        except Exception as e:
            print(f"❌ 驗證過程發生錯誤: {str(e)}")

        print()
        print("驗證結果:")
        print(f"  找到: {results['found']}")
        print(f"  遺失: {results['missing']}")

        return results

    def generate_migration_report(self, output_file: str = "migration_report.json"):
        """
        Generate migration report

        Args:
            output_file: Output file path
        """
        report = {
            'timestamp': datetime.now().isoformat(),
            'mode': 'dry_run' if self.dry_run else 'actual',
            'statistics': self.stats
        }

        with open(output_file, 'w', encoding='utf-8') as f:
            json.dump(report, f, ensure_ascii=False, indent=2)

        print(f"📄 報告已儲存至: {output_file}")

    def _print_summary(self):
        """Print migration summary"""
        print("="*60)
        print("📊 遷移總結")
        print("="*60)
        print(f"總檔案數: {self.stats['total_files']}")
        print(f"已遷移: {self.stats['migrated']}")
        print(f"已跳過（已有分層欄位）: {self.stats['skipped']}")
        print(f"錯誤: {self.stats['errors']}")

        if self.stats['error_details']:
            print()
            print("錯誤詳情:")
            for error in self.stats['error_details']:
                print(f"  - {error}")

        print("="*60)


def main():
    """Main migration script"""
    import argparse

    parser = argparse.ArgumentParser(description='Migrate existing files to tiering system')
    parser.add_argument('--dry-run', action='store_true', default=True,
                       help='Simulate migration without making changes (default: True)')
    parser.add_argument('--execute', action='store_true',
                       help='Actually execute the migration')
    parser.add_argument('--verify', action='store_true',
                       help='Verify local file existence')
    parser.add_argument('--report', type=str, default='migration_report.json',
                       help='Output report file path')

    args = parser.parse_args()

    # Initialize Redis service
    try:
        print("🔌 連接 Redis...")
        redis_service = RedisService()
        print("✅ Redis 連接成功")
        print()
    except Exception as e:
        print(f"❌ Redis 連接失敗: {str(e)}")
        sys.exit(1)

    # Determine dry_run mode
    dry_run = not args.execute

    # Initialize migration
    migration = FileStorageMigration(redis_service, dry_run=dry_run)

    # Run migration
    stats = migration.migrate_all_files()

    # Verify local files if requested
    if args.verify:
        print()
        migration.verify_local_files()

    # Generate report
    print()
    migration.generate_migration_report(args.report)

    print()
    if dry_run:
        print("ℹ️  這是模擬執行。要實際執行遷移，請使用 --execute 參數")
    else:
        print("✅ 遷移完成！")


if __name__ == "__main__":
    main()
