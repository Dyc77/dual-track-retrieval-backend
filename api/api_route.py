from flask import Flask, request, Response, send_file
from flask_cors import CORS
import os
import time
import json
import uuid
from dotenv import load_dotenv
from openai_services.images import analyze_image, DEFAULT_IMAGE_PROMPT
from openai_services.pdfs import analyze_pdf, analyze_pdf_text_extraction, analyze_pdf_check, DEFAULT_PDF_PROMPT
from openai_services.ppts import analyze_ppt, DEFAULT_PPT_PROMPT
from openai_services.excels import analyze_excel, DEFAULT_EXCEL_PROMPT
from openai_services.docs import analyze_doc, DEFAULT_WORD_PROMPT
from openai_services.texts import analyze_text
from openai_services.text_embedding import generate_embedding
from openai_services.rag import rag_query, DEFAULT_RAG_PROMPT
import sys
import math
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from redis_db.redis_service import get_redis_service

# 載入儲存分層模組
from storage import (
    StorageConfig,
    HeatCalculator,
    AccessTracker,
    create_storage_manager
)

load_dotenv()

# 計算 public 資料夾的絕對路徑 (從 STORAGE_HOT_PATH 推導)
# STORAGE_HOT_PATH 格式: .../public/uploads/hot_storage
# 我們需要取得 public 資料夾路徑作為靜態資源根目錄
def get_public_folder_path():
    """從 STORAGE_HOT_PATH 推導 public 資料夾路徑"""
    hot_path = os.getenv('STORAGE_HOT_PATH', '')
    if hot_path:
        # 向上找到 public 資料夾
        # 例如: C:/.../public/uploads/hot_storage -> C:/.../public
        path_parts = hot_path.replace('\\', '/').split('/')
        try:
            public_index = path_parts.index('public')
            public_path = '/'.join(path_parts[:public_index + 1])
            return public_path
        except ValueError:
            # 如果找不到 public，使用預設值
            return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'public')
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'public')

PUBLIC_FOLDER = get_public_folder_path()

# 確保 public 資料夾及其子目錄存在
def ensure_storage_directories():
    """確保儲存目錄結構存在"""
    from storage import StorageConfig

    # 確保 public 資料夾存在
    if not os.path.exists(PUBLIC_FOLDER):
        os.makedirs(PUBLIC_FOLDER, exist_ok=True)
        print(f"✅ 建立 public 資料夾: {PUBLIC_FOLDER}")

    # 確保 hot_storage 目錄存在
    hot_path = StorageConfig.STORAGE_HOT_PATH
    if not os.path.exists(hot_path):
        os.makedirs(hot_path, exist_ok=True)
        print(f"✅ 建立 hot_storage 目錄: {hot_path}")

    # 確保 cold_storage 目錄存在
    cold_path = StorageConfig.STORAGE_COLD_PATH
    if not os.path.exists(cold_path):
        os.makedirs(cold_path, exist_ok=True)
        print(f"✅ 建立 cold_storage 目錄: {cold_path}")

# 初始化時確保目錄存在
ensure_storage_directories()

# 設定 Flask 靜態資源服務
# static_url_path: URL 路徑前綴 (例: /uploads)
# static_folder: 實際的檔案系統路徑
app = Flask(__name__,
            static_url_path='/uploads',
            static_folder=os.path.join(PUBLIC_FOLDER, 'uploads'))
CORS(app)

print(f"📂 Static folder 設定: {app.static_folder}")
print(f"📂 Static URL path: {app.static_url_path}")

# ==================== 初始化儲存分層系統 ====================#
_access_tracker = None

def get_access_tracker():
    """取得 AccessTracker 單例"""
    global _access_tracker

    if _access_tracker is None and StorageConfig.ENABLE_TIERING:
        try:
            import redis
            redis_client = redis.Redis(
                host=os.getenv('REDIS_HOST', 'localhost'),
                port=int(os.getenv('REDIS_PORT', 6379)),
                db=int(os.getenv('REDIS_DB', 0)),
                password=os.getenv('REDIS_PASSWORD', None)
            )
            redis_service = get_redis_service()
            storage_manager = create_storage_manager(redis_client)
            heat_calculator = HeatCalculator()
            _access_tracker = AccessTracker(heat_calculator, storage_manager, redis_service)
            print("✅ AccessTracker 初始化成功")
        except Exception as e:
            print(f"⚠️ AccessTracker 初始化失敗: {e}")
            _access_tracker = None

    return _access_tracker


def maybe_trigger_capacity_cooling():
    """
    事件驅動的 HOT 層容量檢查（非阻塞）

    在會讓 HOT 容量上升的事件（新上傳、存取觸發升級）之後呼叫。
    當 HOT 層使用容量超過門檻時，立即觸發降溫釋放空間。
    失敗不影響主流程。
    """
    if not StorageConfig.ENABLE_TIERING:
        return
    try:
        scheduler = get_tier_scheduler()
        if scheduler:
            scheduler.check_capacity_and_trigger_cooling()
    except Exception as e:
        print(f"⚠️ 容量觸發降溫失敗: {e}")

# ==================== 測試端點 ====================#
@app.route('/', methods=['GET'])
def health_check():
    """健康檢查端點 - 測試 API 是否正常運行"""
    return Response(json.dumps({
        'status': 'success',
        'message': 'OpenAI Paper API is running! 🚀',
        'version': '1.0.0',
        'timestamp': time.strftime('%Y-%m-%d %H:%M:%S')
    }, ensure_ascii=False), mimetype='application/json')

@app.route('/api/health', methods=['GET'])
def api_health():
    """API 健康檢查"""
    return Response(json.dumps({
        'status': 'healthy',
        'service': 'OpenAI Paper API',
        'endpoints': {
            'analyze_image': '/api/analyze_image',
            'analyze_pdf': '/api/analyze_pdf',
            'analyze_ppt': '/api/analyze_ppt',
            'analyze_excel': '/api/analyze_excel',
            'analyze_doc': '/api/analyze_doc',
            'analyze_text': '/api/analyze_text',
            'semantic_search': '/api/semantic_search',
            'rag_query': '/api/rag-query',
            'files': '/api/files'
        },
        'timestamp': time.strftime('%Y-%m-%d %H:%M:%S')
    }, ensure_ascii=False), mimetype='application/json')

# ==================== 檔案分析端點 ====================#
@app.route('/api/analyze_image', methods=['POST'])
def api_analyze_image():
    if 'file' not in request.files:
        return Response(json.dumps({'error': '請上傳圖片檔案'}, ensure_ascii=False), mimetype='application/json'), 400
    
    file = request.files['file']
    if file.filename == '':
        return Response(json.dumps({'error': '未選擇檔案'}, ensure_ascii=False), mimetype='application/json'), 400
    
    # 檢查檔案類型
    allowed_extensions = {'png', 'jpg', 'jpeg', 'gif', 'bmp'}
    if not ('.' in file.filename and file.filename.rsplit('.', 1)[1].lower() in allowed_extensions):
        return Response(json.dumps({'error': '不支援的檔案格式，請上傳圖片檔案'}, ensure_ascii=False), mimetype='application/json'), 400
    
    # 取得 AI provider 參數（預設 openai）
    provider = request.form.get('provider', 'openai')

    temp_path = f"temp_{int(time.time())}_{file.filename}"
    file.save(temp_path)

    try:
        result = analyze_image(temp_path, provider=provider)

        # analyze_image 現在返回字典：{"description": str, "tags": list}
        # 保持向後兼容：如果返回的是舊格式的列表，轉換成新格式
        if isinstance(result, list):
            result = {
                "description": "",
                "tags": result
            }
        elif not isinstance(result, dict):
            result = {
                "description": "",
                "tags": []
            }

        # 顯示檔案描述結果
        print(result.get('description', ''))

        # 返回包含描述和標籤的結果
        return Response(json.dumps({
            'result': result,
            'description': result.get('description', ''),
            'tags': result.get('tags', []),
            'provider': provider
        }, ensure_ascii=False), mimetype='application/json')
    except Exception as e:
        print(f"圖片分析API錯誤: {e}")
        return Response(json.dumps({'error': f'分析失敗: {str(e)}'}, ensure_ascii=False), mimetype='application/json'), 500
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)

@app.route('/api/analyze_pdf', methods=['POST'])
def api_analyze_pdf():
    if 'file' not in request.files:
        return Response(json.dumps({'error': '請上傳PDF檔案'}, ensure_ascii=False), mimetype='application/json'), 400
    
    file = request.files['file']
    if file.filename == '':
        return Response(json.dumps({'error': '未選擇檔案'}, ensure_ascii=False), mimetype='application/json'), 400
    
    # 檢查檔案類型
    if not file.filename.lower().endswith('.pdf'):
        return Response(json.dumps({'error': '不支援的檔案格式，請上傳PDF檔案'}, ensure_ascii=False), mimetype='application/json'), 400

    # 取得 AI provider 參數（預設 openai）
    provider = request.form.get('provider', 'openai')

    temp_path = f"temp_{int(time.time())}_{file.filename}"
    file.save(temp_path)

    try:
        # 使用智能分析：根據頁數自動選擇最佳方式
        result = analyze_pdf_check(temp_path, provider=provider)

        # analyze_pdf_check 現在返回字典：{"description": str, "tags": list}
        # 保持向後兼容
        if isinstance(result, list):
            result = {
                "description": "",
                "tags": result
            }
        elif not isinstance(result, dict):
            result = {
                "description": "",
                "tags": []
            }

        return Response(json.dumps({
            'result': result,
            'description': result.get('description', ''),
            'tags': result.get('tags', []),
            'method': 'smart_analysis',
            'provider': provider
        }, ensure_ascii=False), mimetype='application/json')
    except Exception as e:
        print(f"PDF智能分析失敗: {e}")
        return Response(json.dumps({'error': f'分析失敗: {str(e)}'}, ensure_ascii=False), mimetype='application/json'), 500
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)

