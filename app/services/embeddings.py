import threading
import time
import requests
from flask import current_app

API_VERSION = "v1beta"
EMBEDDING_MODEL_NAME = "models/gemini-embedding-2"
EMBEDDING_DIM = 768
MAX_ATTEMPTS = 3
RETRY_BACKOFFS = (1.0, 2.0)
PER_REQUEST_TIMEOUT = 30
CALL_DEADLINE_SECONDS = 90.0

_thread_local = threading.local()


class EmbeddingError(Exception):
    """Raised when embedding generation fails instead of degrading silently to zero vectors."""


def reset_last_embedding_model():
    _thread_local.last_embedding_model = None


def get_last_embedding_model():
    return getattr(_thread_local, 'last_embedding_model', None)


def _set_last_embedding_model(version, model_name):
    if version and model_name:
        _thread_local.last_embedding_model = f"{version}/{model_name}"
    else:
        _thread_local.last_embedding_model = model_name


def _sanitize_error_message(raw_text: str, api_key: str) -> str:
    msg = (raw_text or "").strip().replace("\r", " ").replace("\n", " ")
    if api_key:
        msg = msg.replace(api_key, "[REDACTED]")
    return msg[:200]


def _extract_error_message(response, api_key: str) -> str:
    msg = ""
    try:
        data = response.json()
        if isinstance(data, dict):
            err = data.get('error')
            if isinstance(err, dict):
                msg = str(err.get('message') or err.get('status') or "")
            elif err is not None:
                msg = str(err)
    except ValueError:
        msg = getattr(response, 'text', '') or ""
    return _sanitize_error_message(msg, api_key)


def _validate_vector(values) -> list[float]:
    if not isinstance(values, list) or len(values) != EMBEDDING_DIM:
        got_len = len(values) if isinstance(values, list) else type(values).__name__
        raise EmbeddingError(f"Expected {EMBEDDING_DIM}-dim embedding vector, got {got_len}.")

    floats = []
    for x in values:
        if isinstance(x, bool) or not isinstance(x, (int, float)):
            raise EmbeddingError("Embedding vector contains non-numeric values.")
        floats.append(float(x))

    if all(x == 0.0 for x in floats):
        raise EmbeddingError("Embedding API returned an all-zero vector.")

    return floats


