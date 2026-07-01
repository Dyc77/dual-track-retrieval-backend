"""
批量分析範例 - 展示如何使用批量分析工具
"""

from batch_analyze_files import batch_analyze_files, analyze_file
import json

print("="*60)
print("範例 1: 分析單一檔案")
print("="*60)

# 分析單一檔案
single_file_result = analyze_file("files/leaf.jpg")
print("\n分析結果:")
print(json.dumps(single_file_result, ensure_ascii=False, indent=2))

print("\n" + "="*60)
print("範例 2: 批量分析所有檔案 (基本模式)")
print("="*60)

# 批量分析 - 只生成標籤和描述
results = batch_analyze_files(
    files_dir='files',
    output_file='analysis_results_basic.json',
    generate_vectors=False,
    store_redis=False
)

print("\n" + "="*60)
print("範例 3: 批量分析 + 向量嵌入")
print("="*60)

# 批量分析 - 包含向量
results = batch_analyze_files(
    files_dir='files',
    output_file='analysis_results_with_vectors.json',
    generate_vectors=True,
    store_redis=False
)

print("\n" + "="*60)
print("範例 4: 完整流程 (分析 + 向量 + Redis)")
print("="*60)

# 完整流程
results = batch_analyze_files(
    files_dir='files',
    output_file='analysis_results_full.json',
    generate_vectors=True,
    store_redis=True
)

print("\n✨ 所有範例執行完成!")
print("請查看以下檔案:")
print("  - analysis_results_basic.json (基本分析)")
print("  - analysis_results_with_vectors.json (含向量)")
print("  - analysis_results_full.json (完整記錄)")
