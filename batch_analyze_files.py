"""
批量檔案分析程式
自動處理 /files 目錄下的所有檔案，使用 AI 取得標籤和描述，並以 JSON 格式記錄結果
"""

import os
import json
import time
from datetime import datetime
from pathlib import Path
import sys

# 添加專案路徑
project_root = Path(__file__).parent
sys.path.insert(0, str(project_root))

# 導入分析服務
from api.openai_services.images import analyze_image
from api.openai_services.pdfs import analyze_pdf_check
from api.openai_services.ppts import analyze_ppt
from api.openai_services.excels import analyze_excel
from api.openai_services.text_embedding import generate_embedding
from redis_db.redis_service import get_redis_service


# 支援的檔案類型
SUPPORTED_FORMATS = {
    'image': ['.jpg', '.jpeg', '.png', '.gif', '.bmp'],
    'pdf': ['.pdf'],
    'ppt': ['.pptx', '.ppt', '.pps', '.ppsx'],
    'excel': ['.xlsx', '.xls', '.csv'],
    'doc': ['.doc', '.docx'],
    'text': ['.txt', '.json']
}


def get_file_type(file_path):
    """判斷檔案類型"""
    ext = Path(file_path).suffix.lower()

    for file_type, extensions in SUPPORTED_FORMATS.items():
        if ext in extensions:
            return file_type, ext

    return None, ext


def analyze_file(file_path, provider="openai"):
    """
    分析單一檔案並回傳結果

    Args:
        file_path: 檔案路徑
        provider: AI provider ("openai" 或 "gemini")

    Returns:
        dict: {
            "success": bool,
            "filename": str,
            "file_type": str,
            "description": str,
            "tags": list,
            "error": str (如果失敗)
        }
    """
    filename = os.path.basename(file_path)
    file_type, file_ext = get_file_type(file_path)

    print(f"\n{'='*60}")
    print(f"📄 正在分析: {filename}")
    print(f"   類型: {file_type or '不支援'} ({file_ext})  provider: {provider}")
    print(f"{'='*60}")

    # 檢查檔案是否支援
    if not file_type:
        return {
            "success": False,
            "filename": filename,
            "file_type": file_ext,
            "description": "",
            "tags": [],
            "error": f"不支援的檔案格式: {file_ext}"
        }

    try:
        # 根據檔案類型選擇對應的分析函數
        if file_type == 'image':
            result = analyze_image(file_path, provider=provider)
        elif file_type == 'pdf':
            result = analyze_pdf_check(file_path, provider=provider)
        elif file_type == 'ppt':
            result = analyze_ppt(file_path, provider=provider)
        elif file_type == 'excel':
            result = analyze_excel(file_path, provider=provider)
        elif file_type == 'doc':
            from api.openai_services.docs import analyze_doc
            result = analyze_doc(file_path, provider=provider)
        elif file_type == 'text':
            from api.openai_services.texts import analyze_text
            result = analyze_text(file_path, provider=provider)
        else:
            raise Exception(f"未實作的檔案類型: {file_type}")

        # 處理結果格式
        if isinstance(result, list):
            # 舊格式兼容
            result = {
                "description": "",
                "tags": result
            }
        elif not isinstance(result, dict):
            result = {
                "description": "",
                "tags": []
            }

        description = result.get('description', '')
        tags = result.get('tags', [])

        print(f"✅ 分析完成!")
        print(f"   描述: {description[:100]}{'...' if len(description) > 100 else ''}")
        print(f"   標籤數量: {len(tags)}")
        print(f"   標籤: {', '.join(tags[:5])}{'...' if len(tags) > 5 else ''}")

        return {
            "success": True,
            "filename": filename,
            "file_type": file_type,
            "file_extension": file_ext,
            "description": description,
            "tags": tags,
            "provider": provider,
            "analysis_time": datetime.now().isoformat()
        }

    except Exception as e:
        print(f"❌ 分析失敗: {str(e)}")
        import traceback
        traceback.print_exc()

        return {
            "success": False,
            "filename": filename,
            "file_type": file_type,
            "file_extension": file_ext,
            "description": "",
            "tags": [],
            "error": str(e),
            "provider": provider,
            "analysis_time": datetime.now().isoformat()
        }


