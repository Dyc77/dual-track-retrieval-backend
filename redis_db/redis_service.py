"""
Redis 服務模組
提供 Redis 資料庫的讀寫操作功能
"""

import redis
import json
import base64
import uuid
import struct
import numpy as np
from datetime import datetime
from typing import Dict, List, Optional, Any
import os
from dotenv import load_dotenv
from redis.commands.search.field import VectorField, TextField, TagField
from redis.commands.search.indexDefinition import IndexDefinition, IndexType
from redis.commands.search.query import Query

# 載入環境變數
load_dotenv()

class RedisService:
    """Redis 服務類別"""

    # 向量索引配置
    VECTOR_INDEX_NAME = "file_vector_idx"
    VECTOR_DIM = 1536  # OpenAI text-embedding-3-small 維度
    HASH_PREFIX = "file:"
    
    def __init__(self, host: str = 'localhost', port: int = 6379, db: int = 0, password: Optional[str] = None):
        """
        初始化 Redis 服務
        
        Args:
            host: Redis 主機地址
            port: Redis 端口
            db: Redis 資料庫編號
            password: Redis 密碼
        """
        try:
            # 從環境變數獲取 Redis 配置
            self.host = os.getenv('REDIS_HOST', host)
            self.port = int(os.getenv('REDIS_PORT', port))
            self.db = int(os.getenv('REDIS_DB', db))
            self.password = os.getenv('REDIS_PASSWORD', password)
            
            # 創建 Redis 連接（不使用 decode_responses，因為我們需要處理二進制向量資料）
            self.redis_client = redis.Redis(
                host=self.host,
                port=self.port,
                db=self.db,
                password=self.password,
                decode_responses=False,  # 改為 False 以處理二進制資料
                socket_connect_timeout=5,
                socket_timeout=5
            )
            
            # 測試連接
            self.redis_client.ping()
            print(f"✅ Redis 連接成功: {self.host}:{self.port}/{self.db}")

            # 初始化向量索引
            self._ensure_vector_index()

        except redis.ConnectionError as e:
            print(f"❌ Redis 連接失敗: {e}")
            raise e
        except Exception as e:
            print(f"❌ Redis 初始化錯誤: {e}")
            raise e
    
    def generate_file_key(self, file_uuid: Optional[str] = None) -> str:
        """
        生成檔案鍵值
        
        Args:
            file_uuid: 檔案 UUID，如果為 None 則自動生成
        
        Returns:
            格式化的檔案鍵值
        """
        if file_uuid is None:
            file_uuid = str(uuid.uuid4())
        
        return f"file:{file_uuid}"
    
    def encode_vector(self, vector: List[float]) -> bytes:
        """
        將向量編碼為 float32 二進制位元組資料
        
        Args:
            vector: 向量列表
        
        Returns:
            float32 二進制位元組資料
        """
        try:
            # 將向量轉換為 float32 二進制格式
            # 使用 struct.pack 將每個 float 轉換為 4 位元組的 float32
            vector_bytes = struct.pack(f'{len(vector)}f', *vector)
            return vector_bytes
        except Exception as e:
            print(f"❌ 向量編碼失敗: {e}")
            raise e
    
    def decode_vector(self, vector_bytes: bytes) -> List[float]:
        """
        將 float32 二進制位元組資料解碼為向量
        
        Args:
            vector_bytes: float32 二進制位元組資料
        
        Returns:
            向量列表
        """
        try:
            # 計算向量長度（每個 float32 佔 4 位元組）
            vector_length = len(vector_bytes) // 4
            # 使用 struct.unpack 將二進制資料轉換為 float 列表
            vector = list(struct.unpack(f'{vector_length}f', vector_bytes))
            return vector
        except Exception as e:
            print(f"❌ 向量解碼失敗: {e}")
            raise e
    
    def store_file_data(self,
                       filename: str,
                       llm_tags: List[str],
                       user_tags: List[str],
                       vector: List[float],
                       model_used: str,
                       cost: float,
                       description: str = "",
                       file_uuid: Optional[str] = None,
                       file_path: Optional[str] = None,
                       # 新增分層相關參數
                       storage_tier: str = "HOT",
                       heat_score: float = 50.0,  # 初始熱度改為 50
                       last_access_time: Optional[str] = None,
                       access_count_7d: int = 1,
                       access_count_30d: int = 1,
                       related_access_count: int = 0,
                       s3_key: str = "") -> str:
        """
        儲存檔案資料到 Redis（使用 HASH 格式）

        Args:
            filename: 檔案名稱
            llm_tags: LLM 生成的標籤
            user_tags: 使用者標籤
            vector: 向量嵌入
            model_used: 使用的模型
            cost: 成本
            description: 檔案描述
            file_uuid: 檔案 UUID，如果為 None 則自動生成
            file_path: 實體檔案路徑（可選）

        Returns:
            檔案 UUID
        """
        try:
            # 生成檔案鍵值
            if file_uuid is None:
                file_uuid = str(uuid.uuid4())

            file_key = self.generate_file_key(file_uuid)

            # 編碼向量為二進制格式
            vector_bytes = self.encode_vector(vector)

            # 準備 HASH 資料（所有字串都需要編碼為 bytes）
            hash_data = {
                "filename": filename.encode('utf-8'),
                "llm_tags": json.dumps(llm_tags, ensure_ascii=False).encode('utf-8'),
                "user_tags": json.dumps(user_tags, ensure_ascii=False).encode('utf-8'),
                "description": description.encode('utf-8'),  # 新增描述欄位
                "vector": vector_bytes,  # 直接儲存二進制資料
                "model_used": model_used.encode('utf-8'),
                "analysis_time": datetime.now().isoformat().encode('utf-8'),
                "cost": str(cost).encode('utf-8')
            }

            # 如果有提供檔案路徑，也儲存它
            if file_path:
                hash_data["file_path"] = file_path.encode('utf-8')

            # 新增分層相關欄位
            hash_data.update({
                b"storage_tier": storage_tier.encode('utf-8'),
                b"heat_score": str(heat_score).encode('utf-8'),
                b"last_access_time": (last_access_time or datetime.now().isoformat()).encode('utf-8'),
                b"access_count_7d": str(access_count_7d).encode('utf-8'),
                b"access_count_30d": str(access_count_30d).encode('utf-8'),
                b"related_access_count": str(related_access_count).encode('utf-8'),
                b"s3_key": s3_key.encode('utf-8'),
                b"tier_transition_history": "[]".encode('utf-8')
            })
            
            # 使用 HASH 格式儲存到 Redis
            print(f"🔄 準備將文檔加入 Redis Search HNSW 索引...")
            print(f"   - 文檔鍵值: {file_key}")
            print(f"   - 向量編碼長度: {len(vector_bytes)} bytes")

            self.redis_client.hset(file_key, mapping=hash_data)

            print(f"✅ 檔案資料儲存成功並自動加入 HNSW 索引!")
            print(f"📄 文檔詳細資訊:")
            print(f"   - 檔案名稱: {filename}")
            print(f"   - LLM 標籤: {llm_tags}")
            print(f"   - 使用者標籤: {user_tags}")
            print(f"   - 向量維度: {len(vector)}")
            print(f"   - 模型: {model_used}")
            print(f"   - 成本: ${cost}")

            print(f"🏗️ HNSW 索引處理:")
            print(f"   - 索引名稱: {self.VECTOR_INDEX_NAME}")
            print(f"   - 向量類型: FLOAT32")
            print(f"   - 距離計算: COSINE")
            print(f"   - 文檔已可用於相似度搜尋")

            return file_uuid
            
        except Exception as e:
            print(f"❌ 儲存檔案資料失敗: {e}")
            raise e
    
    def get_file_data(self, file_uuid: str) -> Optional[Dict[str, Any]]:
        """
        從 Redis 獲取檔案資料（從 HASH 格式讀取）
        
        Args:
            file_uuid: 檔案 UUID
        
        Returns:
            檔案資料字典，如果不存在則返回 None
        """
        try:
            file_key = self.generate_file_key(file_uuid)
            
            # 從 Redis HASH 獲取所有資料
            hash_data = self.redis_client.hgetall(file_key)
            
            if not hash_data:
                print(f"⚠️ 檔案資料不存在: {file_key}")
                return None
            
            # 處理 HASH 資料（所有值都是 bytes 格式）
            file_data = {}
            for key, value in hash_data.items():
                # 將 key 解碼為字串
                key_str = key.decode('utf-8') if isinstance(key, bytes) else key
                
                if key_str == 'llm_tags' or key_str == 'user_tags':
                    # 解析 JSON 格式的標籤
                    value_str = value.decode('utf-8') if isinstance(value, bytes) else value
                    file_data[key_str] = json.loads(value_str)
                elif key_str == 'vector':
                    # 解碼二進制向量（value 已經是 bytes）
                    file_data[key_str] = self.decode_vector(value)
                elif key_str == 'cost':
                    # 轉換成本為浮點數
                    value_str = value.decode('utf-8') if isinstance(value, bytes) else value
                    file_data[key_str] = float(value_str)
                else:
                    # 其他欄位解碼為字串
                    value_str = value.decode('utf-8') if isinstance(value, bytes) else value
                    file_data[key_str] = value_str
            
            print(f"✅ 檔案資料獲取成功 (HASH): {file_key}")
            return file_data
            
        except Exception as e:
            print(f"❌ 獲取檔案資料失敗: {e}")
            raise e
    
    def update_file_tags(self, file_uuid: str, user_tags: List[str]) -> bool:
        """
        更新檔案的使用者標籤（使用 HASH 格式）
        
        Args:
            file_uuid: 檔案 UUID
            user_tags: 新的使用者標籤
        
        Returns:
            更新是否成功
        """
        try:
            file_key = self.generate_file_key(file_uuid)
            
            # 檢查 HASH 是否存在
            if not self.redis_client.exists(file_key):
                print(f"⚠️ 檔案資料不存在: {file_key}")
                return False
            
            # 更新 HASH 中的使用者標籤
            self.redis_client.hset(file_key, "user_tags", json.dumps(user_tags, ensure_ascii=False).encode('utf-8'))
            self.redis_client.hset(file_key, "updated_time", datetime.now().isoformat().encode('utf-8'))
            
            print(f"✅ 檔案標籤更新成功 (HASH): {file_key}")
            print(f"   新的使用者標籤: {user_tags}")
            
            return True
            
        except Exception as e:
            print(f"❌ 更新檔案標籤失敗: {e}")
            return False

    # ==================== 分層儲存相關方法 ====================

    def update_storage_tier(self,
                           file_uuid: str,
                           new_tier: str,
                           s3_key: str = "",
                           local_path: str = "") -> bool:
        """
        更新儲存層級及相關欄位

        Args:
            file_uuid: 檔案 UUID
            new_tier: 新的儲存層級 ("HOT" 或 "COLD")
            s3_key: S3 物件鍵值（COLD 時使用）
            local_path: 本地檔案路徑（HOT 時使用）

        Returns:
            更新是否成功
        """
        try:
            file_key = self.generate_file_key(file_uuid)

            # 檢查檔案是否存在
            if not self.redis_client.exists(file_key):
                print(f"❌ 檔案不存在: {file_uuid}")
                return False

            # 獲取當前層級
            current_tier_bytes = self.redis_client.hget(file_key, "storage_tier")
            current_tier = current_tier_bytes.decode('utf-8') if current_tier_bytes else "HOT"

            # 記錄轉移歷史
            transition = {
                "from": current_tier,
                "to": new_tier,
                "timestamp": datetime.now().isoformat()
            }

            # 更新 Redis
            self.redis_client.hset(file_key, "storage_tier", new_tier.encode('utf-8'))
            self.redis_client.hset(file_key, "s3_key", s3_key.encode('utf-8'))

            if local_path:
                self.redis_client.hset(file_key, "file_path", local_path.encode('utf-8'))

            # 更新轉移歷史
            history_bytes = self.redis_client.hget(file_key, "tier_transition_history")
            history = json.loads(history_bytes.decode('utf-8') if history_bytes else "[]")
            history.append(transition)
            self.redis_client.hset(file_key, "tier_transition_history", json.dumps(history).encode('utf-8'))

            print(f"✅ 更新儲存層級成功: {file_uuid} ({current_tier} -> {new_tier})")
            return True

        except Exception as e:
            print(f"❌ 更新儲存層級失敗: {e}")
            return False

    def update_heat_score(self,
                         file_uuid: str,
                         heat_score: float,
                         access_count_7d: int,
                         access_count_30d: int,
                         related_access_count: int) -> bool:
        """
        更新熱度分數及存取計數

        Args:
            file_uuid: 檔案 UUID
            heat_score: 新的熱度分數
            access_count_7d: 7天內存取次數
            access_count_30d: 30天內存取次數
            related_access_count: 相關檔案存取次數

        Returns:
            更新是否成功
        """
        try:
            print(f"\n{'#'*60}")
            print(f"📊 [RedisService.update_heat_score] 開始更新熱度分數")
            print(f"{'#'*60}")
            print(f"   - file_uuid: {file_uuid}")
            print(f"   - heat_score: {heat_score}")
            print(f"   - access_count_7d: {access_count_7d}")
            print(f"   - access_count_30d: {access_count_30d}")
            print(f"   - related_access_count: {related_access_count}")

            file_key = self.generate_file_key(file_uuid)
            print(f"   - file_key: {file_key}")

            # 檢查檔案是否存在
            if not self.redis_client.exists(file_key):
                print(f"❌ 檔案不存在: {file_uuid}")
                return False

            print(f"   ✅ 檔案存在，開始更新...")

            # 更新所有欄位
            new_access_time = datetime.now().isoformat()

            self.redis_client.hset(file_key, "heat_score", str(heat_score).encode('utf-8'))
            print(f"   ✅ 已更新 heat_score: {heat_score}")

            self.redis_client.hset(file_key, "access_count_7d", str(access_count_7d).encode('utf-8'))
            print(f"   ✅ 已更新 access_count_7d: {access_count_7d}")

            self.redis_client.hset(file_key, "access_count_30d", str(access_count_30d).encode('utf-8'))
            print(f"   ✅ 已更新 access_count_30d: {access_count_30d}")

            self.redis_client.hset(file_key, "related_access_count", str(related_access_count).encode('utf-8'))
            print(f"   ✅ 已更新 related_access_count: {related_access_count}")

            self.redis_client.hset(file_key, "last_access_time", new_access_time.encode('utf-8'))
            print(f"   ✅ 已更新 last_access_time: {new_access_time}")

            print(f"\n✅ [RedisService.update_heat_score] 更新完成!")
            print(f"{'#'*60}\n")
            return True

        except Exception as e:
            print(f"❌ 更新熱度分數失敗: {e}")
            import traceback
            print(f"   詳細錯誤: {traceback.format_exc()}")
            return False

    def get_files_by_tier(self, tier: str) -> List[Dict[str, Any]]:
        """
        取得特定層級的所有檔案

        Args:
            tier: 儲存層級 ("HOT" 或 "COLD")

        Returns:
            檔案資料列表
        """
        try:
            all_files = self.list_all_files()
            return [f for f in all_files if f.get('storage_tier') == tier]

        except Exception as e:
            print(f"❌ 取得檔案列表失敗: {e}")
            return []

    def delete_file_data(self, file_uuid: str) -> bool:
        """
        刪除檔案資料（HASH 格式）
        
        Args:
            file_uuid: 檔案 UUID
        
        Returns:
            刪除是否成功
        """
        try:
            file_key = self.generate_file_key(file_uuid)
            
            # 刪除 HASH 資料
            result = self.redis_client.delete(file_key)
            
            if result > 0:
                print(f"✅ 檔案資料刪除成功 (HASH): {file_key}")
                return True
            else:
                print(f"⚠️ 檔案資料不存在: {file_key}")
                return False
                
        except Exception as e:
            print(f"❌ 刪除檔案資料失敗: {e}")
            return False
    
    def list_all_files(self) -> List[Dict[str, Any]]:
        """
        列出所有檔案資料（從 HASH 格式讀取）
        
        Returns:
            檔案資料列表
        """
        try:
            # 獲取所有檔案鍵值
            file_keys = self.redis_client.keys("file:*")
            
            files_data = []
            for key in file_keys:
                try:
                    # 先將 key 解碼為字串
                    key_str = key.decode('utf-8') if isinstance(key, bytes) else key
                    
                    # 從 key 中提取 UUID（格式是 "file:uuid"）
                    uuid = key_str.replace("file:", "") if key_str.startswith("file:") else key_str

                    # 從 HASH 獲取檔案資料
                    hash_data = self.redis_client.hgetall(key)
                    if hash_data:
                        file_data = {}
                        file_data = {'uuid': uuid}  # 初始化並加入 UUID 屬性
                        # 加入這行除錯
                        print(f"🔍 Debug: 設定 UUID = {uuid} 給檔案 {hash_data.get(b'filename', b'unknown').decode('utf-8')}")

                        for field, value in hash_data.items():
                            # 將 field 解碼為字串
                            field_str = field.decode('utf-8') if isinstance(field, bytes) else field
                            
                            if field_str == 'llm_tags' or field_str == 'user_tags':
                                # 解析 JSON 格式的標籤
                                value_str = value.decode('utf-8') if isinstance(value, bytes) else value
                                file_data[field_str] = json.loads(value_str)
                            elif field_str == 'vector':
                                # 解碼二進制向量（value 已經是 bytes）
                                file_data[field_str] = self.decode_vector(value)
                            elif field_str == 'cost':
                                # 轉換成本為浮點數
                                value_str = value.decode('utf-8') if isinstance(value, bytes) else value
                                file_data[field_str] = float(value_str)
                            else:
                                # 其他欄位解碼為字串
                                value_str = value.decode('utf-8') if isinstance(value, bytes) else value
                                file_data[field_str] = value_str
                        files_data.append(file_data)
                except Exception as e:
                    print(f"⚠️ 處理檔案資料失敗 {key}: {e}")
                    continue
            
            print(f"✅ 獲取檔案列表成功 (HASH)，共 {len(files_data)} 個檔案")
            return files_data
            
        except Exception as e:
            print(f"❌ 獲取檔案列表失敗: {e}")
            return []
    
    def search_files_by_tags(self, tags: List[str], search_type: str = "all_tags") -> List[Dict[str, Any]]:
        """
        根據標籤搜尋檔案（合併 LLM 和 User 標籤）

        Args:
            tags: 搜尋標籤列表
            search_type: 搜尋類型 ("all_tags" 合併搜尋, "llm_tags" 只搜 LLM 標籤, "user_tags" 只搜用戶標籤)

        Returns:
            符合條件的檔案資料列表
        """
        try:
            print(f"🔍 開始標籤搜尋...")
            print(f"   - 搜尋標籤: {tags}")
            print(f"   - 搜尋模式: {search_type}")

            all_files = self.list_all_files()
            matching_files = []

            for file_data in all_files:
                matched = False

                if search_type == "all_tags":
                    # 合併 LLM 和 User 標籤搜尋
                    llm_tags = file_data.get('llm_tags', [])
                    user_tags = file_data.get('user_tags', [])
                    all_file_tags = llm_tags + user_tags  # 合併所有標籤

                    print(f"📄 檔案: {file_data.get('filename', 'unknown')}")
                    print(f"   - LLM標籤: {llm_tags}")
                    print(f"   - User標籤: {user_tags}")
                    print(f"   - 合併標籤: {all_file_tags}")

                    # 檢查是否有任何標籤匹配
                    matched = any(tag in all_file_tags for tag in tags)

                elif search_type in ["llm_tags", "user_tags"]:
                    # 單一類型標籤搜尋（保留原功能）
                    if search_type in file_data:
                        file_tags = file_data[search_type]
                        matched = any(tag in file_tags for tag in tags)

                        print(f"📄 檔案: {file_data.get('filename', 'unknown')}")
                        print(f"   - {search_type}: {file_tags}")

                if matched:
                    print(f"   ✅ 匹配成功!")
                    matching_files.append(file_data)
                else:
                    print(f"   ❌ 無匹配標籤")

            print(f"\n✅ 標籤搜尋完成，找到 {len(matching_files)} 個匹配檔案")
            print(f"📊 搜尋統計:")
            print(f"   - 總文檔數: {len(all_files)}")
            print(f"   - 匹配文檔數: {len(matching_files)}")
            print(f"   - 匹配率: {len(matching_files)/len(all_files)*100:.1f}%" if all_files else "   - 匹配率: 0%")

            return matching_files

        except Exception as e:
            print(f"❌ 標籤搜尋失敗: {e}")
            return []

    def search_files_by_combined_tags(self, tags: List[str]) -> List[Dict[str, Any]]:
        """
        便利函數：使用合併標籤搜尋檔案（LLM + User 標籤）

        Args:
            tags: 搜尋標籤列表

        Returns:
            符合條件的檔案資料列表
        """
        return self.search_files_by_tags(tags, search_type="all_tags")

    def get_redis_info(self) -> Dict[str, Any]:
        """
        獲取 Redis 資訊
        
        Returns:
            Redis 資訊字典
        """
        try:
            info = self.redis_client.info()
            return {
                "redis_version": info.get("redis_version"),
                "connected_clients": info.get("connected_clients"),
                "used_memory": info.get("used_memory_human"),
                "total_commands_processed": info.get("total_commands_processed"),
                "keyspace": info.get("keyspace", {}),
                "uptime_in_seconds": info.get("uptime_in_seconds")
            }
        except Exception as e:
            print(f"❌ 獲取 Redis 資訊失敗: {e}")
            return {}

    # ========== 向量索引管理方法 ==========

    def _ensure_vector_index(self):
        """確保向量索引存在，如果不存在則創建"""
        try:
            if not self.index_exists(self.VECTOR_INDEX_NAME):
                print(f"🔧 創建向量索引: {self.VECTOR_INDEX_NAME}")
                self.create_vector_index()
            else:
                print(f"✅ 向量索引已存在: {self.VECTOR_INDEX_NAME}")
        except Exception as e:
            print(f"⚠️ 向量索引檢查失敗: {e}")

    def index_exists(self, index_name: str) -> bool:
        """
        檢查索引是否存在

        Args:
            index_name: 索引名稱

        Returns:
            索引是否存在
        """
        try:
            self.redis_client.ft(index_name).info()
            return True
        except:
            return False

    def create_vector_index(self) -> bool:
        """
        創建向量搜尋索引（使用 HNSW 算法）

        Returns:
            是否創建成功
        """
        try:
            print(f"🚀 開始創建 Redis Search HNSW 向量索引...")
            print(f"   - 索引名稱: {self.VECTOR_INDEX_NAME}")
            print(f"   - 數據前綴: {self.HASH_PREFIX}")

            # 定義索引 schema
            print(f"📋 定義索引 Schema:")
            print(f"   - TextField: filename")
            print(f"   - TagField: llm_tags, user_tags")
            print(f"   - TextField: model_used")
            print(f"   - VectorField: vector (HNSW)")

            # HNSW 參數詳細說明
            hnsw_params = {
                "TYPE": "FLOAT32",
                "DIM": self.VECTOR_DIM,
                "DISTANCE_METRIC": "COSINE",
                "M": 16,  # 連接數量
                "EF_CONSTRUCTION": 200,  # 構建時的搜尋深度
                "EF_RUNTIME": 10  # 運行時的搜尋深度
            }

            print(f"🔧 HNSW 算法參數配置:")
            for key, value in hnsw_params.items():
                print(f"   - {key}: {value}")

            schema = (
                TextField("filename"),
                TagField("llm_tags"),
                TagField("user_tags"),
                TextField("model_used"),
                VectorField("vector", "HNSW", hnsw_params)
            )

            # 定義索引配置
            definition = IndexDefinition(
                prefix=[self.HASH_PREFIX],
                index_type=IndexType.HASH
            )
            print(f"📝 索引定義類型: HASH")

            # 創建索引
            print(f"⚡ 執行索引創建命令...")
            self.redis_client.ft(self.VECTOR_INDEX_NAME).create_index(
                fields=schema,
                definition=definition
            )

            print(f"✅ Redis Search HNSW 向量索引創建成功!")
            print(f"📊 索引詳細資訊:")
            print(f"   - 索引名稱: {self.VECTOR_INDEX_NAME}")
            print(f"   - 向量維度: {self.VECTOR_DIM}")
            print(f"   - 距離計算: COSINE")
            print(f"   - 算法類型: HNSW (Hierarchical Navigable Small World)")
            print(f"   - 時間複雜度: O(log n) 搜尋")
            print(f"   - 空間效率: 高密度圖結構")
            print(f"   - 適用場景: 高維向量相似度搜尋")
            return True

        except Exception as e:
            print(f"❌ 向量索引創建失敗: {e}")
            return False

    def delete_vector_index(self) -> bool:
        """
        刪除向量索引

        Returns:
            是否刪除成功
        """
        try:
            self.redis_client.ft(self.VECTOR_INDEX_NAME).dropindex()
            print(f"✅ 向量索引刪除成功: {self.VECTOR_INDEX_NAME}")
            return True
        except Exception as e:
            print(f"❌ 向量索引刪除失敗: {e}")
            return False

    def vector_similarity_search(self, query_vector: List[float],
                                top_k: int = 5,
                                similarity_threshold: float = 0.7) -> List[Dict[str, Any]]:
        """
        使用 Redis Search 進行向量相似度搜尋

        Args:
            query_vector: 查詢向量
            top_k: 返回最相似的檔案數量
            similarity_threshold: 相似度閾值

        Returns:
            相似檔案列表
        """
        try:
            if not self.index_exists(self.VECTOR_INDEX_NAME):
                print(f"❌ 向量索引不存在: {self.VECTOR_INDEX_NAME}")
                return []

            # 將查詢向量轉換為 float32 bytes
            query_vector_np = np.array(query_vector, dtype=np.float32)
            query_vector_bytes = query_vector_np.tobytes()

            # 構建 KNN 查詢
            query_str = f"*=>[KNN {top_k} @vector $query_vector AS vector_score]"

            query = Query(query_str)\
                   .return_field("filename")\
                   .return_field("llm_tags")\
                   .return_field("user_tags")\
                   .return_field("model_used")\
                   .return_field("cost")\
                   .return_field("analysis_time")\
                   .return_field("vector_score")\
                   .sort_by("vector_score")\
                   .dialect(2)

            # 執行搜尋
            results = self.redis_client.ft(self.VECTOR_INDEX_NAME).search(
                query,
                query_params={"query_vector": query_vector_bytes}
            )

            # 處理結果
            similar_files = []

            for i, doc in enumerate(results.docs):
                # 計算相似度（Redis 返回的是距離，需要轉換為相似度）
                distance = float(doc.vector_score) if hasattr(doc, 'vector_score') else 0.0
                similarity = 1 - distance  # COSINE 距離轉相似度

                # 過濾低相似度結果
                if similarity >= similarity_threshold:
                    # 從文檔 ID 中提取 UUID
                    doc_id = doc.id  # 格式: file:uuid
                    file_uuid = doc_id.replace(self.HASH_PREFIX, "") if doc_id.startswith(self.HASH_PREFIX) else doc_id

                    filename = getattr(doc, 'filename', 'unknown')
                    llm_tags_str = getattr(doc, 'llm_tags', '[]')
                    user_tags_str = getattr(doc, 'user_tags', '[]')
                    model_used = getattr(doc, 'model_used', 'unknown')
                    cost = float(getattr(doc, 'cost', '0'))
                    analysis_time = getattr(doc, 'analysis_time', 'unknown')

                    similar_files.append({
                        'uuid': file_uuid,
                        'filename': filename,
                        'llm_tags': json.loads(llm_tags_str),
                        'user_tags': json.loads(user_tags_str),
                        'model_used': model_used,
                        'cost': cost,
                        'analysis_time': analysis_time,
                        'similarity': similarity,
                        'distance': distance
                    })

            print(f"🔎 HNSW 檢索：候選 {len(results.docs)} → 命中 {len(similar_files)}（門檻 {similarity_threshold}）")
            return similar_files

        except Exception as e:
            print(f"❌ 向量搜尋失敗: {e}")
            import traceback
            print(f"   詳細錯誤: {traceback.format_exc()}")
            return []

    # ==================== Prompt 管理方法 ====================

    def get_prompt(self, file_type: str) -> Optional[Dict[str, str]]:
        """取得指定 file_type 的 prompt 設定"""
        key = f"prompt:{file_type}"
        data = self.redis_client.hgetall(key)
        if not data:
            return None
        return {k.decode('utf-8'): v.decode('utf-8') for k, v in data.items()}

    def set_prompt(self, file_type: str, model: str, prompt: str) -> bool:
        """儲存指定 file_type 的 prompt 設定"""
        key = f"prompt:{file_type}"
        self.redis_client.hset(key, mapping={
            b"file_type": file_type.encode('utf-8'),
            b"model": model.encode('utf-8'),
            b"prompt": prompt.encode('utf-8'),
            b"updated_at": datetime.now().isoformat().encode('utf-8')
        })
        return True

    def get_all_prompts(self) -> List[Dict[str, str]]:
        """取得所有 file_type 的 prompt 設定"""
        result = []
        for file_type in ["image", "pdf", "ppt", "excel", "word", "rag"]:
            data = self.get_prompt(file_type)
            if data:
                result.append(data)
        return result

    def close(self):
        """關閉 Redis 連接"""
        try:
            self.redis_client.close()
            print("✅ Redis 連接已關閉")
        except Exception as e:
            print(f"❌ 關閉 Redis 連接失敗: {e}")

