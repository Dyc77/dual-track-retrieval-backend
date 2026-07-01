"""
OpenAI批次向量生成模組

安裝依賴套件：
pip install openai python-dotenv

環境設定：
1. 在專案根目錄建立 .env 檔案
2. 在 .env 檔案中加入您的 OpenAI API 金鑰：
   OPENAI_API_KEY=sk-your-actual-openai-api-key-here

使用方式：
python openai_embedding_processor.py

"""

import asyncio
import time
import json
import os
from typing import List, Dict, Optional, Tuple
from dataclasses import dataclass
from datetime import datetime
import openai
import logging
from dotenv import load_dotenv

# 配置日誌
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

@dataclass
class FileData:
    """檔案資料結構"""
    filename: str
    file_type: str
    content: str
    tags: List[str]
    description: str = ""  # 新增檔案描述欄位
    s3_path: Optional[str] = None
    user_id: Optional[str] = None
    file_size: Optional[int] = None

@dataclass
class EmbeddingResult:
    """向量生成結果"""
    filename: str
    file_type: str
    tags: List[str]
    embedding: List[float]
    embedding_text: str
    processing_time: float
    token_count: int
    success: bool
    error_message: Optional[str] = None

class OpenAIEmbeddingProcessor:
    """OpenAI批次向量生成處理器"""
    
    def __init__(self, 
                 model: str = "text-embedding-3-small",
                 batch_size: int = 100,
                 max_concurrent: int = 5,
                 max_retries: int = 3,
                 retry_delay: float = 1.0):
        """
        初始化向量生成處理器
        
        Args:
            model: 向量模型名稱
            batch_size: 每批次處理的文本數量（API限制最多100）
            max_concurrent: 最大並發請求數
            max_retries: 重試次數
            retry_delay: 重試延遲時間(秒)
        """
        # 載入環境變數
        load_dotenv()
        api_key = os.getenv("OPENAI_API_KEY")
        
        if not api_key:
            raise ValueError("OPENAI_API_KEY 環境變數未設定，請檢查 .env 檔案")
        
        # 設定OpenAI API金鑰
        openai.api_key = api_key
        self.client = openai.AsyncOpenAI(api_key=api_key)
        
        self.model = model
        self.batch_size = min(batch_size, 100)  # API限制最多100
        self.max_concurrent = max_concurrent
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        self.semaphore = asyncio.Semaphore(max_concurrent)
        
        # 統計資訊
        self.stats = {
            "total_requests": 0,
            "successful_requests": 0,
            "failed_requests": 0,
            "total_tokens": 0,
            "total_processing_time": 0
        }
        
        logger.info(f"OpenAI Embedding處理器初始化完成，使用模型: {model}")
    
    def prepare_embedding_text(self, content: str, tags: List[str],
                             description: str = "",
                             content_max_length: int = 800) -> str:
        """
        準備向量化文本 - 優先使用描述，其次標籤，最後內容

        Args:
            content: 檔案內容
            tags: 標籤列表
            description: 檔案描述（優先使用）
            content_max_length: 內容最大長度

        Returns:
            組合後的文本
        """
        # 處理描述（最優先）
        description_text = description.strip() if description else ""

        # 處理標籤 - 將所有標籤合併為一個字串
        if tags:
            # 將標籤列表合併為一個字串，用空格分隔
            tags_text = " ".join(tags)
        else:
            tags_text = ""

        # 處理內容
        if content:
            # 移除多餘空白和換行
            content = " ".join(content.split())
            content_preview = content[:content_max_length]
            if len(content) > content_max_length:
                content_preview += "..."
        else:
            content_preview = ""

        # 組合文本 - 優先順序：描述 > 標籤 > 內容
        # 重要：如果有描述，僅使用描述，不加入標籤
        if description_text:
            # 如果有描述，僅使用描述作為向量化文本
            combined_text = description_text
        elif tags_text:
            # 如果沒有描述但有標籤，使用標籤
            combined_text = tags_text
            if content_preview:
                # 如果有內容，可以選擇性地加入
                combined_text = f"{tags_text} {content_preview}"
        elif content_preview:
            # 如果沒有描述和標籤但有內容，使用內容
            combined_text = content_preview
        else:
            combined_text = "空檔案"

        return combined_text
    
    async def get_embeddings_with_retry(self, texts: List[str]) -> Tuple[List[List[float]], int]:
        """
        帶重試機制的向量生成
        
        Args:
            texts: 文本列表
        
        Returns:
            (向量列表, token數量)
        """
        async with self.semaphore:
            for attempt in range(self.max_retries + 1):
                try:
                    start_time = time.time()
                    
                    # 印出即將傳送給模型的內容
                    print(f"🚀 準備調用 OpenAI Embedding 模型: {self.model}")
                    print(f"📝 傳送內容數量: {len(texts)}")
                    for i, text in enumerate(texts):
                        print(f"   內容 {i+1}: '{text}'")
                    print(f"📊 內容總長度: {sum(len(text) for text in texts)} 字元")
                    print("-" * 60)
                    
                    response = await self.client.embeddings.create(
                        model=self.model,
                        input=texts,
                        encoding_format="float"
                    )
                    
                    processing_time = time.time() - start_time
                    embeddings = [data.embedding for data in response.data]
                    token_count = response.usage.total_tokens
                    
                    # 更新統計
                    self.stats["successful_requests"] += 1
                    self.stats["total_tokens"] += token_count
                    self.stats["total_processing_time"] += processing_time
                    
                    logger.info(f"成功生成 {len(embeddings)} 個向量，使用 {token_count} tokens，耗時 {processing_time:.2f}s")
                    return embeddings, token_count
                    
                except openai.RateLimitError as e:
                    logger.warning(f"API速率限制，等待重試... (嘗試 {attempt + 1}/{self.max_retries + 1})")
                    if attempt < self.max_retries:
                        await asyncio.sleep(self.retry_delay * (2 ** attempt))  # 指數退避
                    else:
                        raise e
                        
                except openai.APIError as e:
                    logger.error(f"OpenAI API錯誤: {str(e)}")
                    if attempt < self.max_retries:
                        await asyncio.sleep(self.retry_delay)
                    else:
                        raise e
                        
                except Exception as e:
                    logger.error(f"未預期錯誤: {str(e)}")
                    if attempt < self.max_retries:
                        await asyncio.sleep(self.retry_delay)
                    else:
                        raise e
                
                self.stats["failed_requests"] += 1
    
    async def process_single_file(self, file_data: FileData) -> EmbeddingResult:
        """
        處理單個檔案

        Args:
            file_data: 檔案資料

        Returns:
            向量生成結果
        """
        start_time = time.time()

        try:
            # 準備文本（優先使用 description）
            embedding_text = self.prepare_embedding_text(
                file_data.content,
                file_data.tags,
                file_data.description
            )

            # 生成向量
            embeddings, token_count = await self.get_embeddings_with_retry([embedding_text])
            
            processing_time = time.time() - start_time
            
            return EmbeddingResult(
                filename=file_data.filename,
                file_type=file_data.file_type,
                tags=file_data.tags,
                embedding=embeddings[0],
                embedding_text=embedding_text,
                processing_time=processing_time,
                token_count=token_count,
                success=True
            )
            
        except Exception as e:
            processing_time = time.time() - start_time
            logger.error(f"處理檔案 {file_data.filename} 失敗: {str(e)}")
            
            return EmbeddingResult(
                filename=file_data.filename,
                file_type=file_data.file_type,
                tags=file_data.tags,
                embedding=[],
                embedding_text="",
                processing_time=processing_time,
                token_count=0,
                success=False,
                error_message=str(e)
            )
    
    async def process_files_batch(self, files: List[FileData]) -> List[EmbeddingResult]:
        """
        批次處理檔案向量生成
        
        Args:
            files: 檔案列表
        
        Returns:
            向量生成結果列表
        """
        if not files:
            return []
        
        logger.info(f"開始批次處理 {len(files)} 個檔案")
        start_time = time.time()
        
        # 準備所有文本
        texts = []
        file_mapping = []

        for file_data in files:
            embedding_text = self.prepare_embedding_text(
                file_data.content,
                file_data.tags,
                file_data.description
            )
            texts.append(embedding_text)
            file_mapping.append({
                'file_data': file_data,
                'embedding_text': embedding_text
            })
        
        # 分批處理
        all_results = []
        
        for i in range(0, len(texts), self.batch_size):
            batch_texts = texts[i:i + self.batch_size]
            batch_files = file_mapping[i:i + self.batch_size]
            
            try:
                logger.info(f"處理批次 {i//self.batch_size + 1}/{(len(texts) + self.batch_size - 1)//self.batch_size}")
                
                # 生成向量
                batch_embeddings, total_tokens = await self.get_embeddings_with_retry(batch_texts)
                
                # 組合結果
                for j, (file_info, embedding) in enumerate(zip(batch_files, batch_embeddings)):
                    result = EmbeddingResult(
                        filename=file_info['file_data'].filename,
                        file_type=file_info['file_data'].file_type,
                        tags=file_info['file_data'].tags,
                        embedding=embedding,
                        embedding_text=file_info['embedding_text'],
                        processing_time=0,  # 批次處理時間會在最後統一計算
                        token_count=total_tokens // len(batch_texts),  # 平均分配token數
                        success=True
                    )
                    all_results.append(result)
                    
            except Exception as e:
                logger.error(f"批次處理失敗: {str(e)}")
                
                # 為失敗的檔案創建錯誤結果
                for file_info in batch_files:
                    error_result = EmbeddingResult(
                        filename=file_info['file_data'].filename,
                        file_type=file_info['file_data'].file_type,
                        tags=file_info['file_data'].tags,
                        embedding=[],
                        embedding_text=file_info['embedding_text'],
                        processing_time=0,
                        token_count=0,
                        success=False,
                        error_message=str(e)
                    )
                    all_results.append(error_result)
        
        total_processing_time = time.time() - start_time
        
        # 更新處理時間
        for result in all_results:
            result.processing_time = total_processing_time / len(all_results)
        
        # 統計結果
        successful_count = sum(1 for r in all_results if r.success)
        failed_count = len(all_results) - successful_count
        
        logger.info(f"批次處理完成: 成功 {successful_count}, 失敗 {failed_count}, 總耗時 {total_processing_time:.2f}s")
        
        return all_results
    
    def get_statistics(self) -> Dict:
        """獲取處理統計資訊"""
        self.stats["total_requests"] = self.stats["successful_requests"] + self.stats["failed_requests"]
        success_rate = (self.stats["successful_requests"] / self.stats["total_requests"] * 100) if self.stats["total_requests"] > 0 else 0
        avg_processing_time = (self.stats["total_processing_time"] / self.stats["successful_requests"]) if self.stats["successful_requests"] > 0 else 0
        
        return {
            **self.stats,
            "success_rate": round(success_rate, 2),
            "average_processing_time": round(avg_processing_time, 2),
            "total_cost_usd": round(self.stats["total_tokens"] * 0.00002, 4)  # text-embedding-3-small pricing
        }
    
    def reset_statistics(self):
        """重置統計資訊"""
        self.stats = {
            "total_requests": 0,
            "successful_requests": 0,
            "failed_requests": 0,
            "total_tokens": 0,
            "total_processing_time": 0
        }

