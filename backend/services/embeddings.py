from functools import lru_cache
import math
import time
import httpx
from backend.config import get_settings

@lru_cache(maxsize=1)
def embedding_model():
    from sentence_transformers import SentenceTransformer
    settings = get_settings()
    model = SentenceTransformer(settings.embedding_model)
    get_dimension = getattr(model, "get_embedding_dimension", None)
    dimension = get_dimension() if get_dimension else model.get_sentence_embedding_dimension()
    if dimension != settings.embedding_dimension or settings.embedding_dimension != 384:
        raise ValueError("Embedding model must match the 384-dimensional database schema; migrate and reindex first.")
    return model


def tokenizer_for_chunking():
    return embedding_model().tokenizer if get_settings().embedding_provider == "local" else None


def _normalize(vector):
    norm = math.sqrt(sum(value * value for value in vector)) or 1.0
    return [value / norm for value in vector]


def _gemini_embed(texts: list[str], task_type: str) -> list[list[float]]:
    settings = get_settings()
    if not settings.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is required for Gemini embeddings")
    if not texts:
        return []
    body = {"requests": [{
        "model": f"models/{settings.gemini_embedding_model}",
        "content": {"parts": [{"text": text}]},
        "taskType": task_type,
        "outputDimensionality": settings.embedding_dimension,
    } for text in texts]}
    headers = {"x-goog-api-key": settings.gemini_api_key.get_secret_value()}
    last_error = None
    for attempt in range(3):
        try:
            response = httpx.post(
                f"{settings.gemini_base_url.rstrip('/')}/models/{settings.gemini_embedding_model}:batchEmbedContents",
                headers=headers, json=body, timeout=settings.request_timeout,
            )
            if response.status_code in {429, 500, 502, 503, 504} and attempt < 2:
                time.sleep(2 ** attempt)
                continue
            response.raise_for_status()
            vectors = [item["values"] for item in response.json()["embeddings"]]
            if len(vectors) != len(texts) or any(len(vector) != settings.embedding_dimension for vector in vectors):
                raise RuntimeError("Gemini returned an unexpected embedding dimension")
            return [_normalize(vector) for vector in vectors]
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(2 ** attempt)
    raise RuntimeError("Gemini embedding request failed") from last_error

def embed(texts: list[str]) -> list[list[float]]:
    if get_settings().embedding_provider == "gemini":
        return _gemini_embed(texts, "RETRIEVAL_DOCUMENT")
    return embedding_model().encode(texts, batch_size=32, normalize_embeddings=True).tolist()

@lru_cache(maxsize=1)
def reranker():
    from sentence_transformers import CrossEncoder
    return CrossEncoder(get_settings().reranker_model)

def embed_query(query: str) -> list[float]:
    """Optional Redis cache; failure falls back to uncached local inference."""
    import hashlib
    import json
    settings = get_settings()
    if not settings.redis_url:
        return embed_query_uncached(query)
    client = None
    key = "rag:embedding:" + hashlib.sha256(
        (settings.embedding_provider + settings.gemini_embedding_model + "\0" + query).encode()
    ).hexdigest()
    try:
        import redis
        client = redis.Redis.from_url(settings.redis_url, socket_timeout=1, socket_connect_timeout=1)
        cached = client.get(key)
        if cached:
            vector = json.loads(cached)
            if len(vector) == settings.embedding_dimension:
                return vector
    except Exception:
        client = None
    vector = embed_query_uncached(query)
    if client:
        try:
            client.setex(key, 3600, json.dumps(vector))
        except Exception:
            pass
    return vector


def embed_query_uncached(query: str) -> list[float]:
    if get_settings().embedding_provider == "gemini":
        return _gemini_embed([query], "RETRIEVAL_QUERY")[0]
    return embed([query])[0]