@app.route('/api/analyze_ppt', methods=['POST'])
def api_analyze_ppt():
    if 'file' not in request.files:
        return Response(json.dumps({'error': '請上傳PPT檔案'}, ensure_ascii=False), mimetype='application/json'), 400
    
    file = request.files['file']
    if file.filename == '':
        return Response(json.dumps({'error': '未選擇檔案'}, ensure_ascii=False), mimetype='application/json'), 400
    
    # 檢查檔案類型
    allowed_ppt_ext = ('.pptx', '.ppt', '.pps', '.ppsx')
    if not file.filename.lower().endswith(allowed_ppt_ext):
        return Response(json.dumps({'error': f'不支援的檔案格式，請上傳PPT檔案（{", ".join(allowed_ppt_ext)}）'}, ensure_ascii=False), mimetype='application/json'), 400

    # 取得 AI provider 參數（預設 openai）
    provider = request.form.get('provider', 'openai')

    temp_path = f"temp_{int(time.time())}_{file.filename}"
    file.save(temp_path)

    try:
        result = analyze_ppt(temp_path, provider=provider)

        # analyze_ppt 現在返回字典：{"description": str, "tags": list}
        # 保持向後兼容
        if isinstance(result, list):
            result = {
                "description": "",
                "tags": result
            }
        elif not isinstance(result, dict):
            result = {
                "description": "",
                "tags": []
            }

        return Response(json.dumps({
            'result': result,
            'description': result.get('description', ''),
            'tags': result.get('tags', []),
            'provider': provider
        }, ensure_ascii=False), mimetype='application/json')
    except Exception as e:
        print(f"PPT分析API錯誤: {e}")
        return Response(json.dumps({'error': f'分析失敗: {str(e)}'}, ensure_ascii=False), mimetype='application/json'), 500
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)

@app.route('/api/analyze_excel', methods=['POST'])
def api_analyze_excel():
    if 'file' not in request.files:
        return Response(json.dumps({'error': '請上傳Excel或CSV檔案'}, ensure_ascii=False), mimetype='application/json'), 400

    file = request.files['file']
    if file.filename == '':
        return Response(json.dumps({'error': '未選擇檔案'}, ensure_ascii=False), mimetype='application/json'), 400

    # 檢查檔案類型
    allowed_extensions = {'xlsx', 'xls', 'csv'}
    file_extension = file.filename.rsplit('.', 1)[1].lower() if '.' in file.filename else ''

    if file_extension not in allowed_extensions:
        return Response(json.dumps({'error': '不支援的檔案格式，請上傳 .xlsx, .xls 或 .csv 檔案'}, ensure_ascii=False), mimetype='application/json'), 400

    # 取得 AI provider 參數（預設 openai）
    provider = request.form.get('provider', 'openai')

    temp_path = f"temp_{int(time.time())}_{file.filename}"
    file.save(temp_path)

    try:
        result = analyze_excel(temp_path, provider=provider)

        # analyze_excel 現在返回字典：{"description": str, "tags": list}
        # 保持向後兼容
        if isinstance(result, list):
            result = {
                "description": "",
                "tags": result
            }
        elif not isinstance(result, dict):
            result = {
                "description": "",
                "tags": []
            }

        return Response(json.dumps({
            'result': result,
            'description': result.get('description', ''),
            'tags': result.get('tags', []),
            'provider': provider
        }, ensure_ascii=False), mimetype='application/json')
    except Exception as e:
        print(f"Excel/CSV分析API錯誤: {e}")
        return Response(json.dumps({'error': f'分析失敗: {str(e)}'}, ensure_ascii=False), mimetype='application/json'), 500
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)

@app.route('/api/analyze_doc', methods=['POST'])
def api_analyze_doc():
    if 'file' not in request.files:
        return Response(json.dumps({'error': '請上傳Word檔案'}, ensure_ascii=False), mimetype='application/json'), 400

    file = request.files['file']
    if file.filename == '':
        return Response(json.dumps({'error': '未選擇檔案'}, ensure_ascii=False), mimetype='application/json'), 400

    # 檢查檔案類型
    allowed_extensions = {'doc', 'docx'}
    file_extension = file.filename.rsplit('.', 1)[1].lower() if '.' in file.filename else ''

    if file_extension not in allowed_extensions:
        return Response(json.dumps({'error': '不支援的檔案格式，請上傳 .doc 或 .docx 檔案'}, ensure_ascii=False), mimetype='application/json'), 400

    # 取得 AI provider 參數（預設 openai）
    provider = request.form.get('provider', 'openai')

    temp_path = f"temp_{int(time.time())}_{file.filename}"
    file.save(temp_path)

    try:
        result = analyze_doc(temp_path, provider=provider)

        # analyze_doc 返回字典：{"description": str, "tags": list}
        # 保持向後兼容
        if isinstance(result, list):
            result = {
                "description": "",
                "tags": result
            }
        elif not isinstance(result, dict):
            result = {
                "description": "",
                "tags": []
            }

        return Response(json.dumps({
            'result': result,
            'description': result.get('description', ''),
            'tags': result.get('tags', []),
            'provider': provider
        }, ensure_ascii=False), mimetype='application/json')
    except Exception as e:
        print(f"Word文件分析API錯誤: {e}")
        return Response(json.dumps({'error': f'分析失敗: {str(e)}'}, ensure_ascii=False), mimetype='application/json'), 500
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)

@app.route('/api/analyze_text', methods=['POST'])
def api_analyze_text():
    if 'file' not in request.files:
        return Response(json.dumps({'error': '請上傳文字檔案'}, ensure_ascii=False), mimetype='application/json'), 400

    file = request.files['file']
    if file.filename == '':
        return Response(json.dumps({'error': '未選擇檔案'}, ensure_ascii=False), mimetype='application/json'), 400

    # 檢查檔案類型
    allowed_extensions = {'txt', 'json'}
    file_extension = file.filename.rsplit('.', 1)[1].lower() if '.' in file.filename else ''

    if file_extension not in allowed_extensions:
        return Response(json.dumps({'error': '不支援的檔案格式，請上傳 .txt 或 .json 檔案'}, ensure_ascii=False), mimetype='application/json'), 400

    # 取得 AI provider 參數（預設 openai）
    provider = request.form.get('provider', 'openai')

    temp_path = f"temp_{int(time.time())}_{file.filename}"
    file.save(temp_path)

    try:
        result = analyze_text(temp_path, provider=provider)

        # analyze_text 返回字典：{"description": str, "tags": list}
        # 保持向後兼容
        if isinstance(result, list):
            result = {
                "description": "",
                "tags": result
            }
        elif not isinstance(result, dict):
            result = {
                "description": "",
                "tags": []
            }

        return Response(json.dumps({
            'result': result,
            'description': result.get('description', ''),
            'tags': result.get('tags', []),
            'provider': provider
        }, ensure_ascii=False), mimetype='application/json')
    except Exception as e:
        print(f"文字檔案分析API錯誤: {e}")
        return Response(json.dumps({'error': f'分析失敗: {str(e)}'}, ensure_ascii=False), mimetype='application/json'), 500
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)

@app.route('/api/generate_embedding', methods=['POST'])
def api_generate_embedding():
    """根據標籤列表生成向量嵌入"""
    try:
        # 檢查請求數據
        if not request.is_json:
            return Response(json.dumps({'error': '請提供JSON格式的數據'}, ensure_ascii=False), mimetype='application/json'), 400
        
        data = request.get_json()
        
        # 檢查必需參數
        if 'tags' not in data:
            return Response(json.dumps({'error': '缺少必需參數: tags'}, ensure_ascii=False), mimetype='application/json'), 400
        
        tags = data.get('tags', [])
        if not isinstance(tags, list):
            return Response(json.dumps({'error': 'tags必須是陣列格式'}, ensure_ascii=False), mimetype='application/json'), 400
        
        if not tags:
            return Response(json.dumps({'error': '標籤列表不能為空'}, ensure_ascii=False), mimetype='application/json'), 400
        
        # 獲取可選參數
        content = data.get('content', '')
        filename = data.get('filename', 'unknown')
        file_type = data.get('file_type', 'unknown')
        
        print(f"🔍 收到向量生成請求:")
        print(f"   標籤: {tags}")
        print(f"   檔案: {filename} ({file_type})")
        print(f"   內容長度: {len(content)} 字元")
        
        # 生成向量嵌入
        embedding_result = generate_embedding(
            tags_list=tags,
            content=content,
            filename=filename,
            file_type=file_type
        )
        
        if embedding_result.get('success'):
            print(f"✅ 向量生成成功: {filename}")
            
            # 返回成功結果（不包含完整向量，只返回基本資訊）
            response_data = {
                "success": True,
                "filename": embedding_result.get('filename'),
                "file_type": embedding_result.get('file_type'),
                "tags": embedding_result.get('tags'),
                "embedding_dimension": embedding_result.get('embedding_dimension'),
                "token_count": embedding_result.get('token_count'),
                "processing_time": embedding_result.get('processing_time'),
                "embedding_text": embedding_result.get('embedding_text')
            }
            
            return Response(json.dumps(response_data, ensure_ascii=False), mimetype='application/json')
        else:
            print(f"❌ 向量生成失敗: {embedding_result.get('error')}")
            return Response(json.dumps({
                "success": False,
                "error": embedding_result.get('error'),
                "filename": embedding_result.get('filename')
            }, ensure_ascii=False), mimetype='application/json'), 500
            
    except Exception as e:
        print(f"❌ 向量生成API錯誤: {e}")
        return Response(json.dumps({
            "success": False,
            "error": f"API處理失敗: {str(e)}"
        }, ensure_ascii=False), mimetype='application/json'), 500

