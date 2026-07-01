"""
Redis 向量搜尋包裝類
提供高級向量搜尋功能，結合 Redis Search 和傳統方法
"""

import sys
import os
from typing import List, Dict, Any, Optional, Union

# 添加專案路徑到 sys.path
project_root = os.path.dirname(os.path.abspath(__file__))
sys.path.append(project_root)

from redis_db.redis_service import get_redis_service


class RedisVectorSearch:
    """Redis 向量搜尋包裝類"""

    # 相似度分級標準
    SIMILARITY_LEVELS = {
        'very_high': (0.8, 1.0),    # 非常相似 80-100%
        'high': (0.65, 0.8),         # 高度相似 65-80%
        'medium': (0.5, 0.65),       # 中度相似 50-65%
        'low': (0.4, 0.5)            # 低度相似 40-50%
    }

    def __init__(self):
        """初始化向量搜尋服務"""
        self.redis_service = get_redis_service()

    @staticmethod
    def classify_similarity(similarity: float) -> str:
        """
        分類相似度等級

        Args:
            similarity: 相似度分數 (0-1)

        Returns:
            相似度等級標籤
        """
        for level, (low, high) in RedisVectorSearch.SIMILARITY_LEVELS.items():
            if low <= similarity < high:
                return level
        if similarity >= 0.8:
            return 'very_high'
        return 'very_low'

    def find_similar_files_by_vector(self,
                                   query_vector: List[float],
                                   top_k: int = 5,
                                   similarity_threshold: float = 0.5,
                                   use_redis_search: bool = True) -> List[Dict[str, Any]]:
        """
        根據向量搜尋相似檔案

        Args:
            query_vector: 查詢向量
            top_k: 返回最相似的檔案數量
            similarity_threshold: 相似度閾值（預設0.5，建議範圍0.4-0.7）
            use_redis_search: 是否使用 Redis Search（預設 True）

        Returns:
            相似檔案列表（按相似度分級標記）
        """
        if use_redis_search:
            return self._find_similar_with_redis_search(
                query_vector, top_k, similarity_threshold
            )
        else:
            return self._find_similar_with_brute_force(
                query_vector, top_k, similarity_threshold
            )

    def find_similar_files_by_uuid(self,
                                  target_file_uuid: str,
                                  top_k: int = 5,
                                  similarity_threshold: float = 0.5,
                                  use_redis_search: bool = True) -> List[Dict[str, Any]]:
        """
        根據檔案 UUID 搜尋相似檔案

        Args:
            target_file_uuid: 目標檔案 UUID
            top_k: 返回最相似的檔案數量
            similarity_threshold: 相似度閾值（預設0.5，建議範圍0.4-0.7）
            use_redis_search: 是否使用 Redis Search

        Returns:
            相似檔案列表（按相似度分級標記）
        """
        # 獲取目標檔案的向量
        target_data = self.redis_service.get_file_data(target_file_uuid)
        if not target_data:
            print(f"❌ 檔案 {target_file_uuid} 不存在")
            return []

        target_vector = target_data.get('vector', [])
        if not target_vector:
            print(f"❌ 檔案 {target_file_uuid} 沒有向量資料")
            return []

        print(f"🎯 目標檔案: {target_data['filename']}")
        print(f"📊 目標向量維度: {len(target_vector)}")
        print(f"⚠️ 注意：搜尋結果將排除目標檔案本身")

        # 搜尋相似檔案
        similar_files = self.find_similar_files_by_vector(
            target_vector, top_k, similarity_threshold, use_redis_search
        )

        # 排除目標檔案本身
        filtered_files = [f for f in similar_files if f.get('uuid') != target_file_uuid]

        print(f"🔍 排除目標檔案後，剩餘 {len(filtered_files)} 個相似檔案")

        return filtered_files

    def _find_similar_with_redis_search(self,
                                       query_vector: List[float],
                                       top_k: int,
                                       similarity_threshold: float) -> List[Dict[str, Any]]:
        """使用 Redis Search 進行向量搜尋"""
        try:
            similar_files = self.redis_service.vector_similarity_search(
                query_vector=query_vector,
                top_k=top_k,
                similarity_threshold=similarity_threshold
            )

            # 添加搜尋方法標記和相似度分級
            for file_data in similar_files:
                file_data['search_method'] = 'redis_search'
                if 'similarity' in file_data:
                    file_data['similarity_level'] = self.classify_similarity(file_data['similarity'])

            return similar_files

        except Exception as e:
            print(f"❌ Redis Search 搜尋失敗，回退到傳統方法: {e}")
            return self._find_similar_with_brute_force(
                query_vector, top_k, similarity_threshold
            )

    def _find_similar_with_brute_force(self,
                                      query_vector: List[float],
                                      top_k: int,
                                      similarity_threshold: float) -> List[Dict[str, Any]]:
        """使用傳統 brute-force 方法進行向量搜尋"""
        try:
            print(f"🔄 使用傳統方法進行向量搜尋...")
            print(f"   - Top K: {top_k}")
            print(f"   - 相似度閾值: {similarity_threshold}")

            # 導入 cosine_similarity 函數
            from test_vector_search import cosine_similarity

            # 獲取所有檔案
            all_files = self.redis_service.list_all_files()
            if not all_files:
                print("❌ 沒有找到任何檔案")
                return []

            # 計算相似度
            similar_files = []
            for file_data in all_files:
                file_vector = file_data.get('vector', [])
                if not file_vector:
                    continue  # 跳過沒有向量的檔案

                # 計算相似度
                similarity = cosine_similarity(query_vector, file_vector)

                # 過濾低相似度結果
                if similarity >= similarity_threshold:
                    similar_files.append({
                        'uuid': file_data.get('uuid', 'unknown'),
                        'filename': file_data.get('filename', 'unknown'),
                        'llm_tags': file_data.get('llm_tags', []),
                        'user_tags': file_data.get('user_tags', []),
                        'model_used': file_data.get('model_used', 'unknown'),
                        'cost': file_data.get('cost', 0),
                        'analysis_time': file_data.get('analysis_time', 'unknown'),
                        'similarity': similarity,
                        'similarity_level': self.classify_similarity(similarity),
                        'search_method': 'brute_force'
                    })

            # 按相似度排序並返回前 top_k 個
            similar_files.sort(key=lambda x: x['similarity'], reverse=True)
            result = similar_files[:top_k]

            print(f"✅ 傳統方法找到 {len(result)} 個相似檔案")
            return result

        except Exception as e:
            print(f"❌ 傳統方法搜尋失敗: {e}")
            import traceback
            print(f"   詳細錯誤: {traceback.format_exc()}")
            return []

    def compare_search_methods(self,
                             query_vector: List[float],
                             top_k: int = 5,
                             similarity_threshold: float = 0.7) -> Dict[str, Any]:
        """
        比較 Redis Search 和傳統方法的性能

        Args:
            query_vector: 查詢向量
            top_k: 返回最相似的檔案數量
            similarity_threshold: 相似度閾值

        Returns:
            比較結果
        """
        import time

        print("🔍 開始比較搜尋方法性能...")

        # 測試 Redis Search
        start_time = time.time()
        redis_results = self._find_similar_with_redis_search(
            query_vector, top_k, similarity_threshold
        )
        redis_time = time.time() - start_time

        # 測試傳統方法
        start_time = time.time()
        brute_force_results = self._find_similar_with_brute_force(
            query_vector, top_k, similarity_threshold
        )
        brute_force_time = time.time() - start_time

        # 計算性能比較
        speed_improvement = brute_force_time / redis_time if redis_time > 0 else 0

        comparison = {
            'redis_search': {
                'results_count': len(redis_results),
                'execution_time': redis_time,
                'results': redis_results
            },
            'brute_force': {
                'results_count': len(brute_force_results),
                'execution_time': brute_force_time,
                'results': brute_force_results
            },
            'performance': {
                'speed_improvement': speed_improvement,
                'faster_method': 'redis_search' if redis_time < brute_force_time else 'brute_force'
            }
        }

        print(f"📊 性能比較結果:")
        print(f"   - Redis Search: {len(redis_results)} 結果, {redis_time:.4f}s")
        print(f"   - Brute Force: {len(brute_force_results)} 結果, {brute_force_time:.4f}s")
        print(f"   - 速度提升: {speed_improvement:.2f}x")
        print(f"   - 較快方法: {comparison['performance']['faster_method']}")

        return comparison

    def get_index_info(self) -> Dict[str, Any]:
        """
        獲取向量索引資訊

        Returns:
            索引資訊
        """
        try:
            if self.redis_service.index_exists(self.redis_service.VECTOR_INDEX_NAME):
                # 獲取索引統計
                info = self.redis_service.redis_client.ft(
                    self.redis_service.VECTOR_INDEX_NAME
                ).info()

                return {
                    'index_exists': True,
                    'index_name': self.redis_service.VECTOR_INDEX_NAME,
                    'vector_dimension': self.redis_service.VECTOR_DIM,
                    'algorithm': 'HNSW',
                    'distance_metric': 'COSINE',
                    'documents_count': info.get('num_docs', 0),
                    'index_size': info.get('inverted_sz_mb', 0),
                    'raw_info': info
                }
            else:
                return {
                    'index_exists': False,
                    'index_name': self.redis_service.VECTOR_INDEX_NAME,
                    'message': '向量索引不存在'
                }
        except Exception as e:
            return {
                'index_exists': False,
                'error': str(e),
                'message': '無法獲取索引資訊'
            }

    def recreate_index(self) -> bool:
        """
        重新創建向量索引

        Returns:
            是否成功
        """
        try:
            print("🔧 重新創建向量索引...")

            # 刪除舊索引
            if self.redis_service.index_exists(self.redis_service.VECTOR_INDEX_NAME):
                self.redis_service.delete_vector_index()

            # 創建新索引
            success = self.redis_service.create_vector_index()

            if success:
                print("✅ 向量索引重新創建成功")
            else:
                print("❌ 向量索引重新創建失敗")

            return success

        except Exception as e:
            print(f"❌ 重新創建向量索引失敗: {e}")
            return False


