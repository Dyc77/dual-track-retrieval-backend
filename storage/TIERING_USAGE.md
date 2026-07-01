# 智慧冷熱分層儲存系統 - 使用說明

## 目錄結構

```
upload_files/
├── hot_storage/    # HOT 層級 (本地高速存取)
└── cold_storage/   # COLD 層級 (冷儲存)
```

---

## 升降溫因素

### 1. 時間因素
- **上傳時間**：檔案越新，熱度越高
- **最後存取時間**：
  - 超過 **7 天**未存取 → 熱度下降 20% (heat_score * 0.8)
  - 超過 **30 天**未存取 → 直接降為 COLD 層

### 2. 存取頻率
- **7 天內存取次數**：權重 40%
- **30 天內存取次數**：權重 30%

### 3. 關聯性
- **相關檔案存取**：權重 20%（向量相似度 > 0.8 的檔案被存取時會增加熱度）
- **標籤搜尋熱度**：透過標籤搜尋到的檔案會記錄存取

---

## 存取行為類型

| 存取類型 | 說明 | 權重 |
|---------|------|------|
| `semantic_search` | 語意搜尋檔案 | 1.0 |
| `tag_search` | 標籤搜尋檔案 | 1.0 |
| `preview` | 檔案預覽 | 0.5 |
| `download` | 檔案下載 | 1.5 |

**權重說明**：
- 下載檔案 (`download`) 給予較高權重，因為這代表用戶真正需要該檔案
- 預覽檔案 (`preview`) 給予較低權重，因為可能只是快速瀏覽

---

## 熱度分數計算公式

```
base_heat_score = (
    7天存取次數 / 10 × 100 × 0.40 +
    30天存取次數 / 30 × 100 × 0.30 +
    相關檔案存取次數 / 5 × 100 × 0.20 +
    (100 - 檔案天數 / 365 × 100) × 0.10
)

# 套用時間衰減
if 最後存取 > 30天:
    final_score = min(base_score * 0.5, 20.0)  # 強制降為 COLD
elif 最後存取 > 7天:
    final_score = base_score * 0.8  # 降低 20%
else:
    final_score = base_score
```

**閾值設定：**
- 升級至 HOT：heat_score >= 60
- 降級至 COLD：heat_score <= 30

---

## 如何增加檔案熱度（升溫）

### 方法 1：透過存取行為追蹤

```python
from storage import AccessTracker, HeatCalculator, create_storage_manager
from redis_db.redis_service import RedisService
import redis

redis_client = redis.Redis(host='localhost', port=6379, db=0)
redis_service = RedisService()
storage_manager = create_storage_manager(redis_client)
heat_calculator = HeatCalculator()

tracker = AccessTracker(heat_calculator, storage_manager, redis_service)

# 記錄語意搜尋存取
tracker.track_access("檔案UUID", access_type="semantic_search")

# 記錄標籤搜尋存取
tracker.track_access("檔案UUID", access_type="tag_search")

# 記錄檔案預覽（權重較低）
tracker.track_access("檔案UUID", access_type="preview")

# 記錄檔案下載（權重較高，升溫更快）
tracker.track_access("檔案UUID", access_type="download")
```

### 方法 2：直接修改熱度分數

```python
from redis_db.redis_service import RedisService

redis_service = RedisService()

# 設定高熱度分數（會保持在 HOT 層）
redis_service.update_heat_score(
    file_uuid="你的檔案UUID",
    heat_score=85.0,
    access_count_7d=8,
    access_count_30d=20,
    related_access_count=3
)
```

### 方法 3：手動強制升級至 HOT

```python
from storage import create_storage_manager
from redis_db.redis_service import RedisService
import redis

redis_client = redis.Redis(host='localhost', port=6379, db=0)
redis_service = RedisService()
storage_manager = create_storage_manager(redis_client)

file_uuid = "你的檔案UUID"
file_data = redis_service.get_file_data(file_uuid)

if file_data.get('storage_tier') == 'COLD':
    s3_key = file_data.get('s3_key')
    new_path = storage_manager.migrate_to_hot(file_uuid, s3_key)
    redis_service.update_storage_tier(file_uuid, "HOT", s3_key="", local_path=new_path)
```

---

## 如何降低檔案熱度（降溫）

### 自動降溫機制

系統每日凌晨 2:00 自動執行降溫任務：

1. **檢查最後存取時間**
   - 超過 30 天未存取 → 強制降級至 COLD
   - 超過 7 天未存取 → 熱度降低 20%

2. **檢查熱度分數**
   - heat_score <= 30 → 降級至 COLD