@app.route('/api/generate_embedding_full', methods=['POST'])
def api_generate_embedding_full():
    """根據標籤列表生成向量嵌入（包含完整向量）"""
    try:
        # 檢查請求數據
        if not request.is_json:
            return Response(json.dumps({'error': '請提供JSON格式的數據'}, ensure_ascii=False), mimetype='application/json'), 400
        
        data = request.get_json()
        
        # 檢查必需參數
        if 'tags' not in data:
            return Response(json.dumps({'error': '缺少必需參數: tags'}, ensure_ascii=False), mimetype='application/json'), 400
        
        tags = data.get('tags', [])
        if not isinstance(tags, list):
            return Response(json.dumps({'error': 'tags必須是陣列格式'}, ensure_ascii=False), mimetype='application/json'), 400
        
        if not tags:
            return Response(json.dumps({'error': '標籤列表不能為空'}, ensure_ascii=False), mimetype='application/json'), 400
        
        # 獲取可選參數
        content = data.get('content', '')
        filename = data.get('filename', 'unknown')
        file_type = data.get('file_type', 'unknown')
        
        print(f"🔍 收到完整向量生成請求:")
        print(f"   標籤: {tags}")
        print(f"   檔案: {filename} ({file_type})")
        print(f"   內容長度: {len(content)} 字元")
        
        # 生成向量嵌入
        embedding_result = generate_embedding(
            tags_list=tags,
            content=content,
            filename=filename,
            file_type=file_type
        )
        
        if embedding_result.get('success'):
            print(f"✅ 完整向量生成成功: {filename}")
            
            # 返回完整結果（包含向量陣列）
            response_data = {
                "success": True,
                "filename": embedding_result.get('filename'),
                "file_type": embedding_result.get('file_type'),
                "tags": embedding_result.get('tags'),
                "embedding": embedding_result.get('embedding'),  # 完整向量陣列
                "embedding_dimension": embedding_result.get('embedding_dimension'),
                "token_count": embedding_result.get('token_count'),
                "processing_time": embedding_result.get('processing_time'),
                "embedding_text": embedding_result.get('embedding_text')
            }
            
            return Response(json.dumps(response_data, ensure_ascii=False), mimetype='application/json')
        else:
            print(f"❌ 向量生成失敗: {embedding_result.get('error')}")
            return Response(json.dumps({
                "success": False,
                "error": embedding_result.get('error'),
                "filename": embedding_result.get('filename')
            }, ensure_ascii=False), mimetype='application/json'), 500
            
    except Exception as e:
        print(f"❌ 完整向量生成API錯誤: {e}")
        return Response(json.dumps({
            "success": False,
            "error": f"API處理失敗: {str(e)}"
        }, ensure_ascii=False), mimetype='application/json'), 500

#===================上傳功能=======================#
@app.route('/api/preview_similar_files', methods=['POST'])
def api_preview_similar_files():
    """預覽相似檔案 - 基於 AI 描述生成向量並搜尋（返回向量供前端暫存）"""
    try:
        if not request.is_json:
            return Response(json.dumps({'error': '請提供JSON格式的數據'}, ensure_ascii=False), mimetype='application/json'), 400

        data = request.get_json()

        # 檢查必需參數 - 改為檢查 description
        if 'description' not in data:
            return Response(json.dumps({'error': '缺少必需參數: description'}, ensure_ascii=False), mimetype='application/json'), 400

        description = data.get('description', '')
        filename = data.get('filename', 'preview')
        file_type = data.get('file_type', 'preview')

        if not description or not description.strip():
            return Response(json.dumps({'error': 'description 不能為空'}, ensure_ascii=False), mimetype='application/json'), 400

        print(f"🔍 預覽相似檔案請求:")
        print(f"   檔案描述: {description}")
        print(f"   檔案名稱: {filename}")
        print(f"   檔案類型: {file_type}")

        # 1. 使用 AI 描述生成向量
        embedding_result = generate_embedding(
            tags_list=[],  # 不使用標籤
            content='',
            description=description,  # 僅使用 AI 描述
            filename=filename,
            file_type=file_type
        )

        if not embedding_result.get('success'):
            return Response(json.dumps({
                "success": False,
                "error": f"向量生成失敗: {embedding_result.get('error')}"
            }, ensure_ascii=False), mimetype='application/json'), 500

        query_vector = embedding_result.get('embedding', [])
        if not query_vector:
            return Response(json.dumps({
                "success": False,
                "error": "未能取得向量資料"
            }, ensure_ascii=False), mimetype='application/json'), 500

        print(f"✅ 向量生成成功，維度: {len(query_vector)}")

        # 2. 使用現有的 RedisVectorSearch 進行相似度搜尋
        try:
            sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            from redis_vector_search import RedisVectorSearch
            vector_search = RedisVectorSearch()

            # 搜尋相似檔案 (閾值降至 0.5 以返回所有檔案，前端根據滑桿即時篩選)
            similar_files = vector_search.find_similar_files_by_vector(
                query_vector=query_vector,
                top_k=100,  # 增加返回數量上限
                similarity_threshold=0.5,  # 降低閾值至 0，返回所有檔案
                use_redis_search=True
            )

            print(f"✅ 找到 {len(similar_files)} 個相似檔案（返回所有結果供前端篩選）")

            # 返回向量供前端暫存，以便上傳時重用
            return Response(json.dumps({
                "success": True,
                "vector": query_vector,  # 返回完整向量供前端暫存
                "similar_files": similar_files,
                "similar_files_count": len(similar_files),
                "description": description,
                "vector_dimension": len(query_vector),
                "token_count": embedding_result.get('token_count', 0),
                "processing_time": embedding_result.get('processing_time', 0)
            }, ensure_ascii=False), mimetype='application/json')

        except ImportError as e:
            return Response(json.dumps({
                "success": False,
                "error": f"無法載入向量搜尋模組: {str(e)}"
            }, ensure_ascii=False), mimetype='application/json'), 500

    except Exception as e:
        print(f"❌ 預覽相似檔案API錯誤: {e}")
        import traceback
        print(f"   詳細錯誤: {traceback.format_exc()}")
        return Response(json.dumps({
            "success": False,
            "error": f"API處理失敗: {str(e)}"
        }, ensure_ascii=False), mimetype='application/json'), 500