# 輔助函數
def format_embedding_results(results: List[EmbeddingResult]) -> Dict:
    """格式化向量生成結果"""
    successful_results = [r for r in results if r.success]
    failed_results = [r for r in results if not r.success]
    
    total_tokens = sum(r.token_count for r in successful_results)
    total_time = sum(r.processing_time for r in results)
    
    return {
        "summary": {
            "total_files": len(results),
            "successful": len(successful_results),
            "failed": len(failed_results),
            "success_rate": round(len(successful_results) / len(results) * 100, 2) if results else 0,
            "total_tokens": total_tokens,
            "total_processing_time": round(total_time, 2),
            "estimated_cost_usd": round(total_tokens * 0.00002, 4)
        },
        "successful_files": [
            {
                "filename": r.filename,
                "file_type": r.file_type,
                "tags": r.tags,
                "embedding_dimension": len(r.embedding),
                "token_count": r.token_count,
                "processing_time": round(r.processing_time, 2)
            } for r in successful_results
        ],
        "failed_files": [
            {
                "filename": r.filename,
                "error": r.error_message
            } for r in failed_results
        ] if failed_results else []
    }

# 主要API函數
def generate_embedding(tags_list: list, content: str = "", description: str = "", filename: str = "unknown", file_type: str = "unknown") -> dict:
    """
    從標籤列表和描述生成向量嵌入

    Args:
        tags_list: 標籤列表
        content: 檔案內容（可選）
        description: 檔案描述（優先使用，可選）
        filename: 檔案名稱
        file_type: 檔案類型

    Returns:
        包含向量嵌入結果的字典
    """
    # 印出傳入的參數
    print(f"📋 處理檔案: {filename} ({file_type})")
    print(f"📝 檔案描述: {description if description else '無描述'}")
    print(f"🏷️  傳入標籤: {tags_list}")
    print(f"🔗 合併標籤字串: {' '.join(tags_list) if tags_list else '無標籤'}")
    if content:
        content_preview = content[:100] + "..." if len(content) > 100 else content
        print(f"📄 檔案內容預覽: {content_preview}")
    print("-" * 50)

    try:
        # 創建檔案資料
        file_data = FileData(
            filename=filename,
            file_type=file_type,
            content=content,
            tags=tags_list,
            description=description
        )
        
        # 初始化處理器
        print("🔧 初始化 OpenAI Embedding 處理器...")
        try:
            processor = OpenAIEmbeddingProcessor()
            print("✅ 處理器初始化成功")
        except Exception as init_error:
            print(f"❌ 處理器初始化失敗: {init_error}")
            return {
                "success": False,
                "error": f"處理器初始化失敗: {str(init_error)}",
                "filename": filename
            }
        
        # 使用 asyncio 運行異步處理
        import asyncio
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        
        try:
            # 處理單個檔案
            print("🔄 開始生成向量嵌入...")
            result = loop.run_until_complete(processor.process_single_file(file_data))
            
            if result.success:
                print(f"✅ 向量生成成功！維度: {len(result.embedding)}, Token: {result.token_count}")
                
                print(f"\n📊 向量統計:")
                print(f"   維度: {len(result.embedding)}")
                print(f"   最小值: {min(result.embedding):.6f}")
                print(f"   最大值: {max(result.embedding):.6f}")
                print(f"   平均值: {sum(result.embedding)/len(result.embedding):.6f}")
                
                return {
                    "success": True,
                    "filename": result.filename,
                    "file_type": result.file_type,
                    "tags": result.tags,
                    "embedding": result.embedding,
                    "embedding_text": result.embedding_text,
                    "processing_time": result.processing_time,
                    "token_count": result.token_count,
                    "embedding_dimension": len(result.embedding)
                }
            else:
                print(f"❌ 向量生成失敗: {result.error_message}")
                return {
                    "success": False,
                    "error": result.error_message,
                    "filename": result.filename
                }
        finally:
            loop.close()
            
    except Exception as e:
        return {
            "success": False,
            "error": str(e),
            "filename": filename
        }

