"""
增量檔案分析
比對 evaluation/DataSet/ 與既有 analysis_results JSON,
只對新檔呼叫 API,然後把新舊結果合併寫入新的 JSON。
"""

import json
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from batch_analyze_files import analyze_file, get_file_type


BASE_JSON = Path('evaluation/20260314/analysis_results_20260314.json')
DATASET_DIR = Path('evaluation/DataSet')
OUTPUT_JSON = Path('evaluation/20260527/analysis_results_20260527.json')


def load_existing(base_path: Path):
    with open(base_path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    entries = data.get('files', [])
    names = {e.get('filename') for e in entries if e.get('filename')}
    return data, entries, names


def collect_missing(dataset_dir: Path, existing_names: set):
    all_files = [p for p in dataset_dir.rglob('*') if p.is_file()]
    missing = [p for p in all_files if p.name not in existing_names]
    missing.sort(key=lambda p: (p.parent.name, p.name))
    return all_files, missing


def summarize_by_type(files):
    counter = Counter()
    for p in files:
        ftype, _ = get_file_type(str(p))
        counter[ftype or 'unsupported'] += 1
    return counter


def build_statistics(entries):
    stats = {
        'success_count': 0,
        'failed_count': 0,
        'unsupported_count': 0,
        'file_types': {},
    }
    for e in entries:
        if e.get('success'):
            stats['success_count'] += 1
        elif '不支援' in (e.get('error') or ''):
            stats['unsupported_count'] += 1
        else:
            stats['failed_count'] += 1
        ftype = e.get('file_type', 'unknown')
        stats['file_types'][ftype] = stats['file_types'].get(ftype, 0) + 1
    return stats


def main():
    print("""
    ╔═══════════════════════════════════════════════════════════╗
    ║         增量檔案分析工具                                 ║
    ║                                                           ║
    ║  功能: 找出 evaluation/DataSet 中尚未分析的檔案,         ║
    ║        呼叫 API 補完後合併進新的 JSON                     ║
    ╚═══════════════════════════════════════════════════════════╝
    """)

    # 1. 檢查路徑
    if not BASE_JSON.exists():
        print(f"❌ 找不到基底 JSON: {BASE_JSON}")
        return 1
    if not DATASET_DIR.exists():
        print(f"❌ 找不到資料集目錄: {DATASET_DIR}")
        return 1

    # 2. 載入既有 JSON
    base_data, existing_entries, existing_names = load_existing(BASE_JSON)
    print(f"📂 基底 JSON: {BASE_JSON}")
    print(f"   既有檔案數: {len(existing_entries)}")

    # 3. 計算缺漏檔案
    all_files, missing = collect_missing(DATASET_DIR, existing_names)
    print(f"\n📁 DataSet 目錄: {DATASET_DIR}")
    print(f"   總檔案數: {len(all_files)}")
    print(f"   尚未分析: {len(missing)}")

    if missing:
        type_summary = summarize_by_type(missing)
        print(f"\n📊 待分析檔案類型分布:")
        for ftype, count in sorted(type_summary.items()):
            print(f"   {ftype}: {count}")

        print(f"\n📝 待分析檔案清單:")
        for p in missing[:20]:
            print(f"   - {p.relative_to(DATASET_DIR)}")
        if len(missing) > 20:
            print(f"   ... 另外 {len(missing) - 20} 個檔案")

        confirm = input("\n是否開始呼叫 API 分析? (y/N): ").strip().lower()
        if confirm != 'y':
            print("已取消。")
            return 0
    else:
        print("\n✅ 沒有新檔需要分析,將直接複製舊內容到新 JSON。")

    # 4. 分析缺漏檔案
    start_time = datetime.now()
    new_entries = []
    for idx, fp in enumerate(missing, 1):
        print(f"\n進度: [{idx}/{len(missing)}]")
        entry = analyze_file(str(fp))
        new_entries.append(entry)
        time.sleep(0.5)
    end_time = datetime.now()

    # 5. 合併
    merged_entries = list(existing_entries) + new_entries
    duration = (end_time - start_time).total_seconds()

    output = {
        'analysis_info': {
            'start_time': start_time.isoformat(),
            'end_time': end_time.isoformat(),
            'duration_seconds': duration,
            'base_results_file': str(BASE_JSON).replace('\\', '/'),
            'source_dataset_directory': str(DATASET_DIR).replace('\\', '/'),
            'previous_files_count': len(existing_entries),
            'new_analyzed_count': len(new_entries),
            'total_files': len(merged_entries),
            'generate_vectors': False,
            'store_redis': False,
        },
        'files': merged_entries,
        'statistics': build_statistics(merged_entries),
    }

    # 6. 寫檔
    OUTPUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT_JSON, 'w', encoding='utf-8') as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    # 7. 統計輸出
    stats = output['statistics']
    print(f"\n{'='*60}")
    print(f"✅ 完成!")
    print(f"{'='*60}")
    print(f"   既有檔案: {len(existing_entries)}")
    print(f"   本次新增: {len(new_entries)}")
    print(f"   合併後總數: {len(merged_entries)}")
    print(f"   成功: {stats['success_count']}")
    print(f"   失敗: {stats['failed_count']}")
    print(f"   不支援: {stats['unsupported_count']}")
    print(f"   耗時: {duration:.2f} 秒")
    print(f"💾 輸出: {OUTPUT_JSON.absolute()}")
    return 0


if __name__ == '__main__':
    try:
        exit(main())
    except KeyboardInterrupt:
        print("\n⚠️  使用者中斷")
        exit(130)