@app.route('/api/upload_click', methods=['POST'])
def api_upload_click():
    """處理檔案上傳，儲存到 uploads 目錄並生成向量嵌入"""
    try:
        # 接收檔案
        file = request.files.get('file')
        if not file:
            return Response(json.dumps({'error': '請上傳檔案'}, ensure_ascii=False), mimetype='application/json'), 400

        if file.filename == '':
            return Response(json.dumps({'error': '未選擇檔案'}, ensure_ascii=False), mimetype='application/json'), 400

        # 接收其他資料
        try:
            ai_tags = json.loads(request.form.get('ai_tags', '[]'))
            user_tags = json.loads(request.form.get('user_tags', '[]'))
        except json.JSONDecodeError:
            return Response(json.dumps({'error': 'ai_tags 或 user_tags 格式錯誤'}, ensure_ascii=False), mimetype='application/json'), 400

        filename = request.form.get('filename', file.filename)
        file_type = request.form.get('file_type', '')
        model = request.form.get('model', '')
        description = request.form.get('description', '')  # 接收使用者編輯的描述
        original_description = request.form.get('original_description', '')  # AI 原始描述
        preview_vector_str = request.form.get('preview_vector', '')  # 預覽階段生成的向量
        # frontend_storage_path 已移除，改由後端決定儲存路徑

        # 合併所有標籤用於語意向量分析
        all_tags = ai_tags + user_tags

        # 驗證參數
        if not isinstance(ai_tags, list):
            return Response(json.dumps({'error': 'ai_tags必須是陣列格式'}, ensure_ascii=False), mimetype='application/json'), 400

        if not isinstance(user_tags, list):
            return Response(json.dumps({'error': 'user_tags必須是陣列格式'}, ensure_ascii=False), mimetype='application/json'), 400

        if not filename:
            return Response(json.dumps({'error': '檔案名稱不能為空'}, ensure_ascii=False), mimetype='application/json'), 400

        if not file_type:
            return Response(json.dumps({'error': '檔案類型不能為空'}, ensure_ascii=False), mimetype='application/json'), 400

        if not model:
            return Response(json.dumps({'error': '模型參數不能為空'}, ensure_ascii=False), mimetype='application/json'), 400

        # 判斷描述是否被修改
        description_changed = description != original_description
        has_preview_vector = bool(preview_vector_str and preview_vector_str.strip())

        print(f"🔍 收到檔案上傳請求:")
        print(f"   檔案名稱: {filename}")
        print(f"   檔案類型: {file_type}")
        print(f"   模型: {model}")
        print(f"   檔案描述: {description if description else '無描述'}")
        print(f"   原始描述: {original_description if original_description else '無原始描述'}")
        print(f"   描述是否修改: {'是' if description_changed else '否'}")
        print(f"   有預覽向量: {'是' if has_preview_vector else '否'}")
        print(f"   AI標籤數量: {len(ai_tags)}")
        print(f"   AI標籤內容: {ai_tags}")
        print(f"   用戶標籤數量: {len(user_tags)}")
        print(f"   用戶標籤內容: {user_tags}")
        print(f"   總標籤數量: {len(all_tags)}")

        # 儲存檔案到磁碟（使用後端 STORAGE_HOT_PATH 設定）
        file_uuid = str(uuid.uuid4())

        # 使用後端設定的儲存路徑 (從 StorageConfig 取得)
        uploads_dir = StorageConfig.STORAGE_HOT_PATH

        # 確保目錄存在
        if not os.path.exists(uploads_dir):
            try:
                os.makedirs(uploads_dir, exist_ok=True)
                print(f"✅ 建立儲存目錄: {uploads_dir}")
            except Exception as e:
                print(f"❌ 建立目錄失敗: {e}")
                return Response(json.dumps({'error': f'無法建立儲存目錄: {str(e)}'}, ensure_ascii=False), mimetype='application/json'), 500

        # 取得副檔名
        file_extension = os.path.splitext(filename)[1]  # 例如: .pdf, .jpg, .txt

        # 只使用 uuid + 副檔名 (實體檔案路徑)
        physical_file_path = os.path.join(uploads_dir, f"{file_uuid}{file_extension}")

        # 計算相對路徑 (用於 DB 儲存與前端存取)
        # 從 STORAGE_HOT_PATH 提取相對路徑部分
        # 例如: C:/.../public/uploads/hot_storage -> /uploads/hot_storage
        relative_path = f"/uploads/hot_storage/{file_uuid}{file_extension}"

        print(f"📁 檔案將儲存到: {physical_file_path}")
        print(f"📁 DB 相對路徑: {relative_path}")
        print(f"   UUID: {file_uuid}")
        print(f"   副檔名: {file_extension}")

        try:
            file.save(physical_file_path)
            print(f"💾 檔案已儲存到: {physical_file_path}")
        except Exception as e:
            print(f"❌ 檔案儲存失敗: {e}")
            return Response(json.dumps({'error': f'檔案儲存失敗: {str(e)}'}, ensure_ascii=False), mimetype='application/json'), 500

        # 條件式向量生成：如果描述未修改且有預覽向量，則重用；否則重新生成
        if not description_changed and has_preview_vector:
            # 描述未修改，重用預覽向量
            print(f"🔄 描述未修改，重用預覽階段的向量")
            try:
                vector = json.loads(preview_vector_str)
                print(f"✅ 成功解析預覽向量，維度: {len(vector)}")

                # 模擬 embedding_result 格式
                embedding_result = {
                    'success': True,
                    'embedding': vector,
                    'token_count': 0,  # 重用向量不消耗 token
                    'reused': True  # 標記為重用
                }
            except (json.JSONDecodeError, ValueError) as e:
                print(f"❌ 預覽向量解析失敗: {e}，將重新生成")
                # 解析失敗，重新生成
                embedding_result = generate_embedding(
                    tags_list=[],
                    content='',
                    description=description,
                    filename=filename,
                    file_type=file_type
                )
        else:
            # 描述已修改或沒有預覽向量，重新生成
            if description_changed:
                print(f"🔄 描述已修改，重新生成向量")
            else:
                print(f"🔄 無預覽向量，生成新向量")

            embedding_result = generate_embedding(
                tags_list=[],  # 不使用標籤進行語意分析
                content='',  # 上傳點擊沒有內容
                description=description,  # 僅使用使用者編輯的最新描述
                filename=filename,
                file_type=file_type
            )

        if embedding_result.get('success'):
            if embedding_result.get('reused'):
                print(f"✅ 向量重用成功: {filename}")
            else:
                print(f"✅ 向量生成成功: {filename}")

            # 調用 Redis 服務儲存資料
            try:
                print(f"💾 開始儲存到 Redis...")

                # 獲取 Redis 服務實例
                redis_service = get_redis_service()

                # 準備儲存資料
                llm_tags = ai_tags  # AI 生成的標籤
                user_tags_param = user_tags  # 用戶添加的標籤
                vector = embedding_result.get('embedding', [])
                model_used = model  # 使用傳入的模型參數
                cost = embedding_result.get('token_count', 0) * 0.00002  # 估算成本

                # 儲存到 Redis（使用相同的 UUID，並包含 description 和 file_path）
                # 注意: file_path 儲存相對路徑，方便前端直接存取
                redis_uuid = redis_service.store_file_data(
                    filename=filename,
                    llm_tags=llm_tags,
                    user_tags=user_tags_param,
                    vector=vector,
                    model_used=model_used,
                    cost=cost,
                    description=description,  # 儲存使用者編輯的描述
                    file_uuid=file_uuid,  # 傳入相同的 UUID
                    file_path=relative_path  # 儲存相對路徑 (例: /uploads/hot_storage/uuid.jpg)
                )

                print(f"✅ Redis 儲存成功: {redis_uuid}")

                # 新檔案進入 HOT 層，檢查容量是否超過門檻並即時降溫
                maybe_trigger_capacity_cooling()

                # 返回成功結果
                response_data = {
                    "success": True,
                    "uuid": file_uuid
                }

            except Exception as redis_error:
                print(f"⚠️ Redis 儲存失敗: {redis_error}")
                import traceback
                print(f"   詳細錯誤: {traceback.format_exc()}")

                # Redis 失敗不影響主要功能，仍然返回成功
                response_data = {
                    "success": True,
                    "uuid": file_uuid,
                    "redis_stored": False,
                    "redis_error": str(redis_error)
                }

            return Response(json.dumps(response_data, ensure_ascii=False), mimetype='application/json')
        else:
            print(f"❌ 向量生成失敗: {embedding_result.get('error')}")
            # 向量生成失敗時刪除已儲存的檔案
            if os.path.exists(physical_file_path):
                os.remove(physical_file_path)
                print(f"🗑️ 已刪除檔案: {physical_file_path}")

            return Response(json.dumps({
                "success": False,
                "error": embedding_result.get('error', '向量生成失敗'),
                "filename": filename
            }, ensure_ascii=False), mimetype='application/json'), 500
            
    except Exception as e:
        print(f"❌ 上傳點擊API錯誤: {e}")
        return Response(json.dumps({
            "success": False,
            "error": f"API處理失敗: {str(e)}"
        }, ensure_ascii=False), mimetype='application/json'), 500


@app.route('/api/vector_search', methods=['POST'])
def api_vector_search():
    """
    向量相似搜尋 API
    支援基於 UUID 或直接向量的相似度搜尋
    """
    try:
        data = request.get_json()
        if not data:
            return Response(json.dumps({
                "success": False,
                "error": "請提供 JSON 資料"
            }, ensure_ascii=False), mimetype='application/json'), 400

        # 導入 RedisVectorSearch
        try:
            sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            from redis_vector_search import RedisVectorSearch
            vector_search = RedisVectorSearch()
        except ImportError as e:
            return Response(json.dumps({
                "success": False,
                "error": f"無法載入向量搜尋模組: {str(e)}"
            }, ensure_ascii=False), mimetype='application/json'), 500

        # 獲取參數
        target_uuid = data.get('target_uuid')
        query_vector = data.get('query_vector')
        top_k = data.get('top_k', 5)
        similarity_threshold = data.get('similarity_threshold', 0.5)  # 降低預設閾值至 0.5
        use_redis_search = data.get('use_redis_search', True)
        compare_methods = data.get('compare_methods', False)

        # 驗證參數
        if not target_uuid and not query_vector:
            return Response(json.dumps({
                "success": False,
                "error": "請提供 target_uuid 或 query_vector"
            }, ensure_ascii=False), mimetype='application/json'), 400

        try:
            top_k = int(top_k)
            similarity_threshold = float(similarity_threshold)
        except ValueError:
            return Response(json.dumps({
                "success": False,
                "error": "top_k 必須是整數，similarity_threshold 必須是浮點數"
            }, ensure_ascii=False), mimetype='application/json'), 400

        start_time = time.time()

        # 根據不同的搜尋模式執行
        if compare_methods and query_vector:
            # 性能比較模式
            comparison = vector_search.compare_search_methods(
                query_vector, top_k, similarity_threshold
            )
            processing_time = time.time() - start_time

            return Response(json.dumps({
                "success": True,
                "mode": "performance_comparison",
                "comparison": comparison,
                "processing_time": processing_time,
                "parameters": {
                    "top_k": top_k,
                    "similarity_threshold": similarity_threshold
                }
            }, ensure_ascii=False), mimetype='application/json')

        elif target_uuid:
            # 基於 UUID 搜尋
            similar_files = vector_search.find_similar_files_by_uuid(
                target_uuid, top_k, similarity_threshold, use_redis_search
            )
            processing_time = time.time() - start_time

            return Response(json.dumps({
                "success": True,
                "mode": "uuid_search",
                "target_uuid": target_uuid,
                "results_count": len(similar_files),
                "similar_files": similar_files,
                "processing_time": processing_time,
                "search_method": "redis_search" if use_redis_search else "brute_force",
                "parameters": {
                    "top_k": top_k,
                    "similarity_threshold": similarity_threshold
                }
            }, ensure_ascii=False), mimetype='application/json')

        elif query_vector:
            # 基於向量搜尋
            if not isinstance(query_vector, list):
                return Response(json.dumps({
                    "success": False,
                    "error": "query_vector 必須是浮點數陣列"
                }, ensure_ascii=False), mimetype='application/json'), 400

            similar_files = vector_search.find_similar_files_by_vector(
                query_vector, top_k, similarity_threshold, use_redis_search
            )
            processing_time = time.time() - start_time

            return Response(json.dumps({
                "success": True,
                "mode": "vector_search",
                "query_vector_dimension": len(query_vector),
                "results_count": len(similar_files),
                "similar_files": similar_files,
                "processing_time": processing_time,
                "search_method": "redis_search" if use_redis_search else "brute_force",
                "parameters": {
                    "top_k": top_k,
                    "similarity_threshold": similarity_threshold
                }
            }, ensure_ascii=False), mimetype='application/json')

    except Exception as e:
        print(f"❌ 向量搜尋 API 錯誤: {e}")
        import traceback
        print(f"   詳細錯誤: {traceback.format_exc()}")

        return Response(json.dumps({
            "success": False,
            "error": f"API處理失敗: {str(e)}"
        }, ensure_ascii=False), mimetype='application/json'), 500