### 方法 1：手動執行降溫排程

```python
from storage import TierScheduler, HeatCalculator, create_storage_manager
from redis_db.redis_service import RedisService
import redis

redis_client = redis.Redis(host='localhost', port=6379, db=0)
redis_service = RedisService()
storage_manager = create_storage_manager(redis_client)
heat_calculator = HeatCalculator()

scheduler = TierScheduler(heat_calculator, storage_manager, redis_service)

# 立即執行降溫任務
stats = scheduler.run_downgrade_job()
print(f"降溫結果: {stats}")
# 輸出範例:
# {
#   'total_hot_files': 24,
#   'evaluated': 24,
#   'downgraded': 5,
#   'downgraded_by_threshold': 2,
#   'downgraded_by_30d_inactive': 3,
#   'decayed_by_7d_inactive': 8,
#   ...
# }
```

### 方法 2：手動強制降級單一檔案

```python
scheduler.run_manual_downgrade("檔案UUID")
```

### 方法 3：直接設定低熱度分數

```python
redis_service.update_heat_score(
    file_uuid="你的檔案UUID",
    heat_score=20.0,        # 低於 30 會被排程降級
    access_count_7d=0,
    access_count_30d=0,
    related_access_count=0
)
```

---

## 查詢檔案狀態

### 查詢單一檔案資訊

```python
from redis_db.redis_service import RedisService

redis_service = RedisService()
file_data = redis_service.get_file_data("你的檔案UUID")

print(f"檔案名稱: {file_data.get('filename')}")
print(f"儲存層級: {file_data.get('storage_tier')}")
print(f"熱度分數: {file_data.get('heat_score')}")
print(f"7天存取次數: {file_data.get('access_count_7d')}")
print(f"30天存取次數: {file_data.get('access_count_30d')}")
print(f"最後存取時間: {file_data.get('last_access_time')}")
```

### 查詢存取歷史

```python
from storage import AccessTracker

# ... 初始化 tracker ...

history = tracker.get_access_history("檔案UUID", limit=10)
for record in history:
    print(f"{record['datetime']} - {record['access_type']}")
```

### 列出所有 HOT/COLD 檔案

```python
hot_files = redis_service.get_files_by_tier("HOT")
cold_files = redis_service.get_files_by_tier("COLD")

print(f"HOT 層檔案數: {len(hot_files)}")
print(f"COLD 層檔案數: {len(cold_files)}")
```

---

## 測試腳本

### 執行完整測試

```bash
cd openAI_Paper
py storage/test_local_tiering.py
```

### 執行資料遷移

```bash
# 模擬執行（不實際修改）
py storage/migrate_existing_files.py --dry-run

# 實際執行遷移
py storage/migrate_existing_files.py --execute
```

---

## 環境變數設定

在 `.env` 檔案中設定：

```env
# 儲存後端：local（本地測試）或 s3（正式環境）
STORAGE_BACKEND=local

# 本地儲存路徑
STORAGE_HOT_PATH=./upload_files/hot_storage
STORAGE_COLD_PATH=./upload_files/cold_storage

# 啟用分層功能
STORAGE_ENABLE_TIERING=true

# 熱度閾值
STORAGE_UPGRADE_THRESHOLD=60   # 升級至 HOT
STORAGE_DOWNGRADE_THRESHOLD=30 # 降級至 COLD

# 降溫排程時間
STORAGE_DOWNGRADE_SCHEDULE=02:00

# 熱度計算權重（必須加總為 1.0）
HEAT_WEIGHT_ACCESS_7D=0.40
HEAT_WEIGHT_ACCESS_30D=0.30
HEAT_WEIGHT_RELATED=0.20
HEAT_WEIGHT_AGE=0.10
```

---

## 流程圖

```
[新檔案上傳]
     |
     v
[初始化: HOT 層, heat_score=100]
     |
     v
[使用者存取] <--------------------+
     |                           |
     v                           |
[記錄存取行為] --> [重新計算熱度] |
     |                           |
     v                           |
[heat_score >= 60 且在 COLD?] ---+--> [升級至 HOT]
     | No                        |
     v                           |
[繼續在當前層級] <---------------+
     |
     | (每日 02:00 排程)
     v
[檢查所有 HOT 檔案]
     |
     v
[超過 30 天未存取?] --> [強制降級至 COLD]
     | No
     v
[超過 7 天未存取?] --> [熱度降低 20%]
     | No
     v
[heat_score <= 30?] --> [降級至 COLD]
     | No
     v
[保持在 HOT 層]
```
