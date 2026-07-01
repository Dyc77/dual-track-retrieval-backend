"""
以 Gemini 重新分析 evaluation/DataSet 全部 150 筆檔案。
產出與 OpenAI 版本結構相同的 JSON,讓 evaluate_results / threshold_sweep
可以直接拿來跟 OpenAI / Manual 比對。
"""

import json
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from batch_analyze_files import analyze_file, get_file_type


DATASET_DIR = Path('evaluation/DataSet')
OUTPUT_PATH = Path('evaluation/20260527/analysis_results_20260527_gemini.json')
PROVIDER = 'gemini'


def summarize_by_type(files):
    counter = Counter()
    for p in files:
        ftype, _ = get_file_type(str(p))
        counter[ftype or 'unsupported'] += 1
    return counter


def main():
    print("""
    ╔═══════════════════════════════════════════════════════════╗
    ║         Gemini 批量檔案分析                              ║
    ║                                                           ║
    ║  功能: 以 Gemini 重新分析 evaluation/DataSet 全部檔案     ║
    ║  輸出: analysis_results_20260527_gemini.json              ║
    ╚═══════════════════════════════════════════════════════════╝
    """)

    if not DATASET_DIR.exists():
        print(f"❌ 找不到資料集目錄: {DATASET_DIR}")
        return 1

    all_files = sorted(
        [p for p in DATASET_DIR.rglob('*') if p.is_file()],
        key=lambda p: (p.parent.name, p.name),
    )

    print(f"📁 資料集目錄: {DATASET_DIR}")
    print(f"📊 檔案總數:  {len(all_files)}")

    type_summary = summarize_by_type(all_files)
    print("\n📊 檔案類型分布:")
    for ftype, count in sorted(type_summary.items()):
        print(f"   {ftype}: {count}")

    print(f"\n🤖 Provider:  {PROVIDER}")
    print(f"💾 輸出:      {OUTPUT_PATH}")

    confirm = input(f"\n是否開始呼叫 Gemini 分析 {len(all_files)} 個檔案? (y/N): ").strip().lower()
    if confirm != 'y':
        print("已取消。")
        return 0

    # ---- 逐檔分析 ----
    start_time = datetime.now()
    entries = []
    stats = {
        'success_count': 0,
        'failed_count': 0,
        'unsupported_count': 0,
        'file_types': {},
    }

    for idx, fp in enumerate(all_files, 1):
        print(f"\n進度: [{idx}/{len(all_files)}]")
        entry = analyze_file(str(fp), provider=PROVIDER)
        entries.append(entry)

        # 統計
        if entry.get('success'):
            stats['success_count'] += 1
        elif '不支援' in (entry.get('error') or ''):
            stats['unsupported_count'] += 1
        else:
            stats['failed_count'] += 1
        ftype = entry.get('file_type', 'unknown')
        stats['file_types'][ftype] = stats['file_types'].get(ftype, 0) + 1

        time.sleep(0.5)  # 緩衝避免 rate limit

    end_time = datetime.now()
    duration = (end_time - start_time).total_seconds()

    # ---- 組輸出 ----
    output = {
        'analysis_info': {
            'start_time': start_time.isoformat(),
            'end_time': end_time.isoformat(),
            'duration_seconds': duration,
            'source_dataset_directory': str(DATASET_DIR).replace('\\', '/'),
            'provider': PROVIDER,
            'total_files': len(entries),
            'generate_vectors': False,
            'store_redis': False,
        },
        'files': entries,
        'statistics': stats,
    }

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT_PATH, 'w', encoding='utf-8') as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    # ---- 總結 ----
    print(f"\n{'='*60}")
    print(f"✅ Gemini 分析完成!")
    print(f"{'='*60}")
    print(f"   總檔案數: {len(entries)}")
    print(f"   成功:     {stats['success_count']}")
    print(f"   失敗:     {stats['failed_count']}")
    print(f"   不支援:   {stats['unsupported_count']}")
    print(f"\n📁 檔案類型分布:")
    for ftype, count in stats['file_types'].items():
        print(f"   {ftype}: {count}")
    print(f"\n⏱️  總耗時: {duration:.2f} 秒")
    print(f"💾 輸出:   {OUTPUT_PATH.absolute()}")
    return 0


if __name__ == '__main__':
    try:
        exit(main())
    except KeyboardInterrupt:
        print("\n⚠️  使用者中斷")
        exit(130)