@app.route('/api/semantic_search', methods=['POST'])
def api_semantic_search():
    """
    語意搜尋 API - 基於自然語言查詢搜索相似文件

    請求格式：
    {
        "query": "使用者輸入的語意描述",  // 必需
        "top_k": 10,  // 可選，默認 10
        "similarity_threshold": 0.5,  // 可選，默認 0.5 (建議範圍: 0.4-0.7)
        "use_redis_search": true  // 可選，默認 true (使用 HNSW 索引)
    }

    相似度分級：
    - 0.8-1.0: 非常相似 (very_high)
    - 0.65-0.8: 高度相似 (high)
    - 0.5-0.65: 中度相似 (medium)
    - 0.4-0.5: 低度相似 (low)

    響應格式：
    {
        "success": true,
        "query": "...",
        "results_count": 5,
        "results": [
            {
                "uuid": "檔案 ID",
                "filename": "檔案名稱",
                "llm_tags": [...],
                "user_tags": [...],
                "similarity": 0.85,
                ...
            }
        ],
        "processing_time": 0.234,
        "parameters": {...}
    }
    """
    try:
        # 1. 獲取並驗證請求數據
        data = request.get_json()
        if not data:
            return Response(json.dumps({
                "success": False,
                "error": "請提供 JSON 資料"
            }, ensure_ascii=False), mimetype='application/json'), 400

        # 2. 獲取查詢參數
        query = data.get('query')
        top_k = data.get('top_k', 100)  # 增加預設返回數量
        similarity_threshold = data.get('similarity_threshold', 0.3)  # 預設返回所有結果
        use_redis_search = data.get('use_redis_search', True)

        # 3. 驗證必需參數
        if not query:
            return Response(json.dumps({
                "success": False,
                "error": "請提供 query 參數（語意描述）"
            }, ensure_ascii=False), mimetype='application/json'), 400

        if not isinstance(query, str) or not query.strip():
            return Response(json.dumps({
                "success": False,
                "error": "query 必須是非空字符串"
            }, ensure_ascii=False), mimetype='application/json'), 400

        # 4. 驗證可選參數類型
        try:
            top_k = int(top_k)
            similarity_threshold = float(similarity_threshold)

            if top_k <= 0:
                return Response(json.dumps({
                    "success": False,
                    "error": "top_k 必須大於 0"
                }, ensure_ascii=False), mimetype='application/json'), 400

            if not 0 <= similarity_threshold <= 1:
                return Response(json.dumps({
                    "success": False,
                    "error": "similarity_threshold 必須在 0 到 1 之間"
                }, ensure_ascii=False), mimetype='application/json'), 400

        except ValueError:
            return Response(json.dumps({
                "success": False,
                "error": "top_k 必須是整數，similarity_threshold 必須是浮點數"
            }, ensure_ascii=False), mimetype='application/json'), 400

        print(f"\n🔍 語意搜尋 API 請求")
        print(f"   查詢: {query}")
        print(f"   Top K: {top_k}")
        print(f"   相似度閾值: {similarity_threshold}")
        print(f"   使用 Redis Search: {use_redis_search}")

        start_time = time.time()

        # 5. 使用 generate_embedding 生成查詢向量
        print(f"🔄 步驟 1: 生成查詢向量...")
        try:
            embedding_result = generate_embedding(
                tags_list=[],  # 不使用標籤
                content='',  # 不使用內容
                description=query,  # 使用查詢文本作為描述
                filename='semantic_query',
                file_type='query'
            )

            if not embedding_result.get('success'):
                return Response(json.dumps({
                    "success": False,
                    "error": f"向量生成失敗: {embedding_result.get('error', '未知錯誤')}"
                }, ensure_ascii=False), mimetype='application/json'), 500

            query_vector = embedding_result.get('embedding')
            if not query_vector:
                return Response(json.dumps({
                    "success": False,
                    "error": "向量生成結果為空"
                }, ensure_ascii=False), mimetype='application/json'), 500

            print(f"✅ 查詢向量生成成功（維度: {len(query_vector)}）")

        except Exception as e:
            print(f"❌ 向量生成錯誤: {e}")
            import traceback
            print(f"   詳細錯誤: {traceback.format_exc()}")
            return Response(json.dumps({
                "success": False,
                "error": f"向量生成失敗: {str(e)}"
            }, ensure_ascii=False), mimetype='application/json'), 500

        # 6. 使用 RedisVectorSearch 進行相似度搜尋
        print(f"🔄 步驟 2: 搜索相似文件...")
        try:
            sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            from redis_vector_search import RedisVectorSearch
            vector_search = RedisVectorSearch()

            similar_files = vector_search.find_similar_files_by_vector(
                query_vector=query_vector,
                top_k=top_k,
                similarity_threshold=similarity_threshold,
                use_redis_search=use_redis_search
            )

            print(f"✅ 搜索完成，找到 {len(similar_files)} 個相似文件")

        except ImportError as e:
            print(f"❌ 無法載入向量搜尋模組: {e}")
            return Response(json.dumps({
                "success": False,
                "error": f"無法載入向量搜尋模組: {str(e)}"
            }, ensure_ascii=False), mimetype='application/json'), 500
        except Exception as e:
            print(f"❌ 向量搜尋錯誤: {e}")
            import traceback
            print(f"   詳細錯誤: {traceback.format_exc()}")
            return Response(json.dumps({
                "success": False,
                "error": f"向量搜尋失敗: {str(e)}"
            }, ensure_ascii=False), mimetype='application/json'), 500

        processing_time = time.time() - start_time

        # 7. 返回搜索結果
        print(f"✅ 語意搜尋完成（耗時: {processing_time:.3f}s）\n")

        return Response(json.dumps({
            "success": True,
            "query": query,
            "query_embedding_dimension": len(query_vector),
            "results_count": len(similar_files),
            "results": similar_files,  # 使用 "results" 而不是 "similar_files" 以符合用戶期望格式
            "processing_time": processing_time,
            "search_method": "redis_search" if use_redis_search else "brute_force",
            "parameters": {
                "top_k": top_k,
                "similarity_threshold": similarity_threshold,
                "use_redis_search": use_redis_search
            }
        }, ensure_ascii=False), mimetype='application/json')

    except Exception as e:
        print(f"❌ 語意搜尋 API 錯誤: {e}")
        import traceback
        print(f"   詳細錯誤: {traceback.format_exc()}")

        return Response(json.dumps({
            "success": False,
            "error": f"API處理失敗: {str(e)}"
        }, ensure_ascii=False), mimetype='application/json'), 500


@app.route('/api/rag-query', methods=['POST'])
def api_rag_query():
    """
    RAG 問答 API - 自然語言提問 → 雙軌檢索 → LLM 生成答案 + 引用來源

    請求格式：
    {
        "query": "使用者問題",          // 必需
        "top_k": 5,                     // 可選，預設 5
        "similarity_threshold": 0.5,    // 可選，預設 0.5
        "provider": "openai"            // 可選，"openai"、"gemini" 或 "ollama"（本地），預設 openai
    }

    響應格式：
    {
        "success": true,
        "query": "...",
        "answer": "...",
        "sources": [ {uuid, filename, description, tags, similarity, retrieved_by} ],
        "source_count": 5,
        "provider": "openai",
        "processing_time": 1.23
    }
    """
    try:
        # 1. 驗證請求
        data = request.get_json(silent=True)
        if not data:
            return Response(json.dumps({
                "success": False, "error": "請提供 JSON 資料"
            }, ensure_ascii=False), mimetype='application/json'), 400

        query = data.get('query')
        if not query or not isinstance(query, str) or not query.strip():
            return Response(json.dumps({
                "success": False, "error": "請提供 query 參數（非空字串）"
            }, ensure_ascii=False), mimetype='application/json'), 400

        provider = data.get('provider', 'openai')
        if provider not in ('openai', 'gemini', 'ollama'):
            return Response(json.dumps({
                "success": False,
                "error": "provider 只能是 'openai'、'gemini' 或 'ollama'"
            }, ensure_ascii=False), mimetype='application/json'), 400

        try:
            top_k = int(data.get('top_k', 5))
            similarity_threshold = float(data.get('similarity_threshold', 0.4))
        except (ValueError, TypeError):
            return Response(json.dumps({
                "success": False,
                "error": "top_k 必須是整數，similarity_threshold 必須是浮點數"
            }, ensure_ascii=False), mimetype='application/json'), 400

        if top_k <= 0 or not 0 <= similarity_threshold <= 1:
            return Response(json.dumps({
                "success": False,
                "error": "top_k 須大於 0，similarity_threshold 須介於 0~1"
            }, ensure_ascii=False), mimetype='application/json'), 400

        # 2. 執行 RAG 問答
        start_time = time.time()
        result = rag_query(
            query=query.strip(),
            top_k=top_k,
            similarity_threshold=similarity_threshold,
            provider=provider,
        )
        processing_time = time.time() - start_time

        return Response(json.dumps({
            "success": True,
            "query": query,
            "answer": result.get("answer"),
            "sources": result.get("sources", []),
            "source_count": result.get("source_count", 0),
            "provider": result.get("provider", provider),
            "processing_time": processing_time
        }, ensure_ascii=False), mimetype='application/json')

    except Exception as e:
        print(f"❌ RAG 問答 API 錯誤: {e}")
        import traceback
        print(f"   詳細錯誤: {traceback.format_exc()}")
        return Response(json.dumps({
            "success": False,
            "error": f"API處理失敗: {str(e)}"
        }, ensure_ascii=False), mimetype='application/json'), 500


@app.route('/api/vector_index_info', methods=['GET'])
def api_vector_index_info():
    """
    獲取向量索引資訊 API
    """
    try:
        # 導入 RedisVectorSearch
        try:
            sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            from redis_vector_search import RedisVectorSearch
            vector_search = RedisVectorSearch()
        except ImportError as e:
            return Response(json.dumps({
                "success": False,
                "error": f"無法載入向量搜尋模組: {str(e)}"
            }, ensure_ascii=False), mimetype='application/json'), 500

        # 獲取索引資訊
        index_info = vector_search.get_index_info()

        return Response(json.dumps({
            "success": True,
            "index_info": index_info
        }, ensure_ascii=False), mimetype='application/json')

    except Exception as e:
        print(f"❌ 向量索引資訊 API 錯誤: {e}")
        return Response(json.dumps({
            "success": False,
            "error": f"API處理失敗: {str(e)}"
        }, ensure_ascii=False), mimetype='application/json'), 500


@app.route('/api/recreate_vector_index', methods=['POST'])
def api_recreate_vector_index():
    """
    重新創建向量索引 API
    """
    try:
        # 導入 RedisVectorSearch
        try:
            sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            from redis_vector_search import RedisVectorSearch
            vector_search = RedisVectorSearch()
        except ImportError as e:
            return Response(json.dumps({
                "success": False,
                "error": f"無法載入向量搜尋模組: {str(e)}"
            }, ensure_ascii=False), mimetype='application/json'), 500

        # 重新創建索引
        success = vector_search.recreate_index()

        if success:
            return Response(json.dumps({
                "success": True,
                "message": "向量索引重新創建成功",
                "index_name": vector_search.redis_service.VECTOR_INDEX_NAME
            }, ensure_ascii=False), mimetype='application/json')
        else:
            return Response(json.dumps({
                "success": False,
                "error": "向量索引重新創建失敗"
            }, ensure_ascii=False), mimetype='application/json'), 500

    except Exception as e:
        print(f"❌ 重新創建向量索引 API 錯誤: {e}")
        return Response(json.dumps({
            "success": False,
            "error": f"API處理失敗: {str(e)}"
        }, ensure_ascii=False), mimetype='application/json'), 500