def generate_vector_embedding(file_data):
    """
    為檔案生成向量嵌入

    Args:
        file_data: 檔案分析結果字典

    Returns:
        dict: 包含向量資訊的更新結果
    """
    try:
        tags = file_data.get('tags', [])
        description = file_data.get('description', '')
        filename = file_data.get('filename', 'unknown')
        file_type = file_data.get('file_type', 'unknown')

        print(f"   🔄 生成向量嵌入...")

        # 使用 text_embedding 服務生成向量
        embedding_result = generate_embedding(
            tags_list=[],  # 不使用標籤列表
            content='',
            description=description,  # 使用描述生成向量
            filename=filename,
            file_type=file_type
        )

        if embedding_result.get('success'):
            file_data['vector'] = embedding_result.get('embedding', [])
            file_data['vector_dimension'] = len(file_data['vector'])
            file_data['embedding_token_count'] = embedding_result.get('token_count', 0)
            file_data['embedding_model'] = 'text-embedding-3-small'
            print(f"   ✅ 向量生成成功 (維度: {file_data['vector_dimension']})")
        else:
            file_data['vector_error'] = embedding_result.get('error', 'Unknown error')
            print(f"   ⚠️ 向量生成失敗: {file_data['vector_error']}")

        return file_data

    except Exception as e:
        print(f"   ❌ 向量生成錯誤: {str(e)}")
        file_data['vector_error'] = str(e)
        return file_data


def store_to_redis(file_path, file_data):
    """
    將分析結果儲存到 Redis

    Args:
        file_path: 檔案路徑
        file_data: 檔案分析結果

    Returns:
        str: Redis UUID 或 None
    """
    try:
        print(f"   💾 儲存到 Redis...")

        redis_service = get_redis_service()

        # 準備儲存資料
        redis_uuid = redis_service.store_file_data(
            filename=file_data.get('filename'),
            llm_tags=file_data.get('tags', []),
            user_tags=[],  # 批次處理時沒有用戶標籤
            vector=file_data.get('vector', []),
            model_used='gpt-4o',
            cost=file_data.get('embedding_token_count', 0) * 0.00002,
            description=file_data.get('description', ''),
            file_path=file_path
        )

        print(f"   ✅ Redis 儲存成功 (UUID: {redis_uuid})")
        return redis_uuid

    except Exception as e:
        print(f"   ⚠️ Redis 儲存失敗: {str(e)}")
        return None


