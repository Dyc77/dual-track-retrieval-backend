"""
OpenAI Paper Project - Main Entry Point
此檔案作為專案的主要入口點，導向並運行 api/api_route.py
"""
import sys
import os
import threading
import time

# 將專案根目錄加入 Python 路徑
project_root = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, project_root)

# 將 api 目錄加入 Python 路徑
api_dir = os.path.join(project_root, 'api')
sys.path.insert(0, api_dir)

# 現在可以安全導入
from api.api_route import app, get_tier_scheduler, init_default_prompts
from storage import StorageConfig


def run_initial_downgrade_job():
    """啟動後延遲執行一次降級任務（用於測試）"""
    if not StorageConfig.ENABLE_TIERING:
        print("⚠️ [TierScheduler] 分層儲存未啟用，跳過初始降級任務")
        return

    # 等待 Flask 完全啟動
    print("⏳ [TierScheduler] 等待 3 秒後執行初始降級任務...")
    time.sleep(3)

    try:
        scheduler = get_tier_scheduler()
        if scheduler:
            print("\n" + "=" * 60)
            print("🚀 [TierScheduler] 啟動時執行初始降級任務")
            print("=" * 60)
            stats = scheduler.run_downgrade_job(force=True)
            print(f"✅ 初始降級任務完成: {stats}")
        else:
            print("⚠️ [TierScheduler] 無法取得 TierScheduler 實例")
    except Exception as e:
        print(f"❌ [TierScheduler] 初始降級任務失敗: {e}")
        import traceback
        traceback.print_exc()


if __name__ == '__main__':
    print("=" * 60)
    print("🚀 OpenAI Paper API Server Starting...")
    print("=" * 60)
    print(f"📁 專案根目錄: {project_root}")
    print(f"📁 API 目錄: {api_dir}")
    print(f"🌐 伺服器將運行在: http://localhost:5000")
    print(f"📦 分層儲存: {'啟用' if StorageConfig.ENABLE_TIERING else '停用'}")
    if StorageConfig.ENABLE_TIERING:
        print(f"   - HOT 路徑: {StorageConfig.STORAGE_HOT_PATH}")
        print(f"   - COLD 路徑: {StorageConfig.STORAGE_COLD_PATH}")
        print(f"   - 降級閾值: {StorageConfig.DOWNGRADE_THRESHOLD} 分")
    print("=" * 60)

    # 啟動後自動執行一次降級任務（用於測試）
    if StorageConfig.ENABLE_TIERING:
        downgrade_thread = threading.Thread(target=run_initial_downgrade_job, daemon=True)
        downgrade_thread.start()

    # 初始化預設 prompt 到 Redis
    init_default_prompts()

    # 啟動 Flask 應用
    app.run(host='0.0.0.0', port=5000, debug=False)