#====================== 檔案庫管理 API =======================#

@app.route('/api/files', methods=['GET'])
def api_get_files():
    """
    獲取檔案庫列表 API
    支援分頁、排序、過濾
    """
    try:
        # 獲取查詢參數
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 20, type=int)
        sort_by = request.args.get('sort_by', 'upload_time')  # upload_time, filename, size
        order = request.args.get('order', 'desc')  # asc, desc
        file_type = request.args.get('file_type', '')  # 過濾檔案類型
        search = request.args.get('search', '')  # 搜尋檔案名

        # 獲取 Redis 服務
        redis_service = get_redis_service()
        all_files = redis_service.list_all_files()

        if not all_files:
            return Response(json.dumps({
                "success": True,
                "files": [],
                "total_files": 0,
                "page": page,
                "per_page": per_page,
                "total_pages": 0
            }, ensure_ascii=False), mimetype='application/json')

        # 處理每個檔案的資料格式
        formatted_files = []
        for file_data in all_files:
            try:
                # 計算檔案大小 (模擬)
                filename = file_data.get('filename', 'unknown')
                file_extension = filename.split('.')[-1].lower() if '.' in filename else 'unknown'

                # 根據檔案類型模擬大小
                size_mb = 1.0  # 預設 1MB
                if file_extension in ['jpg', 'jpeg', 'png', 'gif']:
                    size_mb = 2.5
                elif file_extension in ['mp4', 'avi', 'mov']:
                    size_mb = 15.0
                elif file_extension in ['mp3', 'wav']:
                    size_mb = 5.0
                elif file_extension == 'pdf':
                    size_mb = 1.2

                formatted_file = {
                    "uuid": file_data.get('uuid', 'unknown'),
                    "filename": filename,
                    "file_type": file_extension,
                    "size_mb": size_mb,
                    "upload_time": file_data.get('analysis_time', '2024/1/15'),
                    "llm_tags": file_data.get('llm_tags', []),
                    "user_tags": file_data.get('user_tags', []),
                    "model_used": file_data.get('model_used', 'gpt-4o'),
                    "cost": file_data.get('cost', 0.0),
                    "has_vector": bool(file_data.get('vector')),
                    "vector_dimension": len(file_data.get('vector', [])) if file_data.get('vector') else 0,
                    "url": file_data.get('file_path', '')  # 假設 file_path 是可用的 URL
                }

                # 過濾檔案類型
                if file_type and file_extension != file_type:
                    continue

                # 搜尋檔案名
                if search and search.lower() not in filename.lower():
                    continue

                formatted_files.append(formatted_file)

            except Exception as e:
                print(f"⚠️ 處理檔案資料失敗: {e}")
                continue

        # 排序
        reverse_order = (order == 'desc')
        if sort_by == 'filename':
            formatted_files.sort(key=lambda x: x['filename'], reverse=reverse_order)
        elif sort_by == 'size':
            formatted_files.sort(key=lambda x: x['size_mb'], reverse=reverse_order)
        elif sort_by == 'upload_time':
            formatted_files.sort(key=lambda x: x['upload_time'], reverse=reverse_order)

        # 分頁
        total_files = len(formatted_files)
        total_pages = (total_files + per_page - 1) // per_page
        start_idx = (page - 1) * per_page
        end_idx = start_idx + per_page
        paginated_files = formatted_files[start_idx:end_idx]

        return Response(json.dumps({
            "success": True,
            "files": paginated_files,
            "total_files": total_files,
            "page": page,
            "per_page": per_page,
            "total_pages": total_pages,
            "filters": {
                "file_type": file_type,
                "search": search,
                "sort_by": sort_by,
                "order": order
            }
        }, ensure_ascii=False), mimetype='application/json')

    except Exception as e:
        print(f"❌ 獲取檔案列表 API 錯誤: {e}")
        return Response(json.dumps({
            "success": False,
            "error": f"API處理失敗: {str(e)}"
        }, ensure_ascii=False), mimetype='application/json'), 500


@app.route('/api/files/<file_uuid>', methods=['GET'])
def api_get_file_detail(file_uuid):
    """
    獲取檔案詳細資訊 API
    """
    try:
        # 獲取 Redis 服務
        redis_service = get_redis_service()
        file_data = redis_service.get_file_data(file_uuid)

        if not file_data:
            return Response(json.dumps({
                "success": False,
                "error": f"檔案 {file_uuid} 不存在"
            }, ensure_ascii=False), mimetype='application/json'), 404

        # 格式化檔案詳細資訊
        filename = file_data.get('filename', 'unknown')
        file_extension = filename.split('.')[-1].lower() if '.' in filename else 'unknown'

        # 計算檔案大小 (模擬)
        size_mb = 1.0
        if file_extension in ['jpg', 'jpeg', 'png', 'gif']:
            size_mb = 2.5
        elif file_extension in ['mp4', 'avi', 'mov']:
            size_mb = 15.0
        elif file_extension in ['mp3', 'wav']:
            size_mb = 5.0
        elif file_extension == 'pdf':
            size_mb = 1.2

        detailed_file = {
            "uuid": file_uuid,
            "filename": filename,
            "file_type": file_extension,
            "size_mb": size_mb,
            "upload_time": file_data.get('analysis_time', '2024/1/15'),
            "llm_tags": file_data.get('llm_tags', []),
            "user_tags": file_data.get('user_tags', []),
            "model_used": file_data.get('model_used', 'gpt-4o'),
            "cost": file_data.get('cost', 0.0),
            "has_vector": bool(file_data.get('vector')),
            "vector_dimension": len(file_data.get('vector', [])) if file_data.get('vector') else 0,
            "vector_preview": file_data.get('vector', [])[:10] if file_data.get('vector') else [],  # 前10個向量值預覽
            "raw_data": file_data  # 完整原始資料
        }

        return Response(json.dumps({
            "success": True,
            "file": detailed_file
        }, ensure_ascii=False), mimetype='application/json')

    except Exception as e:
        print(f"❌ 獲取檔案詳細資訊 API 錯誤: {e}")
        return Response(json.dumps({
            "success": False,
            "error": f"API處理失敗: {str(e)}"
        }, ensure_ascii=False), mimetype='application/json'), 500


@app.route('/api/files/<file_uuid>/preview', methods=['GET'])
def api_preview_file(file_uuid):
    """
    預覽檔案 API - 返回檔案 URL 並增加熱度 (+5)

    此端點用於前端預覽檔案時呼叫，會：
    1. 檢查檔案是否存在
    2. 追蹤存取事件（增加熱度 +5）
    3. 返回檔案的存取 URL

    Response:
    {
        "success": true,
        "uuid": "...",
        "filename": "...",
        "url": "/uploads/hot_storage/uuid.jpg",
        "heat_tracked": true,
        "heat_score": 55.0
    }
    """
    try:
        print(f"\n👁️ 預覽檔案請求: {file_uuid}")

        # 獲取 Redis 服務
        redis_service = get_redis_service()
        file_data = redis_service.get_file_data(file_uuid)

        if not file_data:
            return Response(json.dumps({
                "success": False,
                "error": f"檔案 {file_uuid} 不存在"
            }, ensure_ascii=False), mimetype='application/json'), 404

        filename = file_data.get('filename', 'unknown')
        file_path = file_data.get('file_path', '')
        current_heat = float(file_data.get('heat_score', 50.0))

        print(f"   檔案名稱: {filename}")
        print(f"   目前熱度: {current_heat}")

        # 追蹤存取事件（增加熱度 +5）
        heat_tracked = False
        new_heat_score = current_heat

        access_tracker = get_access_tracker()
        if access_tracker:
            print(f"   🔥 追蹤預覽存取...")
            heat_tracked = access_tracker.track_access(file_uuid, "preview")
            if heat_tracked:
                # 重新取得更新後的熱度
                updated_data = redis_service.get_file_data(file_uuid)
                new_heat_score = float(updated_data.get('heat_score', current_heat))
                print(f"   ✅ 熱度更新: {current_heat} -> {new_heat_score}")
                # 存取可能將 COLD 檔升級回 HOT，檢查容量並即時降溫
                maybe_trigger_capacity_cooling()
        else:
            print(f"   ⚠️ AccessTracker 未啟用，跳過熱度追蹤")

        return Response(json.dumps({
            "success": True,
            "uuid": file_uuid,
            "filename": filename,
            "url": file_path,
            "heat_tracked": heat_tracked,
            "previous_heat": current_heat,
            "heat_score": new_heat_score
        }, ensure_ascii=False), mimetype='application/json')

    except Exception as e:
        print(f"❌ 預覽檔案 API 錯誤: {e}")
        import traceback
        print(f"   詳細錯誤: {traceback.format_exc()}")
        return Response(json.dumps({
            "success": False,
            "error": f"API處理失敗: {str(e)}"
        }, ensure_ascii=False), mimetype='application/json'), 500