def _post_with_retry(url: str, body: dict, api_key: str, deadline: float) -> dict:
    headers = {
        'x-goog-api-key': api_key,
        'Content-Type': 'application/json',
    }
    last_error = None

    for attempt in range(1, MAX_ATTEMPTS + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise EmbeddingError(f"Embedding call for {EMBEDDING_MODEL_NAME} exceeded {CALL_DEADLINE_SECONDS:.0f}s deadline.")

        timeout = min(PER_REQUEST_TIMEOUT, remaining)
        try:
            response = requests.post(url, json=body, headers=headers, timeout=timeout)
        except requests.RequestException as exc:
            err_msg = _sanitize_error_message(str(exc), api_key)
            current_app.logger.warning(
                "Embedding request exception | model=%s attempt=%d/%d error_type=%s msg=%s",
                EMBEDDING_MODEL_NAME, attempt, MAX_ATTEMPTS, type(exc).__name__, err_msg
            )
            last_error = EmbeddingError(f"Embedding network error ({type(exc).__name__}): {err_msg}")
            if attempt >= MAX_ATTEMPTS:
                raise last_error from exc
        else:
            status = response.status_code
            if status == 200:
                try:
                    data = response.json()
                except ValueError as exc:
                    raise EmbeddingError("Embedding API returned invalid JSON.") from exc
                if not isinstance(data, dict):
                    raise EmbeddingError("Embedding API returned unexpected JSON payload.")
                return data

            err_msg = _extract_error_message(response, api_key)
            current_app.logger.warning(
                "Embedding API error | status=%s model=%s attempt=%d/%d msg=%s",
                status, EMBEDDING_MODEL_NAME, attempt, MAX_ATTEMPTS, err_msg
            )
            last_error = EmbeddingError(f"Embedding API returned status {status}: {err_msg}")
            is_retryable = (status == 429 or status >= 500)
            if not is_retryable or attempt >= MAX_ATTEMPTS:
                raise last_error

        backoff = RETRY_BACKOFFS[attempt - 1]
        if time.monotonic() + backoff >= deadline:
            raise EmbeddingError(f"Embedding retry backoff for {EMBEDDING_MODEL_NAME} would exceed {CALL_DEADLINE_SECONDS:.0f}s deadline.")
        time.sleep(backoff)

    raise last_error or EmbeddingError("Embedding API request failed.")


def embed_texts(texts: list[str]) -> list[list[float]]:
    """
    Batch embed a list of texts using pinned Gemini Embedding model (v1beta/models/gemini-embedding-2).
    Returns a list of 768-dimensional non-zero float vectors. Raises EmbeddingError on failure.
    """
    if not texts:
        return []

    api_key = current_app.config.get('GEMINI_API_KEY')
    if not api_key:
        current_app.logger.error("GEMINI_API_KEY is not configured for embeddings.")
        raise EmbeddingError("GEMINI_API_KEY is not configured for embeddings.")

    url = f"https://generativelanguage.googleapis.com/{API_VERSION}/{EMBEDDING_MODEL_NAME}:batchEmbedContents"
    deadline = time.monotonic() + CALL_DEADLINE_SECONDS
    batch_size = 50
    all_embeddings = []

    for i in range(0, len(texts), batch_size):
        batch = texts[i:i + batch_size]
        requests_payload = [
            {
                "model": EMBEDDING_MODEL_NAME,
                "content": {"parts": [{"text": t}]},
                "outputDimensionality": EMBEDDING_DIM
            }
            for t in batch
        ]
        data = _post_with_retry(url, {"requests": requests_payload}, api_key, deadline)
        embeddings_list = data.get('embeddings')
        if not isinstance(embeddings_list, list) or len(embeddings_list) != len(batch):
            got_count = len(embeddings_list) if isinstance(embeddings_list, list) else type(embeddings_list).__name__
            raise EmbeddingError(f"Batch embedding count mismatch: expected {len(batch)}, got {got_count}.")

        batch_vectors = [_validate_vector(item.get('values') if isinstance(item, dict) else None) for item in embeddings_list]
        _set_last_embedding_model(API_VERSION, EMBEDDING_MODEL_NAME)
        all_embeddings.extend(batch_vectors)

    return all_embeddings


def embed_query(query: str) -> list[float]:
    """
    Embed a single search query string using pinned Gemini Embedding model (v1beta/models/gemini-embedding-2).
    Returns a 768-dimensional non-zero float vector. Raises ValueError on empty query and EmbeddingError on API failure.
    """
    if not query or not query.strip():
        raise ValueError("Query must not be empty.")

    api_key = current_app.config.get('GEMINI_API_KEY')
    if not api_key:
        current_app.logger.error("GEMINI_API_KEY is not configured for embedding query.")
        raise EmbeddingError("GEMINI_API_KEY is not configured for embedding query.")

    url = f"https://generativelanguage.googleapis.com/{API_VERSION}/{EMBEDDING_MODEL_NAME}:embedContent"
    deadline = time.monotonic() + CALL_DEADLINE_SECONDS
    body = {
        "model": EMBEDDING_MODEL_NAME,
        "content": {"parts": [{"text": query}]},
        "outputDimensionality": EMBEDDING_DIM
    }
    data = _post_with_retry(url, body, api_key, deadline)
    values = (data.get('embedding') or {}).get('values')
    vector = _validate_vector(values)
    _set_last_embedding_model(API_VERSION, EMBEDDING_MODEL_NAME)
    return vector