# 全域 Redis 服務實例
redis_service = None

def get_redis_service() -> RedisService:
    """
    獲取 Redis 服務實例（單例模式）
    
    Returns:
        RedisService 實例
    """
    global redis_service
    if redis_service is None:
        redis_service = RedisService()
    return redis_service

# 便利函數
def store_file_to_redis(filename: str, 
                       llm_tags: List[str], 
                       user_tags: List[str], 
                       vector: List[float], 
                       model_used: str, 
                       cost: float) -> str:
    """
    便利函數：儲存檔案到 Redis
    
    Args:
        filename: 檔案名稱
        llm_tags: LLM 生成的標籤
        user_tags: 使用者標籤
        vector: 向量嵌入
        model_used: 使用的模型
        cost: 成本
    
    Returns:
        檔案 UUID
    """
    service = get_redis_service()
    return service.store_file_data(filename, llm_tags, user_tags, vector, model_used, cost)

def get_file_from_redis(file_uuid: str) -> Optional[Dict[str, Any]]:
    """
    便利函數：從 Redis 獲取檔案資料
    
    Args:
        file_uuid: 檔案 UUID
    
    Returns:
        檔案資料字典
    """
    service = get_redis_service()
    return service.get_file_data(file_uuid)

def search_files_by_combined_tags_convenience(tags: List[str]) -> List[Dict[str, Any]]:
    """
    便利函數：使用合併標籤搜尋檔案（LLM + User 標籤不做區分）

    Args:
        tags: 搜尋標籤列表

    Returns:
        符合條件的檔案資料列表
    """
    service = get_redis_service()
    return service.search_files_by_combined_tags(tags)