@app.route('/api/files/<file_uuid>/download', methods=['GET'])
def api_download_file(file_uuid):
    """
    下載檔案 API - 返回檔案並增加熱度 (+10)

    此端點用於前端下載檔案時呼叫，會：
    1. 檢查檔案是否存在
    2. 追蹤存取事件（增加熱度 +10）
    3. 返回檔案供下載

    Query Parameters:
        track_only (optional): 如果為 true，只追蹤熱度不返回檔案（用於前端自行處理下載的情況）

    Response (track_only=true):
    {
        "success": true,
        "uuid": "...",
        "filename": "...",
        "url": "/uploads/hot_storage/uuid.jpg",
        "heat_tracked": true,
        "heat_score": 60.0
    }

    Response (track_only=false):
    直接返回檔案內容 (application/octet-stream)
    """
    try:
        print(f"\n📥 下載檔案請求: {file_uuid}")

        track_only = request.args.get('track_only', 'false').lower() == 'true'

        # 獲取 Redis 服務
        redis_service = get_redis_service()
        file_data = redis_service.get_file_data(file_uuid)

        if not file_data:
            return Response(json.dumps({
                "success": False,
                "error": f"檔案 {file_uuid} 不存在"
            }, ensure_ascii=False), mimetype='application/json'), 404

        filename = file_data.get('filename', 'unknown')
        file_path = file_data.get('file_path', '')
        current_heat = float(file_data.get('heat_score', 50.0))

        print(f"   檔案名稱: {filename}")
        print(f"   目前熱度: {current_heat}")
        print(f"   僅追蹤模式: {track_only}")

        # 追蹤存取事件（增加熱度 +10）
        heat_tracked = False
        new_heat_score = current_heat

        access_tracker = get_access_tracker()
        if access_tracker:
            print(f"   🔥 追蹤下載存取...")
            heat_tracked = access_tracker.track_access(file_uuid, "download")
            if heat_tracked:
                # 重新取得更新後的熱度
                updated_data = redis_service.get_file_data(file_uuid)
                new_heat_score = float(updated_data.get('heat_score', current_heat))
                print(f"   ✅ 熱度更新: {current_heat} -> {new_heat_score}")
                # 存取可能將 COLD 檔升級回 HOT，檢查容量並即時降溫
                maybe_trigger_capacity_cooling()
        else:
            print(f"   ⚠️ AccessTracker 未啟用，跳過熱度追蹤")

        # 如果是僅追蹤模式，返回 JSON
        if track_only:
            return Response(json.dumps({
                "success": True,
                "uuid": file_uuid,
                "filename": filename,
                "url": file_path,
                "heat_tracked": heat_tracked,
                "previous_heat": current_heat,
                "heat_score": new_heat_score
            }, ensure_ascii=False), mimetype='application/json')

        # 否則返回實際檔案
        # 將相對路徑轉換為絕對路徑
        physical_file_path = ''
        if file_path:
            if file_path.startswith('/uploads'):
                physical_file_path = os.path.join(PUBLIC_FOLDER, file_path.lstrip('/'))
            else:
                physical_file_path = file_path

        if not physical_file_path or not os.path.exists(physical_file_path):
            return Response(json.dumps({
                "success": False,
                "error": f"檔案不存在於磁碟: {file_path}"
            }, ensure_ascii=False), mimetype='application/json'), 404

        print(f"   📁 返回檔案: {physical_file_path}")

        return send_file(
            physical_file_path,
            as_attachment=True,
            download_name=filename
        )

    except Exception as e:
        print(f"❌ 下載檔案 API 錯誤: {e}")
        import traceback
        print(f"   詳細錯誤: {traceback.format_exc()}")
        return Response(json.dumps({
            "success": False,
            "error": f"API處理失敗: {str(e)}"
        }, ensure_ascii=False), mimetype='application/json'), 500


@app.route('/api/files/<file_uuid>', methods=['DELETE'])
def api_delete_file(file_uuid):
    """
    刪除檔案 API（同時刪除 Redis 記錄和實體檔案）

    Query Parameters:
        delete_physical_file (optional): 是否刪除實體檔案，默認為 true
    """
    try:
        # 獲取查詢參數
        delete_physical = request.args.get('delete_physical_file', 'true').lower() == 'true'

        # 獲取 Redis 服務
        redis_service = get_redis_service()

        # 檢查檔案是否存在
        file_data = redis_service.get_file_data(file_uuid)
        if not file_data:
            return Response(json.dumps({
                "success": False,
                "error": f"檔案 {file_uuid} 不存在"
            }, ensure_ascii=False), mimetype='application/json'), 404

        filename = file_data.get('filename', 'unknown')
        file_path = file_data.get('file_path', '')

        # 將相對路徑轉換為絕對路徑
        # DB 儲存格式: /uploads/hot_storage/uuid.jpg
        # 需要轉換為: PUBLIC_FOLDER + /uploads/hot_storage/uuid.jpg
        physical_file_path = ''
        if file_path:
            if file_path.startswith('/uploads'):
                physical_file_path = os.path.join(PUBLIC_FOLDER, file_path.lstrip('/'))
            else:
                # 相容舊資料（可能是絕對路徑）
                physical_file_path = file_path

        print(f"🗑️ 準備刪除檔案:")
        print(f"   UUID: {file_uuid}")
        print(f"   檔案名稱: {filename}")
        print(f"   DB 路徑: {file_path}")
        print(f"   實體路徑: {physical_file_path}")
        print(f"   刪除實體檔案: {delete_physical}")

        # 刪除實體檔案（如果存在且需要刪除）
        physical_file_deleted = False
        physical_file_error = None

        if delete_physical and physical_file_path and os.path.exists(physical_file_path):
            try:
                os.remove(physical_file_path)
                physical_file_deleted = True
                print(f"✅ 實體檔案已刪除: {physical_file_path}")
            except Exception as e:
                physical_file_error = str(e)
                print(f"⚠️ 刪除實體檔案失敗: {e}")

        # 刪除 Redis 記錄
        redis_success = redis_service.delete_file_data(file_uuid)

        if redis_success:
            response_data = {
                "success": True,
                "message": f"檔案 {filename} 刪除成功",
                "deleted_uuid": file_uuid,
                "deleted_filename": filename,
                "physical_file_deleted": physical_file_deleted
            }

            if physical_file_error:
                response_data["physical_file_error"] = physical_file_error
                response_data["warning"] = "Redis 記錄已刪除，但實體檔案刪除失敗"

            return Response(json.dumps(response_data, ensure_ascii=False), mimetype='application/json')
        else:
            return Response(json.dumps({
                "success": False,
                "error": f"檔案 {filename} Redis 記錄刪除失敗"
            }, ensure_ascii=False), mimetype='application/json'), 500

    except Exception as e:
        print(f"❌ 刪除檔案 API 錯誤: {e}")
        import traceback
        print(f"   詳細錯誤: {traceback.format_exc()}")
        return Response(json.dumps({
            "success": False,
            "error": f"API處理失敗: {str(e)}"
        }, ensure_ascii=False), mimetype='application/json'), 500


@app.route('/api/files/batch_delete', methods=['POST'])
def api_batch_delete_files():
    """
    批量刪除檔案 API

    Request Body:
    {
        "file_uuids": ["uuid1", "uuid2", ...],
        "delete_physical_file": true  // 可選，默認為 true
    }
    """
    try:
        # 檢查請求數據
        if not request.is_json:
            return Response(json.dumps({'error': '請提供JSON格式的數據'}, ensure_ascii=False), mimetype='application/json'), 400

        data = request.get_json()

        # 檢查必需參數
        if 'file_uuids' not in data:
            return Response(json.dumps({'error': '缺少必需參數: file_uuids'}, ensure_ascii=False), mimetype='application/json'), 400

        file_uuids = data.get('file_uuids', [])
        delete_physical = data.get('delete_physical_file', True)

        if not isinstance(file_uuids, list):
            return Response(json.dumps({'error': 'file_uuids 必須是陣列格式'}, ensure_ascii=False), mimetype='application/json'), 400

        if not file_uuids:
            return Response(json.dumps({'error': 'file_uuids 不能為空'}, ensure_ascii=False), mimetype='application/json'), 400

        print(f"🗑️ 批量刪除請求:")
        print(f"   檔案數量: {len(file_uuids)}")
        print(f"   刪除實體檔案: {delete_physical}")

        # 獲取 Redis 服務
        redis_service = get_redis_service()

        # 批量刪除結果
        results = {
            "total": len(file_uuids),
            "success_count": 0,
            "failed_count": 0,
            "success_items": [],
            "failed_items": []
        }

        # 逐一刪除每個檔案
        for file_uuid in file_uuids:
            try:
                # 檢查檔案是否存在
                file_data = redis_service.get_file_data(file_uuid)
                if not file_data:
                    results["failed_count"] += 1
                    results["failed_items"].append({
                        "uuid": file_uuid,
                        "error": "檔案不存在"
                    })
                    continue

                filename = file_data.get('filename', 'unknown')
                file_path = file_data.get('file_path', '')

                # 將相對路徑轉換為絕對路徑
                physical_file_path = ''
                if file_path:
                    if file_path.startswith('/uploads'):
                        physical_file_path = os.path.join(PUBLIC_FOLDER, file_path.lstrip('/'))
                    else:
                        physical_file_path = file_path

                # 刪除實體檔案（如果存在且需要刪除）
                physical_file_deleted = False
                physical_file_error = None

                if delete_physical and physical_file_path and os.path.exists(physical_file_path):
                    try:
                        os.remove(physical_file_path)
                        physical_file_deleted = True
                        print(f"✅ 實體檔案已刪除: {physical_file_path}")
                    except Exception as e:
                        physical_file_error = str(e)
                        print(f"⚠️ 刪除實體檔案失敗: {e}")

                # 刪除 Redis 記錄
                redis_success = redis_service.delete_file_data(file_uuid)

                if redis_success:
                    results["success_count"] += 1
                    item_result = {
                        "uuid": file_uuid,
                        "filename": filename,
                        "physical_file_deleted": physical_file_deleted
                    }
                    if physical_file_error:
                        item_result["physical_file_error"] = physical_file_error
                    results["success_items"].append(item_result)
                else:
                    results["failed_count"] += 1
                    results["failed_items"].append({
                        "uuid": file_uuid,
                        "filename": filename,
                        "error": "Redis 記錄刪除失敗"
                    })

            except Exception as e:
                results["failed_count"] += 1
                results["failed_items"].append({
                    "uuid": file_uuid,
                    "error": str(e)
                })
                print(f"❌ 刪除檔案 {file_uuid} 時出錯: {e}")

        # 返回批量刪除結果
        print(f"✅ 批量刪除完成: {results['success_count']}/{results['total']} 成功")

        return Response(json.dumps({
            "success": True,
            "message": f"批量刪除完成: {results['success_count']}/{results['total']} 成功",
            "results": results
        }, ensure_ascii=False), mimetype='application/json')

    except Exception as e:
        print(f"❌ 批量刪除 API 錯誤: {e}")
        import traceback
        print(f"   詳細錯誤: {traceback.format_exc()}")
        return Response(json.dumps({
            "success": False,
            "error": f"API處理失敗: {str(e)}"
        }, ensure_ascii=False), mimetype='application/json'), 500


