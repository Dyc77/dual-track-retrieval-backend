"""
快速執行批量分析
簡化版執行腳本
"""

from batch_analyze_files import batch_analyze_files

if __name__ == '__main__':
    print("""
    ╔═══════════════════════════════════════════════════════════╗
    ║         批量檔案分析工具 - 快速執行版                    ║
    ║                                                           ║
    ║  功能: 自動分析 /files 目錄下的所有檔案                  ║
    ║  輸出: analysis_results.json                              ║
    ║                                                           ║
    ║  支援格式:                                                ║
    ║    - 圖片: jpg, jpeg, png, gif, bmp                       ║
    ║    - PDF: pdf                                             ║
    ║    - PowerPoint: pptx                                     ║
    ║    - Excel: xlsx, xls, csv                                ║
    ║    - Word: doc, docx                                      ║
    ║    - 文字: txt, json                                      ║
    ╚═══════════════════════════════════════════════════════════╝
    """)

    # 選擇執行模式
    print("\n請選擇執行模式:")
    print("1. 基本模式 - 只分析檔案並生成標籤描述")
    print("2. 進階模式 - 分析 + 生成向量嵌入")
    print("3. 完整模式 - 分析 + 向量 + 儲存到 Redis")

    choice = input("\n請輸入選項 (1/2/3) [預設: 1]: ").strip() or "1"

    # 設定參數
    generate_vectors = choice in ["2", "3"]
    store_redis = choice == "3"

    # 執行分析
    results = batch_analyze_files(
        files_dir='files/20260314/EXCEL',
        output_file='analysis_results_20260314_EXCEL.json',
        generate_vectors=generate_vectors,
        store_redis=store_redis
    )

    if results:
        print("\n✨ 分析完成! 請查看 analysis_results.json 獲取詳細結果")
    else:
        print("\n❌ 分析失敗!")