# 除錯工具
def debug_environment():
    """除錯環境設定"""
    print("=== 環境除錯工具 ===")
    
    # 檢查當前工作目錄
    current_dir = os.getcwd()
    print(f"當前工作目錄: {current_dir}")
    
    # 檢查 .env 檔案是否存在
    env_file_path = os.path.join(current_dir, ".env")
    if os.path.exists(env_file_path):
        print(f"✅ .env 檔案存在: {env_file_path}")
        
        # 讀取 .env 檔案內容
        try:
            with open(env_file_path, 'r', encoding='utf-8') as f:
                content = f.read()
                if "OPENAI_API_KEY" in content:
                    print("✅ .env 檔案包含 OPENAI_API_KEY")
                else:
                    print("❌ .env 檔案不包含 OPENAI_API_KEY")
                    print("請在 .env 檔案中加入：OPENAI_API_KEY=your-api-key")
        except Exception as e:
            print(f"❌ 讀取 .env 檔案失敗: {e}")
    else:
        print(f"❌ .env 檔案不存在: {env_file_path}")
        print("請在專案根目錄建立 .env 檔案")
    
    # 載入環境變數並檢查
    load_dotenv()
    api_key = os.getenv("OPENAI_API_KEY")
    
    if api_key:
        if api_key.startswith("sk-"):
            print(f"✅ OPENAI_API_KEY 格式正確 (前10字元: {api_key[:10]}...)")
        else:
            print(f"⚠️ OPENAI_API_KEY 格式可能不正確 (應以 sk- 開頭)")
    else:
        print("❌ 無法載入 OPENAI_API_KEY")
        
        # 檢查系統環境變數
        system_api_key = os.environ.get("OPENAI_API_KEY")
        if system_api_key:
            print("ℹ️ 系統環境變數中有 OPENAI_API_KEY")
        else:
            print("ℹ️ 系統環境變數中也沒有 OPENAI_API_KEY")
    
    print("=" * 50)