def batch_analyze_files(files_dir='files', output_file='analysis_results.json',
                        generate_vectors=True, store_redis=False):
    """
    批量分析檔案目錄

    Args:
        files_dir: 檔案目錄路徑
        output_file: 輸出 JSON 檔案名稱
        generate_vectors: 是否生成向量嵌入
        store_redis: 是否儲存到 Redis

    Returns:
        dict: 分析統計結果
    """
    files_path = Path(files_dir)

    if not files_path.exists():
        print(f"❌ 錯誤: 目錄不存在 - {files_path.absolute()}")
        return None

    # 獲取所有檔案
    all_files = [f for f in files_path.rglob('*') if f.is_file()]

    print(f"\n{'='*60}")
    print(f"🚀 開始批量分析")
    print(f"{'='*60}")
    print(f"📁 目錄: {files_path.absolute()}")
    print(f"📊 檔案總數: {len(all_files)}")
    print(f"🔧 設定:")
    print(f"   - 生成向量: {'是' if generate_vectors else '否'}")
    print(f"   - 儲存 Redis: {'是' if store_redis else '否'}")
    print(f"   - 輸出檔案: {output_file}")
    print(f"{'='*60}\n")

    # 分析結果
    results = {
        "analysis_info": {
            "start_time": datetime.now().isoformat(),
            "files_directory": str(files_path.absolute()),
            "total_files": len(all_files),
            "generate_vectors": generate_vectors,
            "store_redis": store_redis
        },
        "files": [],
        "statistics": {
            "success_count": 0,
            "failed_count": 0,
            "unsupported_count": 0,
            "file_types": {}
        }
    }

    # 逐一處理每個檔案
    for idx, file_path in enumerate(all_files, 1):
        print(f"\n進度: [{idx}/{len(all_files)}]")

        # 分析檔案
        file_data = analyze_file(str(file_path))

        # 更新統計
        if file_data['success']:
            results['statistics']['success_count'] += 1

            # 生成向量 (如果需要)
            if generate_vectors:
                file_data = generate_vector_embedding(file_data)

            # 儲存到 Redis (如果需要)
            if store_redis:
                redis_uuid = store_to_redis(str(file_path), file_data)
                if redis_uuid:
                    file_data['redis_uuid'] = redis_uuid
        else:
            if "不支援" in file_data.get('error', ''):
                results['statistics']['unsupported_count'] += 1
            else:
                results['statistics']['failed_count'] += 1

        # 統計檔案類型
        file_type = file_data.get('file_type', 'unknown')
        results['statistics']['file_types'][file_type] = \
            results['statistics']['file_types'].get(file_type, 0) + 1

        # 添加到結果列表
        results['files'].append(file_data)

        # 短暫延遲避免 API 限制
        time.sleep(0.5)

    # 完成時間
    results['analysis_info']['end_time'] = datetime.now().isoformat()

    # 計算總耗時
    start = datetime.fromisoformat(results['analysis_info']['start_time'])
    end = datetime.fromisoformat(results['analysis_info']['end_time'])
    duration = (end - start).total_seconds()
    results['analysis_info']['duration_seconds'] = duration

    # 儲存結果到 JSON 檔案
    output_path = Path(output_file)
    with open(output_path, 'w', encoding='utf-8') as f:
        json.dump(results, f, ensure_ascii=False, indent=2)

    # 顯示統計結果
    print(f"\n{'='*60}")
    print(f"✅ 批量分析完成!")
    print(f"{'='*60}")
    print(f"📊 統計結果:")
    print(f"   總檔案數: {results['statistics']['success_count'] + results['statistics']['failed_count'] + results['statistics']['unsupported_count']}")
    print(f"   成功: {results['statistics']['success_count']}")
    print(f"   失敗: {results['statistics']['failed_count']}")
    print(f"   不支援: {results['statistics']['unsupported_count']}")
    print(f"\n📁 檔案類型分布:")
    for file_type, count in results['statistics']['file_types'].items():
        print(f"   {file_type}: {count}")
    print(f"\n⏱️  總耗時: {duration:.2f} 秒")
    print(f"💾 結果已儲存至: {output_path.absolute()}")
    print(f"{'='*60}\n")

    return results


def main():
    """主程式"""
    import argparse

    parser = argparse.ArgumentParser(
        description='批量分析檔案並生成 AI 標籤和描述',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
使用範例:
  # 基本使用 - 只分析檔案並生成標籤描述
  python batch_analyze_files.py

  # 指定輸出檔案
  python batch_analyze_files.py -o my_results.json

  # 同時生成向量嵌入
  python batch_analyze_files.py --vectors

  # 完整流程: 分析 + 向量 + 儲存到 Redis
  python batch_analyze_files.py --vectors --redis

  # 指定檔案目錄
  python batch_analyze_files.py -d /path/to/files
        """
    )

    parser.add_argument(
        '-d', '--directory',
        default='files',
        help='檔案目錄路徑 (預設: files)'
    )

    parser.add_argument(
        '-o', '--output',
        default='analysis_results.json',
        help='輸出 JSON 檔案名稱 (預設: analysis_results.json)'
    )

    parser.add_argument(
        '--vectors',
        action='store_true',
        help='生成向量嵌入'
    )

    parser.add_argument(
        '--redis',
        action='store_true',
        help='將結果儲存到 Redis'
    )

    args = parser.parse_args()

    # 執行批量分析
    try:
        results = batch_analyze_files(
            files_dir=args.directory,
            output_file=args.output,
            generate_vectors=args.vectors,
            store_redis=args.redis
        )

        if results:
            print("🎉 程式執行完成!")
            return 0
        else:
            print("❌ 程式執行失敗!")
            return 1

    except KeyboardInterrupt:
        print("\n\n⚠️  使用者中斷程式")
        return 130
    except Exception as e:
        print(f"\n❌ 錯誤: {str(e)}")
        import traceback
        traceback.print_exc()
        return 1


if __name__ == '__main__':
    exit(main())
