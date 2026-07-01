"""
RAG 問答服務（純向量檢索）

流程：使用者問題 → 向量語意檢索取 top K → 用命中檔案的描述 + 標籤組 context
→ 丟 GPT-5 / Gemini 生成回答 → 回傳答案 + 引用來源。

Prompt 沿用既有「system 寫死在程式碼、user 模板存 Redis 可編輯」的慣例（參見 pdfs.py）：
    - "rag"：答案生成 user 模板（含 {context} / {query} 佔位符）
"""

from .ai_client import chat_completion
from .text_embedding import generate_embedding

try:
    from redis_db.redis_service import get_redis_service
except ImportError:
    get_redis_service = None


def _redis_service():
    """
    取得 Redis 服務實例。模組載入時 redis_db 可能尚未在 sys.path（取決於匯入順序），
    故在此於呼叫時再嘗試解析一次，確保描述補抓與 prompt 讀取能正常運作。
    """
    global get_redis_service
    if get_redis_service is None:
        try:
            from redis_db.redis_service import get_redis_service as _grs
            get_redis_service = _grs
        except ImportError:
            return None
    try:
        return get_redis_service()
    except Exception as e:
        print(f"⚠️ 取得 Redis 服務失敗: {e}")
        return None


# ==================== 檢索參數 ====================

RAG_DEFAULT_TOP_K = 5            # 最終餵給 LLM 的來源檔案數
RAG_SIMILARITY_THRESHOLD = 0.4  # 向量相似度門檻

# ==================== 系統提示（固定於程式碼） ====================

RAG_SYSTEM_PROMPT = (
    "你是一個專業的知識庫問答助手。你只能根據「提供的文件內容」回答使用者的問題，"
    "不可以使用文件以外的知識，也不可以捏造。若提供的文件不足以回答，請誠實說明"
    "「目前知識庫中的資料不足以回答這個問題」，不要編造答案。"
)

# ==================== 預設 user 模板（可被 Redis 覆寫） ====================

DEFAULT_RAG_PROMPT = """請根據以下從知識庫檢索到的文件內容，回答使用者的問題。

【檢索到的文件】
{context}

【使用者問題】
{query}

【回答要求】
1. 只依據上方文件內容作答，資料不足時請明說，不要捏造。
2. 用繁體中文、條理清晰地回答。
3. 回答最後加一行「引用來源：」，列出你實際參考到的檔案名稱（逗號分隔）。"""


# ==================== 輔助函式 ====================

def _get_user_prompt_template(file_type: str, default_template: str) -> str:
    """讀取 Redis 中可編輯的 user 模板，取不到則回退到程式碼預設值（沿用 pdfs.py 慣例）"""
    try:
        redis_svc = _redis_service()
        prompt_data = redis_svc.get_prompt(file_type) if redis_svc else None
        return prompt_data["prompt"] if prompt_data else default_template
    except Exception:
        return default_template


def _build_context(sources: list) -> str:
    """把命中檔案的描述 + 標籤組成餵給 LLM 的 context 文字"""
    blocks = []
    for i, src in enumerate(sources, 1):
        tags = src.get("tags", [])
        tags_str = "、".join(tags) if tags else "（無標籤）"
        desc = src.get("description") or "（無描述）"
        blocks.append(
            f"文件 {i}：{src.get('filename', 'unknown')}\n"
            f"  描述：{desc}\n"
            f"  標籤：{tags_str}"
        )
    return "\n\n".join(blocks)


# ==================== 主流程 ====================

def rag_query(query: str,
              top_k: int = RAG_DEFAULT_TOP_K,
              similarity_threshold: float = RAG_SIMILARITY_THRESHOLD,
              provider: str = "openai") -> dict:
    """
    RAG 問答主流程（純向量檢索）

    Args:
        query: 使用者問題
        top_k: 最終參考的來源檔案數
        similarity_threshold: 向量相似度門檻
        provider: 答案生成模型，"openai"、"gemini" 或 "ollama"（本地）；
                  向量檢索一律用 OpenAI embedding，不受此參數影響

    Returns:
        dict: {answer, sources, source_count, provider}
    """
    print(f"\n🔍 RAG: {query}（provider={provider}, top_k={top_k}, 門檻={similarity_threshold}）")

    # 1. 問題轉向量
    embedding_result = generate_embedding(
        tags_list=[], content="", description=query,
        filename="rag_query", file_type="query",
    )
    if not embedding_result.get("success"):
        raise RuntimeError(f"查詢向量生成失敗: {embedding_result.get('error', '未知錯誤')}")
    query_vector = embedding_result.get("embedding")
    if not query_vector:
        raise RuntimeError("查詢向量生成結果為空")

    # 2. 向量語意檢索
    # 延遲匯入：請求時 sys.path 已含專案根目錄（api_route.py 啟動時已 append）
    from redis_vector_search import RedisVectorSearch
    vector_search = RedisVectorSearch()
    hits = vector_search.find_similar_files_by_vector(
        query_vector=query_vector,
        top_k=top_k,
        similarity_threshold=similarity_threshold,
        use_redis_search=True,
    )

    # 檢索 0 筆：不呼叫生成 LLM，直接回覆
    if not hits:
        print("📚 召回 0 個檔案，跳過生成")
        return {
            "answer": "目前知識庫中找不到與您問題相關的文件，無法回答。",
            "sources": [],
            "source_count": 0,
            "provider": provider,
        }

    # 3. 對每個 uuid 補抓 description（向量檢索結果不含 description）
    redis_svc = _redis_service()
    sources = []
    for hit in hits:
        uuid = hit.get("uuid")
        description = ""
        if redis_svc and uuid:
            try:
                file_data = redis_svc.get_file_data(uuid)
                if file_data:
                    description = file_data.get("description", "") or ""
            except Exception as e:
                print(f"⚠️ 取得檔案 {uuid} 描述失敗: {e}")
        tags = (hit.get("llm_tags", []) or []) + (hit.get("user_tags", []) or [])
        sources.append({
            "uuid": uuid,
            "filename": hit.get("filename", "unknown"),
            "description": description,
            "tags": tags,
            "similarity": hit.get("similarity"),
        })

    # 召回摘要（重要訊息：符合的檔案 + 相似度 + 描述）
    print(f"📚 召回 {len(sources)} 個檔案：")
    for s in sources:
        sim = f"{s['similarity']:.3f}" if s["similarity"] is not None else "—"
        desc = (s["description"] or "（無描述）").replace("\n", " ")
        if len(desc) > 50:
            desc = desc[:50] + "…"
        print(f"   [{sim}] {s['filename']}｜{desc}")

    context_text = _build_context(sources)

    # 4. 生成回答
    template = _get_user_prompt_template("rag", DEFAULT_RAG_PROMPT)
    user_prompt = template.replace("{context}", context_text).replace("{query}", query)
    answer = chat_completion(
        system_prompt=RAG_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        provider=provider,
        max_tokens=1024,
    )

    return {
        "answer": answer,
        "sources": sources,
        "source_count": len(sources),
        "provider": provider,
    }