# 測試函數（僅用於除錯）
def test_embedding():
    """測試向量生成功能"""
    try:
        # 測試標籤
        test_tags = ["AI", "機器學習", "深度學習"]
        
        print("=== 測試向量生成 ===")
        result = generate_embedding(
            tags_list=test_tags,
            content="測試內容",
            filename="test.txt",
            file_type="text"
        )
        
        if result.get('success'):
            print(f"✅ 向量生成成功")
            print(f"向量維度: {result.get('embedding_dimension')}")
            print(f"Token數量: {result.get('token_count')}")
            print(f"處理時間: {result.get('processing_time')}秒")
        else:
            print(f"❌ 向量生成失敗: {result.get('error')}")
            
    except Exception as e:
        print(f"❌ 測試失敗: {str(e)}")

if __name__ == "__main__":
    import sys
    
    # 如果有命令列參數 --debug，只執行環境檢查
    if len(sys.argv) > 1 and sys.argv[1] == "--debug":
        debug_environment()
    elif len(sys.argv) > 1 and sys.argv[1] == "--test":
        test_embedding()
    else:
        print("OpenAI 向量嵌入模組")
        print("使用方式:")
        print("  python text_embedding.py --debug  # 檢查環境設定")
        print("  python text_embedding.py --test   # 測試向量生成")
        print("  from text_embedding import generate_embedding  # 導入使用")