@app.route('/api/files/stats', methods=['GET'])
def api_get_files_stats():
    """
    獲取檔案庫統計資訊 API
    """
    try:
        # 獲取 Redis 服務
        redis_service = get_redis_service()
        all_files = redis_service.list_all_files()

        if not all_files:
            return Response(json.dumps({
                "success": True,
                "stats": {
                    "total_files": 0,
                    "total_size_mb": 0.0,
                    "file_types": {},
                    "total_cost": 0.0,
                    "models_used": {},
                    "files_with_vectors": 0
                }
            }, ensure_ascii=False), mimetype='application/json')

        # 統計資訊
        total_files = len(all_files)
        total_size_mb = 0.0
        file_types = {}
        total_cost = 0.0
        models_used = {}
        files_with_vectors = 0

        for file_data in all_files:
            # 檔案類型統計
            filename = file_data.get('filename', 'unknown')
            file_extension = filename.split('.')[-1].lower() if '.' in filename else 'unknown'
            file_types[file_extension] = file_types.get(file_extension, 0) + 1

            # 大小統計 (模擬)
            if file_extension in ['jpg', 'jpeg', 'png', 'gif']:
                total_size_mb += 2.5
            elif file_extension in ['mp4', 'avi', 'mov']:
                total_size_mb += 15.0
            elif file_extension in ['mp3', 'wav']:
                total_size_mb += 5.0
            elif file_extension == 'pdf':
                total_size_mb += 1.2
            else:
                total_size_mb += 1.0

            # 成本統計
            cost = file_data.get('cost', 0.0)
            if isinstance(cost, (int, float)):
                total_cost += cost

            # 模型統計
            model = file_data.get('model_used', 'unknown')
            models_used[model] = models_used.get(model, 0) + 1

            # 向量統計
            if file_data.get('vector'):
                files_with_vectors += 1

        stats = {
            "total_files": total_files,
            "total_size_mb": round(total_size_mb, 2),
            "file_types": file_types,
            "total_cost": round(total_cost, 6),
            "models_used": models_used,
            "files_with_vectors": files_with_vectors,
            "vector_coverage": round((files_with_vectors / total_files) * 100, 1) if total_files > 0 else 0.0
        }

        return Response(json.dumps({
            "success": True,
            "stats": stats
        }, ensure_ascii=False), mimetype='application/json')

    except Exception as e:
        print(f"❌ 獲取檔案統計 API 錯誤: {e}")
        return Response(json.dumps({
            "success": False,
            "error": f"API處理失敗: {str(e)}"
        }, ensure_ascii=False), mimetype='application/json'), 500


# ==================== 排程端點 ====================#

# 全域排程器實例
_tier_scheduler = None

def get_tier_scheduler():
    """取得 TierScheduler 單例"""
    global _tier_scheduler

    if _tier_scheduler is None and StorageConfig.ENABLE_TIERING:
        try:
            from storage import TierScheduler, create_storage_manager
            import redis

            redis_client = redis.Redis(
                host=os.getenv('REDIS_HOST', 'localhost'),
                port=int(os.getenv('REDIS_PORT', 6379)),
                db=int(os.getenv('REDIS_DB', 0)),
                password=os.getenv('REDIS_PASSWORD', None)
            )
            redis_service = get_redis_service()
            storage_manager = create_storage_manager(redis_client)
            heat_calculator = HeatCalculator()

            _tier_scheduler = TierScheduler(
                heat_calculator=heat_calculator,
                storage_manager=storage_manager,
                redis_service=redis_service
            )
            print("✅ TierScheduler 初始化成功")
        except Exception as e:
            print(f"⚠️ TierScheduler 初始化失敗: {e}")
            _tier_scheduler = None

    return _tier_scheduler


@app.route('/api/tiering/run', methods=['POST'])
def api_run_tiering():
    """
    手動觸發分層任務（降級檢查）

    Response:
    {
        "success": true,
        "stats": { ... }
    }
    """
    try:
        scheduler = get_tier_scheduler()
        if scheduler is None:
            return Response(json.dumps({
                "success": False,
                "error": "TierScheduler 未啟用 (請設定 STORAGE_ENABLE_TIERING=true)"
            }, ensure_ascii=False), mimetype='application/json'), 400

        print(f"\n🔄 手動觸發分層任務")
        stats = scheduler.run_downgrade_job(force=True)

        return Response(json.dumps({
            "success": True,
            "stats": stats
        }, ensure_ascii=False), mimetype='application/json')

    except Exception as e:
        print(f"❌ 分層任務錯誤: {e}")
        import traceback
        print(traceback.format_exc())
        return Response(json.dumps({
            "success": False,
            "error": str(e)
        }, ensure_ascii=False), mimetype='application/json'), 500


@app.route('/api/tiering/check_capacity', methods=['POST'])
def api_check_capacity():
    """
    手動觸發 HOT 層容量檢查與即時降溫

    Response:
    {
        "success": true,
        "result": { "triggered": bool, "ratio_before": ..., "downgraded": ..., ... }
    }
    """
    try:
        scheduler = get_tier_scheduler()
        if scheduler is None:
            return Response(json.dumps({
                "success": False,
                "error": "TierScheduler 未啟用 (請設定 STORAGE_ENABLE_TIERING=true)"
            }, ensure_ascii=False), mimetype='application/json'), 400

        print(f"\n🔍 手動觸發 HOT 層容量檢查")
        result = scheduler.check_capacity_and_trigger_cooling()

        return Response(json.dumps({
            "success": True,
            "result": result
        }, ensure_ascii=False), mimetype='application/json')

    except Exception as e:
        print(f"❌ 容量檢查錯誤: {e}")
        import traceback
        print(traceback.format_exc())
        return Response(json.dumps({
            "success": False,
            "error": str(e)
        }, ensure_ascii=False), mimetype='application/json'), 500


# ==================== Prompt 管理端點 ====================

VALID_PROMPT_TYPES = ["image", "pdf", "ppt", "excel", "word", "rag"]

DEFAULT_PROMPTS = {
    "image": DEFAULT_IMAGE_PROMPT,
    "pdf": DEFAULT_PDF_PROMPT,
    "ppt": DEFAULT_PPT_PROMPT,
    "excel": DEFAULT_EXCEL_PROMPT,
    "word": DEFAULT_WORD_PROMPT,
    "rag": DEFAULT_RAG_PROMPT,
}

def init_default_prompts():
    """將各 service 的預設 prompt 寫入 Redis（只在 key 不存在時才寫）"""
    try:
        redis_svc = get_redis_service()
        model = "gpt-5-chat-latest"
        for file_type, prompt in DEFAULT_PROMPTS.items():
            existing = redis_svc.get_prompt(file_type)
            if not existing:
                redis_svc.set_prompt(file_type, model, prompt)
                print(f"✅ 已初始化 prompt:{file_type}")
            else:
                print(f"ℹ️  prompt:{file_type} 已存在，略過初始化")
    except Exception as e:
        print(f"⚠️  初始化預設 prompt 失敗: {e}")

@app.route('/api/prompts', methods=['GET'])
def get_prompts():
    """
    取得 prompt 設定

    Query:
        type (optional): image | pdf | ppt | excel | word

    Response:
        type 指定時 → { "type": "...", "model": "...", "prompt": "...", "updated_at": "..." }
        type 未指定  → { "prompts": [ {...}, ... ] }
    """
    try:
        redis_svc = get_redis_service()
        file_type = request.args.get('type')

        if file_type:
            if file_type not in VALID_PROMPT_TYPES:
                return Response(json.dumps({
                    'error': f'無效的 type，請使用: {", ".join(VALID_PROMPT_TYPES)}'
                }, ensure_ascii=False), mimetype='application/json'), 400

            data = redis_svc.get_prompt(file_type)
            if not data:
                return Response(json.dumps({
                    'error': f'找不到 type={file_type} 的 prompt 設定'
                }, ensure_ascii=False), mimetype='application/json'), 404

            return Response(json.dumps(data, ensure_ascii=False), mimetype='application/json')

        all_prompts = redis_svc.get_all_prompts()
        return Response(json.dumps({'prompts': all_prompts}, ensure_ascii=False), mimetype='application/json')

    except Exception as e:
        return Response(json.dumps({'error': str(e)}, ensure_ascii=False), mimetype='application/json'), 500


@app.route('/api/prompts', methods=['PUT'])
def update_prompt():
    """
    更新 prompt 設定

    Body:
        { "type": "image", "model": "gpt-5-chat-latest", "prompt": "..." }

    Response:
        { "success": true }
    """
    try:
        body = request.get_json()
        if not body:
            return Response(json.dumps({'error': '請提供 JSON body'}, ensure_ascii=False), mimetype='application/json'), 400

        file_type = body.get('type')
        prompt = body.get('prompt')
        model = body.get('model', 'gpt-5-chat-latest')

        if not file_type or file_type not in VALID_PROMPT_TYPES:
            return Response(json.dumps({
                'error': f'無效的 type，請使用: {", ".join(VALID_PROMPT_TYPES)}'
            }, ensure_ascii=False), mimetype='application/json'), 400

        if not prompt or not prompt.strip():
            return Response(json.dumps({'error': 'prompt 不得為空'}, ensure_ascii=False), mimetype='application/json'), 400

        redis_svc = get_redis_service()
        redis_svc.set_prompt(file_type, model, prompt.strip())

        print(f"✅ 已更新 prompt:{file_type} (model={model})")
        return Response(json.dumps({'success': True}, ensure_ascii=False), mimetype='application/json')

    except Exception as e:
        return Response(json.dumps({'error': str(e)}, ensure_ascii=False), mimetype='application/json'), 500


if __name__ == '__main__':
    init_default_prompts()
    app.run(port=5000)