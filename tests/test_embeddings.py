import io
import json
import logging
import pytest
from unittest.mock import MagicMock, patch

from app.extensions import db
from app.models.knowledge_source import KnowledgeSource
from app.models.chunk import KnowledgeChunk
from app.models.resource import Resource
from app.services.embeddings import (
    EmbeddingError,
    EMBEDDING_MODEL_NAME,
    embed_query,
    embed_texts,
    get_last_embedding_model,
    reset_last_embedding_model,
)


def _mock_http_response(status_code, json_data=None, text=""):
    resp = MagicMock()
    resp.status_code = status_code
    if json_data is not None:
        resp.json.return_value = json_data
    else:
        resp.json.side_effect = ValueError("No JSON")
    resp.text = text
    return resp


@pytest.fixture
def patched_key(app, monkeypatch):
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-secret-embedding-key-xyz")
    return "test-secret-embedding-key-xyz"


def test_404_raises_embedding_error_without_retries_or_zeros(app, patched_key):
    with app.app_context():
        reset_last_embedding_model()
        with patch("app.services.embeddings.requests.post", return_value=_mock_http_response(404, {"error": {"message": "Model not found"}})) as mock_post:
            with pytest.raises(EmbeddingError) as exc_info:
                embed_query("cell biology")
            assert not isinstance(exc_info.value, ValueError)
            assert mock_post.call_count == 1
            assert get_last_embedding_model() is None

        with patch("app.services.embeddings.requests.post", return_value=_mock_http_response(404, {"error": {"message": "Model not found"}})) as mock_post_batch:
            with pytest.raises(EmbeddingError):
                embed_texts(["chunk one", "chunk two"])
            assert mock_post_batch.call_count == 1


def test_429_retries_then_succeeds_and_429_x3_raises(app, patched_key, monkeypatch):
    sleeps = []
    monkeypatch.setattr("app.services.embeddings.time.sleep", lambda s: sleeps.append(s))

    with app.app_context():
        reset_last_embedding_model()
        resp_429 = _mock_http_response(429, {"error": {"message": "Rate limit exceeded"}})
        resp_200 = _mock_http_response(200, {"embedding": {"values": [0.25] * 768}})

        with patch("app.services.embeddings.requests.post", side_effect=[resp_429, resp_200]) as mock_post:
            vec = embed_query("mitochondria")
            assert len(vec) == 768
            assert all(v == 0.25 for v in vec)
            assert mock_post.call_count == 2
            assert sleeps == [1.0]
            assert get_last_embedding_model() == f"v1beta/{EMBEDDING_MODEL_NAME}"

        sleeps.clear()
        with patch("app.services.embeddings.requests.post", side_effect=[resp_429, resp_429, resp_429]) as mock_post_fail:
            with pytest.raises(EmbeddingError):
                embed_query("mitochondria")
            assert mock_post_fail.call_count == 3
            assert sleeps == [1.0, 2.0]


def test_wrong_length_and_all_zero_vectors_raise_embedding_error(app, patched_key):
    with app.app_context():
        bad_len_resp = _mock_http_response(200, {"embedding": {"values": [0.1] * 12}})
        with patch("app.services.embeddings.requests.post", return_value=bad_len_resp):
            with pytest.raises(EmbeddingError):
                embed_query("wrong length")

        zero_resp = _mock_http_response(200, {"embedding": {"values": [0.0] * 768}})
        with patch("app.services.embeddings.requests.post", return_value=zero_resp):
            with pytest.raises(EmbeddingError):
                embed_query("zero vector")

        batch_bad_len = _mock_http_response(200, {"embeddings": [{"values": [0.1] * 768}, {"values": [0.1] * 10}]})
        with patch("app.services.embeddings.requests.post", return_value=batch_bad_len):
            with pytest.raises(EmbeddingError):
                embed_texts(["a", "b"])

        batch_zero = _mock_http_response(200, {"embeddings": [{"values": [0.0] * 768}]})
        with patch("app.services.embeddings.requests.post", return_value=batch_zero):
            with pytest.raises(EmbeddingError):
                embed_texts(["a"])

        with pytest.raises(ValueError):
            embed_query("   ")