def main():
    """主程式"""
    print("🔍 Redis 向量搜尋測試工具")
    print("=" * 60)

    # 初始化向量搜尋服務
    vector_search = RedisVectorSearch()

    while True:
        print("\n請選擇操作:")
        print("1. 根據檔案 UUID 搜尋相似檔案 (Redis Search)")
        print("2. 根據檔案 UUID 搜尋相似檔案 (傳統方法)")
        print("3. 比較搜尋方法性能")
        print("4. 查看向量索引資訊")
        print("5. 重新創建向量索引")
        print("6. 退出")

        choice = input("\n請輸入選項 (1-6): ").strip()

        if choice == '1' or choice == '2':
            target_uuid = input("\n請輸入目標檔案 UUID: ").strip()
            if target_uuid:
                try:
                    top_k = int(input("請輸入要返回的相似檔案數量 (預設 5): ").strip() or "5")
                    threshold = float(input("請輸入相似度閾值 (預設 0.7): ").strip() or "0.7")
                except ValueError:
                    top_k = 5
                    threshold = 0.7

                use_redis_search = (choice == '1')
                method_name = "Redis Search" if use_redis_search else "傳統方法"

                print(f"\n🔍 使用 {method_name} 搜尋與 {target_uuid} 相似的檔案...")
                similar_files = vector_search.find_similar_files_by_uuid(
                    target_uuid, top_k, threshold, use_redis_search
                )

                if similar_files:
                    print(f"\n✅ 找到 {len(similar_files)} 個相似檔案:")
                    from test_vector_search import display_file_info
                    for i, file_data in enumerate(similar_files, 1):
                        print(f"\n{i}. ", end="")
                        display_file_info(file_data)
                else:
                    print("❌ 沒有找到相似檔案")
            else:
                print("❌ 請輸入有效的檔案 UUID")

        elif choice == '3':
            target_uuid = input("\n請輸入目標檔案 UUID: ").strip()
            if target_uuid:
                # 獲取目標檔案的向量
                redis_service = get_redis_service()
                target_data = redis_service.get_file_data(target_uuid)
                if target_data and target_data.get('vector'):
                    query_vector = target_data['vector']
                    comparison = vector_search.compare_search_methods(query_vector)

                    print(f"\n📊 詳細比較結果:")
                    print(f"Redis Search: {comparison['redis_search']['results_count']} 結果")
                    print(f"傳統方法: {comparison['brute_force']['results_count']} 結果")
                    print(f"速度提升: {comparison['performance']['speed_improvement']:.2f}x")
                else:
                    print("❌ 無法獲取目標檔案向量")
            else:
                print("❌ 請輸入有效的檔案 UUID")

        elif choice == '4':
            print(f"\n📊 向量索引資訊:")
            index_info = vector_search.get_index_info()
            for key, value in index_info.items():
                if key != 'raw_info':
                    print(f"   - {key}: {value}")

        elif choice == '5':
            confirm = input("\n⚠️ 確定要重新創建向量索引嗎？(y/N): ").strip().lower()
            if confirm == 'y':
                vector_search.recreate_index()
            else:
                print("已取消操作")

        elif choice == '6':
            print("👋 再見！")
            break

        else:
            print("❌ 無效的選項，請重新選擇")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\n👋 程式被中斷，再見！")
    except Exception as e:
        print(f"\n❌ 程式執行錯誤: {e}")
        import traceback
        print(f"詳細錯誤: {traceback.format_exc()}")