def search_files_by_tags_convenience(tags: List[str], search_type: str = "all_tags") -> List[Dict[str, Any]]:
    """
    便利函數：根據標籤搜尋檔案

    Args:
        tags: 搜尋標籤列表
        search_type: 搜尋類型 ("all_tags" 合併搜尋, "llm_tags" 只搜 LLM 標籤, "user_tags" 只搜用戶標籤)

    Returns:
        符合條件的檔案資料列表
    """
    service = get_redis_service()
    return service.search_files_by_tags(tags, search_type)


# ==================== 分層儲存相關擴充方法 ====================
# 以下方法新增至 RedisService 類別中（在類別定義內）
# 但為了不破壞現有結構，這裡以獨立註解說明

"""
請將以下方法加入 RedisService 類別中：

    def update_storage_tier(self, file_uuid: str, new_tier: str, s3_key: str = "", local_path: str = "") -> bool:
        更新儲存層級及相關欄位

    def update_heat_score(self, file_uuid: str, heat_score: float, access_count_7d: int,
                         access_count_30d: int, related_access_count: int) -> bool:
        更新熱度分數及存取計數

    def get_files_by_tier(self, tier: str) -> List[Dict[str, Any]]:
        取得特定層級的所有檔案
"""

if __name__ == "__main__":
    # 測試 Redis 服務
    print("🧪 測試 Redis 服務...")
    
    try:
        # 創建服務實例
        redis_service = RedisService()
        
        # 測試儲存資料
        test_vector = [0.1, 0.2, 0.3, 0.4, 0.5]  # 測試向量
        file_uuid = redis_service.store_file_data(
            filename="test_document.pdf",
            llm_tags=["AI", "機器學習", "Python"],
            user_tags=["重要", "課程資料"],
            vector=test_vector,
            model_used="gpt-5-chat-latest",
            cost=0.02
        )
        
        print(f"📁 測試檔案 UUID: {file_uuid}")
        
        # 測試獲取資料
        retrieved_data = redis_service.get_file_data(file_uuid)
        if retrieved_data:
            print("✅ 資料獲取測試成功")
            print(f"   檔案名稱: {retrieved_data['filename']}")
            print(f"   向量維度: {len(retrieved_data['vector'])}")
        
        # 測試更新標籤
        redis_service.update_file_tags(file_uuid, ["更新", "測試標籤"])
        
        # 測試列出所有檔案
        all_files = redis_service.list_all_files()
        print(f"📋 總共 {len(all_files)} 個檔案")
        
        # 測試不同搜尋模式
        print("\n🔍 測試標籤搜尋功能:")

        # 測試 LLM 標籤搜尋
        llm_search_results = redis_service.search_files_by_tags(["AI"], "llm_tags")
        print(f"   LLM標籤搜尋 'AI': {len(llm_search_results)} 個檔案")

        # 測試 User 標籤搜尋
        user_search_results = redis_service.search_files_by_tags(["重要"], "user_tags")
        print(f"   User標籤搜尋 '重要': {len(user_search_results)} 個檔案")

        # 測試合併標籤搜尋 (新功能)
        combined_search_results = redis_service.search_files_by_combined_tags(["AI", "重要"])
        print(f"   合併標籤搜尋 'AI'或'重要': {len(combined_search_results)} 個檔案")

        # 測試便利函數
        convenience_results = search_files_by_combined_tags_convenience(["Python"])
        print(f"   便利函數搜尋 'Python': {len(convenience_results)} 個檔案")
        
        # 獲取 Redis 資訊
        redis_info = redis_service.get_redis_info()
        print(f"📊 Redis 資訊: {redis_info}")
        
        # 清理測試資料
        redis_service.delete_file_data(file_uuid)
        print("🧹 測試資料已清理")
        
        print("🎉 Redis 服務測試完成！")
        
    except Exception as e:
        print(f"❌ Redis 服務測試失敗: {e}")
        import traceback
        traceback.print_exc()