def test_api_key_in_header_only_and_never_in_url_or_logs(app, patched_key, caplog):
    secret = patched_key
    caplog.set_level(logging.DEBUG)

    with app.app_context():
        err_resp = _mock_http_response(403, {"error": {"message": f"Invalid key {secret}"}})
        with patch("app.services.embeddings.requests.post", return_value=err_resp) as mock_post:
            with pytest.raises(EmbeddingError) as exc_info:
                embed_query("privacy test")

            called_url = mock_post.call_args[0][0]
            called_headers = mock_post.call_args[1]["headers"]
            called_body = mock_post.call_args[1]["json"]

            assert "key=" not in called_url
            assert secret not in called_url
            assert called_headers["x-goog-api-key"] == secret
            assert "taskType" not in called_body
            assert called_body["outputDimensionality"] == 768
            assert secret not in caplog.text
            assert secret not in str(exc_info.value)


def test_ingestion_embedding_failure_rolls_back_and_flashes(app, auth_client, test_user_id, patched_key):
    data = {
        "file": (io.BytesIO(b"Thermodynamics studies heat, work, temperature, and energy transformations."), "thermo.txt"),
        "title": "Thermo Chapter 1"
    }
    err_resp = _mock_http_response(404, {"error": {"message": "Not found"}})
    with patch("app.services.embeddings.requests.post", return_value=err_resp):
        resp = auth_client.post(
            "/knowledge/upload",
            data=data,
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        assert resp.status_code == 200
        html_text = resp.get_data(as_text=True)
        assert (
            "We couldn't index this document right now. Please try again later." in html_text
            or "We couldn\\u0027t index this document right now. Please try again later." in html_text
        )
        assert "Successfully indexed" not in html_text

    with app.app_context():
        assert KnowledgeSource.query.filter_by(user_id=test_user_id).count() == 0
        assert KnowledgeChunk.query.count() == 0


def test_query_embedding_failure_continues_ungrounded_with_telemetry_and_flash(app, auth_client, test_user_id, patched_key, caplog):
    with app.app_context():
        ks = KnowledgeSource(user_id=test_user_id, title="Linear Algebra", chunk_count=1)
        db.session.add(ks)
        db.session.flush()
        db.session.add(KnowledgeChunk(
            source_id=ks.id,
            content="Eigenvalues satisfy det(A - lambda I) = 0.",
            chunk_index=0,
            embedding=[0.1] * 768,
        ))
        db.session.commit()
        ks_id = ks.id

    quiz_questions = [
        {"id": 0, "question": "What is a matrix trace?", "options": ["Sum of diagonal", "Determinant", "Rank", "Norm"], "answer_index": 0}
    ]
    gemini_ok = _mock_http_response(200, {
        "candidates": [{"content": {"parts": [{"text": json.dumps(quiz_questions)}]}}],
        "usageMetadata": {"promptTokenCount": 40, "candidatesTokenCount": 20, "totalTokenCount": 60}
    })
    emb_404 = _mock_http_response(404, {"error": {"message": "Not found"}})

    def dispatch(url, **kwargs):
        if ":embedContent" in url:
            return emb_404
        return gemini_ok

    caplog.set_level(logging.WARNING)
    with patch("requests.post", side_effect=dispatch):
        resp = auth_client.post("/generate_quiz", data={
            "topic": "Linear Algebra",
            "knowledge_source_id": str(ks_id),
        })
        assert resp.status_code == 200
        html_text = resp.get_data(as_text=True)
        assert (
            "We couldn't search your notes right now, so this answer uses general knowledge." in html_text
            or "We couldn\\u0027t search your notes right now, so this answer uses general knowledge." in html_text
        )

    with app.app_context():
        res = Resource.query.filter_by(user_id=test_user_id, resource_type="quiz").order_by(Resource.id.desc()).first()
        assert res is not None
        telem = json.loads(res.telemetry_json)
        assert telem["grounded"] is False
        assert telem["source_requested"] is True
        assert telem["retrieval_failed"] is True
        assert telem["embedding_model"] is None


def test_missing_key_batch_mismatch_and_deadline_raise_embedding_error(app, monkeypatch):
    with app.app_context():
        monkeypatch.setitem(app.config, "GEMINI_API_KEY", None)
        with pytest.raises(EmbeddingError):
            embed_query("missing key")
        with pytest.raises(EmbeddingError):
            embed_texts(["missing key"])

        monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-secret-embedding-key-xyz")
        mismatch_resp = _mock_http_response(200, {"embeddings": [{"values": [0.1] * 768}]})
        with patch("app.services.embeddings.requests.post", return_value=mismatch_resp):
            with pytest.raises(EmbeddingError):
                embed_texts(["one", "two"])

        # Simulate monotonic clock advancing past 90s deadline between retries
        ticks = iter([100.0, 100.0, 195.0])
        monkeypatch.setattr("app.services.embeddings.time.monotonic", lambda: next(ticks))
        resp_503 = _mock_http_response(503, {"error": {"message": "Unavailable"}})
        with patch("app.services.embeddings.requests.post", return_value=resp_503):
            with pytest.raises(EmbeddingError):
                embed_query("deadline test")


def test_pdf_query_embedding_failure_logs_and_records_telemetry_without_flash(app, auth_client, test_user_id, patched_key, caplog):
    with app.app_context():
        ks = KnowledgeSource(user_id=test_user_id, title="Statics Notes", chunk_count=1)
        db.session.add(ks)
        db.session.flush()
        db.session.add(KnowledgeChunk(
            source_id=ks.id,
            content="Sum of forces equals zero at equilibrium.",
            chunk_index=0,
            embedding=[0.1] * 768,
        ))
        db.session.commit()
        ks_id = ks.id

    theme_resp = _mock_http_response(200, {
        "candidates": [{"content": {"parts": [{"text": "font-title: Roboto; font-body: Roboto; bg-color: #FFFFFF; accent-color: #007BFF"}]}}],
        "usageMetadata": {"promptTokenCount": 15, "candidatesTokenCount": 8, "totalTokenCount": 23}
    })
    content_resp = _mock_http_response(200, {
        "candidates": [{"content": {"parts": [{"text": "## Equilibrium\n* Forces balance."}]}}],
        "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 25, "totalTokenCount": 75}
    })
    emb_404 = _mock_http_response(404, {"error": {"message": "Not found"}})

    def dispatch(url, **kwargs):
        if ":embedContent" in url:
            return emb_404
        return dispatch.gemini_resps.pop(0)
    dispatch.gemini_resps = [theme_resp, content_resp]

    caplog.set_level(logging.WARNING)
    with patch("requests.post", side_effect=dispatch), \
         patch("app.services.pdf_builder.create_pdf_reportlab", return_value=io.BytesIO(b"%PDF-1.4 dummy")), \
         patch("app.utils.resource_helper.cloudinary.uploader.upload", return_value={"secure_url": "https://example.com/eq.pdf"}):
        resp = auth_client.post("/generate_pdf", data={
            "topic": "Equilibrium",
            "knowledge_source_id": str(ks_id),
        })
        assert resp.status_code == 200

    assert "Query embedding failed during retrieval" in caplog.text
    with auth_client.session_transaction() as sess:
        flashes = [msg for _, msg in sess.get("_flashes", [])]
    assert "We couldn't search your notes right now, so this answer uses general knowledge." not in flashes

    with app.app_context():
        res = Resource.query.filter_by(user_id=test_user_id, resource_type="pdf").order_by(Resource.id.desc()).first()
        telem = json.loads(res.telemetry_json)
        assert telem["grounded"] is False
        assert telem["source_requested"] is True
        assert telem["retrieval_failed"] is True
