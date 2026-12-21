import json
import threading
from flask import current_app
from app.models.chunk import KnowledgeChunk
from app.models.knowledge_source import KnowledgeSource
from app.services import gemini, embeddings

_thread_local = threading.local()


def set_source_requested(requested: bool):
    _thread_local.source_requested = bool(requested)


def get_source_requested() -> bool:
    return bool(getattr(_thread_local, 'source_requested', False))


def set_retrieval_failed(failed: bool):
    _thread_local.retrieval_failed = bool(failed)


def get_retrieval_failed() -> bool:
    return bool(getattr(_thread_local, 'retrieval_failed', False))


def reset_telemetry_metrics():
    """Clear per-request thread-local accumulators before each generation request."""
    gemini.reset_usage_metadata()
    embeddings.reset_last_embedding_model()
    _thread_local.source_requested = False
    _thread_local.retrieval_failed = False


def _safe_int_token(val):
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return int(val)
    return None


def build_telemetry_payload(retrieval_ms, generation_ms, total_ms, generation_model, embedding_model, usage_metadata, chunks, grounded, theme_ms=None):
    """
    Constructs the dictionary stored in Resource.telemetry_json.
    Stores IDs and names only, not chunk text.
    Token counts are recorded from accumulated usage metadata when present; otherwise null.
    """
    prompt_tokens = None
    completion_tokens = None
    total_tokens = None
    call_count = 0

    if usage_metadata and isinstance(usage_metadata, dict):
        prompt_tokens = _safe_int_token(
            usage_metadata.get('promptTokenCount')
            if usage_metadata.get('promptTokenCount') is not None
            else usage_metadata.get('prompt_token_count')
        )
        completion_tokens = _safe_int_token(
            usage_metadata.get('candidatesTokenCount')
            if usage_metadata.get('candidatesTokenCount') is not None
            else usage_metadata.get('candidates_token_count')
        )
        total_tokens = _safe_int_token(
            usage_metadata.get('totalTokenCount')
            if usage_metadata.get('totalTokenCount') is not None
            else usage_metadata.get('total_token_count')
        )
        raw_cc = usage_metadata.get('call_count')
        if isinstance(raw_cc, int) and not isinstance(raw_cc, bool):
            call_count = raw_cc
        elif any(t is not None for t in (prompt_tokens, completion_tokens, total_tokens)):
            call_count = 1

    sources_list = []
    if chunks:
        for c in chunks:
            sources_list.append({
                "source_id": c.get('source_id'),
                "document_name": c.get('source_title'),
                "chunk_id": c.get('chunk_id') if c.get('chunk_id') is not None else c.get('id'),
                "similarity": c.get('similarity')
            })

    return {
        "retrieval_ms": round(float(retrieval_ms), 2),
        "theme_ms": round(float(theme_ms), 2) if theme_ms is not None else None,
        "generation_ms": round(float(generation_ms), 2),
        "total_ms": round(float(total_ms), 2),
        "generation_model": generation_model,
        "embedding_model": embedding_model,
        "models": {
            "generation": generation_model,
            "embedding": embedding_model
        },
        "call_count": call_count,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "sources": sources_list,
        "grounded": bool(grounded and len(sources_list) > 0),
        "source_requested": get_source_requested(),
        "retrieval_failed": get_retrieval_failed()
    }


def get_sources_for_view(telemetry_data, user_id):
    """
    Safely resolve parsed telemetry_data into (state, sources_used).
    Never raises on None, non-dict, malformed/missing keys, wrong types, deleted chunks,
    or user_id=None.

    States:
      - "grounded": telemetry exists, grounded is True, and >= 1 chunk resolves for user_id
      - "unavailable": telemetry exists, grounded is True, but 0 chunks resolve
      - "ungrounded": telemetry exists, grounded is False
      - "none": telemetry missing, invalid, or unparseable
    """
    try:
        if not telemetry_data or not isinstance(telemetry_data, dict):
            return "none", []

        grounded_val = telemetry_data.get('grounded')
        if not isinstance(grounded_val, bool):
            return "none", []

        if not grounded_val:
            return "ungrounded", []

        raw_sources = telemetry_data.get('sources')
        if raw_sources is None:
            return "unavailable", []
        if not isinstance(raw_sources, list):
            return "none", []

        clean_chunk_ids = []
        valid_entries = []
        for entry in raw_sources:
            if not isinstance(entry, dict):
                continue
            raw_cid = entry.get('chunk_id')
            if isinstance(raw_cid, bool) or raw_cid is None:
                continue
            try:
                cid = int(raw_cid)
            except (TypeError, ValueError):
                continue
            clean_chunk_ids.append(cid)
            valid_entries.append((cid, entry))

        if not clean_chunk_ids:
            return "unavailable", []

        clean_user_id = None
        if user_id is not None and not isinstance(user_id, bool):
            try:
                clean_user_id = int(user_id)
            except (TypeError, ValueError):
                clean_user_id = None

        if not clean_user_id:
            return "unavailable", []

        chunks = (
            KnowledgeChunk.query
            .join(KnowledgeSource, KnowledgeChunk.source_id == KnowledgeSource.id)
            .filter(
                KnowledgeChunk.id.in_(clean_chunk_ids),
                KnowledgeSource.user_id == clean_user_id
            )
            .all()
        )
        chunks_by_id = {c.id: c.content for c in chunks if c.content}

        if not chunks_by_id:
            return "unavailable", []

        docs_by_key = {}
        seen_chunk_ids = set()
        for cid, entry in valid_entries:
            if cid not in chunks_by_id or cid in seen_chunk_ids:
                continue
            seen_chunk_ids.add(cid)

            raw_sid = entry.get('source_id')
            sid = None
            if raw_sid is not None and not isinstance(raw_sid, bool):
                try:
                    sid = int(raw_sid)
                except (TypeError, ValueError):
                    sid = None

            raw_name = entry.get('document_name')
            doc_name = str(raw_name).strip() if raw_name is not None else ""
            if not doc_name:
                doc_name = "Unknown Document"

            group_key = ('id', sid) if sid is not None else ('name', doc_name)
            if group_key not in docs_by_key:
                docs_by_key[group_key] = {
                    'source_id': sid,
                    'document_name': doc_name,
                    'passages': []
                }
            docs_by_key[group_key]['passages'].append(chunks_by_id[cid][:300])

        sources_used = list(docs_by_key.values())
        if not sources_used:
            return "unavailable", []

        return "grounded", sources_used
    except Exception as e:
        try:
            current_app.logger.warning("Error resolving sources for view: %s", e)
        except Exception:
            pass
        return "none", []


def resolve_sources_display(raw_telemetry, user_id):
    """
    Accepts a JSON string, dict, or None and returns template/API context:
    {'sources_state', 'is_grounded', 'sources_used'}.
    """
    telemetry_data = raw_telemetry
    if isinstance(raw_telemetry, str):
        stripped = raw_telemetry.strip()
        if not stripped:
            telemetry_data = None
        else:
            try:
                telemetry_data = json.loads(stripped)
            except Exception as e:
                try:
                    current_app.logger.warning("Error parsing telemetry JSON: %s", e)
                except Exception:
                    pass
                telemetry_data = None

    state, sources_used = get_sources_for_view(telemetry_data, user_id)
    return {
        'sources_state': state,
        'is_grounded': (state == 'grounded'),
        'sources_used': sources_used
    }
