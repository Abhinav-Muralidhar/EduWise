import io
import json
import pytest
from unittest.mock import patch, MagicMock
from app.extensions import db
from app.models.user import User
from app.models.resource import Resource
from app.models.knowledge_source import KnowledgeSource
from app.models.chunk import KnowledgeChunk
from app.services import gemini, embeddings
from app.utils.telemetry import build_telemetry_payload, get_sources_for_view

MOCK_QUIZ_QUESTIONS = [
    {
        "id": 0,
        "question": "What is the primary function of mitochondria?",
        "options": ["Energy production", "Protein synthesis", "DNA storage", "Cell division"],
        "answer_index": 0,
        "correct_index": 0
    }
]


def _make_response(status_code, payload):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = payload
    if status_code >= 400:
        import requests
        err = requests.exceptions.HTTPError(f"HTTP {status_code}")
        err.response = resp
        resp.raise_for_status.side_effect = err
    else:
        resp.raise_for_status.return_value = None
    return resp


@pytest.fixture
def user_with_source(app, test_user_id):
    """Fixture to create a knowledge source and chunk for the test user."""
    with app.app_context():
        ks = KnowledgeSource(
            user_id=test_user_id,
            title="Cell Biology Essentials",
            chunk_count=1
        )
        db.session.add(ks)
        db.session.flush()

        chunk = KnowledgeChunk(
            source_id=ks.id,
            content="Mitochondria generate most of the chemical energy needed to power the cell's biochemical reactions.",
            chunk_index=0,
            embedding=[0.1] * 768
        )
        db.session.add(chunk)
        db.session.commit()
        return ks.id, chunk.id


def test_telemetry_stored_on_generation(app, auth_client, test_user_id, user_with_source):
    """Test 1: After a generation, telemetry has retrieval_ms, generation_ms, total_ms, model names and sources."""
    ks_id, chunk_id = user_with_source

    gemini_payload = {
        "candidates": [{"content": {"parts": [{"text": json.dumps(MOCK_QUIZ_QUESTIONS)}]}}],
        "usageMetadata": {
            "promptTokenCount": 120,
            "candidatesTokenCount": 45,
            "totalTokenCount": 165
        }
    }
    emb_payload = {"embedding": {"values": [0.1] * 768}}

    def post_dispatch(url, **kwargs):
        if ":embedContent" in url or ":batchEmbedContents" in url:
            return _make_response(200, emb_payload)
        return _make_response(200, gemini_payload)

    with patch('requests.post', side_effect=post_dispatch):

        response = auth_client.post('/generate_quiz', data={
            'topic': 'Mitochondria function',
            'knowledge_source_id': str(ks_id)
        })
        assert response.status_code == 200

    with app.app_context():
        resource = Resource.query.filter_by(user_id=test_user_id, resource_type='quiz').order_by(Resource.id.desc()).first()
        assert resource is not None
        assert resource.telemetry_json is not None

        telem = json.loads(resource.telemetry_json)
        assert 'retrieval_ms' in telem and isinstance(telem['retrieval_ms'], (int, float))
        assert 'generation_ms' in telem and isinstance(telem['generation_ms'], (int, float))
        assert 'total_ms' in telem and isinstance(telem['total_ms'], (int, float))
        assert telem['generation_model'] == gemini.GENERATION_MODEL_NAME
        assert telem['embedding_model'] == "v1beta/models/gemini-embedding-2"
        assert telem['call_count'] == 1
        assert telem['prompt_tokens'] == 120
        assert telem['completion_tokens'] == 45
        assert telem['total_tokens'] == 165
        assert telem['grounded'] is True
        assert telem['source_requested'] is True
        assert telem['retrieval_failed'] is False
        assert len(telem['sources']) == 1
        assert telem['sources'][0]['chunk_id'] == chunk_id
        assert telem['sources'][0]['document_name'] == "Cell Biology Essentials"
        assert 'similarity' in telem['sources'][0]


def test_embedding_fallback_model_and_ungrounded_null(app, auth_client, test_user_id, user_with_source, monkeypatch):
    """F1 Test: Pinned embedding model is recorded accurately; null when ungrounded."""
    ks_id, _ = user_with_source
    monkeypatch.setitem(app.config, 'GEMINI_API_KEY', 'mock-test-gemini-key')

    gemini_payload = {
        "candidates": [{"content": {"parts": [{"text": json.dumps(MOCK_QUIZ_QUESTIONS)}]}}],
        "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "totalTokenCount": 15}
    }

    def dispatch_pinned(url, **kwargs):
        if "/v1beta/models/gemini-embedding-2:embedContent" in url:
            return _make_response(200, {"embedding": {"values": [0.1] * 768}})
        if ":generateContent" in url:
            return _make_response(200, gemini_payload)
        return _make_response(404, {})

    with patch('requests.post', side_effect=dispatch_pinned):
        resp1 = auth_client.post('/generate_quiz', data={
            'topic': 'Pinned embedding test',
            'knowledge_source_id': str(ks_id)
        })
        assert resp1.status_code == 200

    with app.app_context():
        r1 = Resource.query.filter_by(user_id=test_user_id).order_by(Resource.id.desc()).first()
        telem1 = json.loads(r1.telemetry_json)
        assert telem1['embedding_model'] == "v1beta/models/gemini-embedding-2"
        assert telem1['source_requested'] is True
        assert telem1['retrieval_failed'] is False

    # Ungrounded request (no knowledge_source_id -> no embedding call)
    with patch('app.services.gemini.requests.post', return_value=_make_response(200, gemini_payload)):
        resp2 = auth_client.post('/generate_quiz', data={'topic': 'Ungrounded embedding null test'})
        assert resp2.status_code == 200

    with app.app_context():
        r2 = Resource.query.filter_by(user_id=test_user_id).order_by(Resource.id.desc()).first()
        telem2 = json.loads(r2.telemetry_json)
        assert telem2['embedding_model'] is None
        assert telem2['grounded'] is False
        assert telem2['source_requested'] is False
        assert telem2['retrieval_failed'] is False


def test_usage_metadata_does_not_leak_across_requests(app, auth_client, test_user_id):
    """F2 Test: Per-request reset prevents tokens from leaking into a subsequent request whose Gemini call fails."""
    # Request 1: successful Gemini call with tokens
    success_payload = {
        "candidates": [{"content": {"parts": [{"text": json.dumps(MOCK_QUIZ_QUESTIONS)}]}}],
        "usageMetadata": {
            "promptTokenCount": 200,
            "candidatesTokenCount": 50,
            "totalTokenCount": 250
        }
    }
    with patch('app.services.gemini.requests.post', return_value=_make_response(200, success_payload)):
        r1 = auth_client.post('/generate_quiz', data={'topic': 'First Request With Tokens'})
        assert r1.status_code == 200

    # Request 2: PDF generation where theme Gemini call fails (500) and content call is mocked without usageMetadata
    with patch('app.services.gemini.requests.post', return_value=_make_response(500, {"error": "server error"})), \
         patch('app.services.gemini.generate_detailed_content', return_value="## Notes\n* Point A"), \
         patch('app.services.pdf_builder.create_pdf_reportlab', return_value=io.BytesIO(b'%PDF-1.4 dummy')), \
         patch('app.utils.resource_helper.cloudinary.uploader.upload', return_value={'secure_url': 'https://example.com/test.pdf'}):
        r2 = auth_client.post('/generate_pdf', data={'topic': 'Second Request Failed Theme Call'})
        assert r2.status_code == 200

    with app.app_context():
        res2 = Resource.query.filter_by(user_id=test_user_id, resource_type='pdf').order_by(Resource.id.desc()).first()
        assert res2 is not None
        telem2 = json.loads(res2.telemetry_json)
        assert telem2['prompt_tokens'] is None
        assert telem2['completion_tokens'] is None
        assert telem2['total_tokens'] is None
        assert telem2['call_count'] == 0


def test_two_gemini_calls_sum_tokens_and_call_count(app, auth_client, test_user_id):
    """F3 Test: Two Gemini calls in one request (PDF theme + content) sum tokens and set call_count == 2."""
    theme_resp = _make_response(200, {
        "candidates": [{"content": {"parts": [{"text": "font-title: Roboto; font-body: Roboto; bg-color: #FFFFFF; accent-color: #007BFF"}]}}],
        "usageMetadata": {
            "promptTokenCount": 30,
            "candidatesTokenCount": 10,
            "totalTokenCount": 40
        }
    })
    content_resp = _make_response(200, {
        "candidates": [{"content": {"parts": [{"text": "## Thermodynamics\n* Energy is conserved."}]}}],
        "usageMetadata": {
            "promptTokenCount": 100,
            "candidatesTokenCount": 80,
            "totalTokenCount": 180
        }
    })

    with patch('app.services.gemini.requests.post', side_effect=[theme_resp, content_resp]), \
         patch('app.services.pdf_builder.create_pdf_reportlab', return_value=io.BytesIO(b'%PDF-1.4 dummy')), \
         patch('app.utils.resource_helper.cloudinary.uploader.upload', return_value={'secure_url': 'https://example.com/thermo.pdf'}):
        resp = auth_client.post('/generate_pdf', data={'topic': 'Thermodynamics Notes'})
        assert resp.status_code == 200

    with app.app_context():
        res = Resource.query.filter_by(user_id=test_user_id, resource_type='pdf').order_by(Resource.id.desc()).first()
        assert res is not None
        telem = json.loads(res.telemetry_json)
        assert telem['call_count'] == 2
        assert telem['prompt_tokens'] == 130
        assert telem['completion_tokens'] == 90
        assert telem['total_tokens'] == 220

    # Verify non-numeric fields in usageMetadata never raise
    gemini.reset_usage_metadata()
    gemini.record_usage_metadata({"promptTokenCount": "not-an-int", "candidatesTokenCount": None, "totalTokenCount": True})
    gemini.record_usage_metadata({"promptTokenCount": 15, "candidatesTokenCount": 7, "totalTokenCount": 22})
    payload = build_telemetry_payload(1.0, 2.0, 3.0, gemini.GENERATION_MODEL_NAME, None, gemini.get_last_usage_metadata(), [], False)
    assert payload['call_count'] == 2
    assert payload['prompt_tokens'] == 15
    assert payload['completion_tokens'] == 7
    assert payload['total_tokens'] == 22


def test_get_sources_for_view_never_raises_on_bad_inputs(app):
    """F4 Test: get_sources_for_view handles None, 'garbage', {}, wrong types, and user_id=None without raising."""
    with app.app_context():
        assert get_sources_for_view(None, 1) == ("none", [])
        assert get_sources_for_view("garbage", 1) == ("none", [])
        assert get_sources_for_view({}, 1) == ("none", [])
        assert get_sources_for_view(12345, 1) == ("none", [])
        assert get_sources_for_view(["unexpected"], 1) == ("none", [])
        assert get_sources_for_view({"grounded": "yes"}, 1) == ("none", [])
        assert get_sources_for_view({"grounded": True, "sources": "not-a-list"}, 1) == ("none", [])
        assert get_sources_for_view({"grounded": True, "sources": [None, "bad", {"chunk_id": "abc"}]}, 1) == ("unavailable", [])
        assert get_sources_for_view({"grounded": True, "sources": [{"chunk_id": 1, "document_name": "Doc"}]}, None) == ("unavailable", [])


def test_sources_shown_equal_retrieved_chunks(app, auth_client, test_user_id, user_with_source):
    """Test 2: Sources shown equal the chunks actually retrieved for that generation."""
    ks_id, chunk_id = user_with_source

    gemini_payload = {
        "candidates": [{"content": {"parts": [{"text": json.dumps(MOCK_QUIZ_QUESTIONS)}]}}],
        "usageMetadata": {"totalTokenCount": 50}
    }
    emb_payload = {"embedding": {"values": [0.1] * 768}}

    def post_dispatch(url, **kwargs):
        if ":embedContent" in url or ":batchEmbedContents" in url:
            return _make_response(200, emb_payload)
        return _make_response(200, gemini_payload)

    with patch('requests.post', side_effect=post_dispatch):

        response = auth_client.post('/generate_quiz', data={
            'topic': 'Mitochondria function',
            'knowledge_source_id': str(ks_id)
        })
        assert response.status_code == 200

    with app.app_context():
        resource = Resource.query.filter_by(user_id=test_user_id, resource_type='quiz').order_by(Resource.id.desc()).first()
        res_id = resource.id

    view_resp = auth_client.get(f'/resource/{res_id}')
    assert view_resp.status_code == 200
    html = view_resp.data.decode()
    assert "Passages provided to the model" in html
    assert "Cell Biology Essentials" in html
    assert "Mitochondria generate most of the chemical energy" in html


def test_deleted_source_shows_unavailable_message(app, auth_client, test_user_id, user_with_source):
    """F5 Test: Grounded resource whose source was deleted renders 200 with neutral unavailable message."""
    ks_id, _ = user_with_source

    with patch('app.services.gemini.generate_quiz_content', return_value=MOCK_QUIZ_QUESTIONS), \
         patch('app.services.embeddings.requests.post', return_value=_make_response(200, {"embedding": {"values": [0.1] * 768}})):
        resp = auth_client.post('/generate_quiz', data={
            'topic': 'Mitochondria deleted source',
            'knowledge_source_id': str(ks_id)
        })
        assert resp.status_code == 200

    with app.app_context():
        res = Resource.query.filter_by(user_id=test_user_id, resource_type='quiz').order_by(Resource.id.desc()).first()
        res_id = res.id
        ks = db.session.get(KnowledgeSource, ks_id)
        db.session.delete(ks)
        db.session.commit()

    view_resp = auth_client.get(f'/resource/{res_id}')
    assert view_resp.status_code == 200
    html = view_resp.data.decode()
    assert "Passages provided to the model" in html
    assert "Source passages are no longer available." in html
    assert "Generated from general knowledge, not your notes." not in html

    preview_resp = auth_client.get(f'/api/resource/{res_id}/preview')
    assert preview_resp.status_code == 200
    assert preview_resp.get_json()['sources_state'] == "unavailable"


def test_three_display_states_render_expected_text(app, auth_client, test_user_id, user_with_source):
    """F5 Test: Grounded, ungrounded, and none states each render expected UI; none hides the section."""
    ks_id, chunk_id = user_with_source

    with app.app_context():
        res_grounded = Resource(
            user_id=test_user_id,
            resource_type='quiz',
            topic='State Grounded',
            content_json=json.dumps({"questions": MOCK_QUIZ_QUESTIONS}),
            telemetry_json=json.dumps({
                "grounded": True,
                "sources": [{"source_id": ks_id, "document_name": "Cell Biology Essentials", "chunk_id": chunk_id, "similarity": 0.9}]
            })
        )
        res_ungrounded = Resource(
            user_id=test_user_id,
            resource_type='quiz',
            topic='State Ungrounded',
            content_json=json.dumps({"questions": MOCK_QUIZ_QUESTIONS}),
            telemetry_json=json.dumps({"grounded": False, "sources": []})
        )
        res_none = Resource(
            user_id=test_user_id,
            resource_type='quiz',
            topic='State None',
            content_json=json.dumps({"questions": MOCK_QUIZ_QUESTIONS}),
            telemetry_json=None
        )
        db.session.add_all([res_grounded, res_ungrounded, res_none])
        db.session.commit()
        id_g, id_u, id_n = res_grounded.id, res_ungrounded.id, res_none.id

    html_g = auth_client.get(f'/resource/{id_g}').data.decode()
    assert "Passages provided to the model" in html_g
    assert "Cell Biology Essentials" in html_g
    assert "Mitochondria generate most of the chemical energy" in html_g

    html_u = auth_client.get(f'/resource/{id_u}').data.decode()
    assert "Passages provided to the model" in html_u
    assert "Generated from general knowledge, not your notes." in html_u

    html_n = auth_client.get(f'/resource/{id_n}').data.decode()
    assert "Passages provided to the model" not in html_n
    assert "sources-used" not in html_n


def test_multiple_chunks_same_document_deduped_into_one_card(app, auth_client, test_user_id):
    """F6 Test: Two chunks retrieved from the same document render as ONE document card with both passages."""
    with app.app_context():
        ks = KnowledgeSource(user_id=test_user_id, title="Linear Algebra Notes", chunk_count=2)
        db.session.add(ks)
        db.session.flush()

        c1 = KnowledgeChunk(
            source_id=ks.id,
            content="Eigenvalues satisfy the characteristic equation det(A - lambda I) = 0.",
            chunk_index=0,
            embedding=[0.5] * 768
        )
        c2 = KnowledgeChunk(
            source_id=ks.id,
            content="Eigenvectors corresponding to distinct eigenvalues are linearly independent.",
            chunk_index=1,
            embedding=[0.49] * 768
        )
        db.session.add_all([c1, c2])
        db.session.commit()
        ks_id = ks.id

    with patch('app.services.gemini.generate_quiz_content', return_value=MOCK_QUIZ_QUESTIONS), \
         patch('app.services.embeddings.requests.post', return_value=_make_response(200, {"embedding": {"values": [0.5] * 768}})):
        resp = auth_client.post('/generate_quiz', data={
            'topic': 'Eigenvalues and Eigenvectors',
            'knowledge_source_id': str(ks_id)
        })
        assert resp.status_code == 200

    with app.app_context():
        res = Resource.query.filter_by(user_id=test_user_id, resource_type='quiz').order_by(Resource.id.desc()).first()
        telem = json.loads(res.telemetry_json)
        assert len(telem['sources']) == 2
        res_id = res.id

    html = auth_client.get(f'/resource/{res_id}').data.decode()
    assert "Passages provided to the model" in html
    assert html.count('class="source-doc-card') == 1
    details_block = html.split('<details class="sources-used', 1)[1].split('</details>', 1)[0]
    assert details_block.count("Linear Algebra Notes") == 1
    assert "Eigenvalues satisfy the characteristic equation" in details_block
    assert "Eigenvectors corresponding to distinct eigenvalues" in details_block


def test_user_isolation_chunk_text(app, client, test_user_id):
    """Test 3: User A cannot see User B's chunk text through any resource page."""
    with app.app_context():
        user_b = User(username="user_b", email="b@example.com", password="hash_password_b")
        db.session.add(user_b)
        db.session.flush()

        ks_b = KnowledgeSource(user_id=user_b.id, title="User B Confidential Doc", chunk_count=1)
        db.session.add(ks_b)
        db.session.flush()

        chunk_b = KnowledgeChunk(
            source_id=ks_b.id,
            content="TOP_SECRET_USER_B_PASSAGE_CONTENT_DO_NOT_LEAK",
            chunk_index=0,
            embedding=[0.2] * 768
        )
        db.session.add(chunk_b)
        db.session.flush()

        telemetry = {
            "retrieval_ms": 15.0,
            "generation_ms": 120.0,
            "total_ms": 135.0,
            "generation_model": gemini.GENERATION_MODEL_NAME,
            "embedding_model": "v1beta/models/text-embedding-004",
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
            "grounded": True,
            "sources": [
                {
                    "source_id": ks_b.id,
                    "document_name": "User B Confidential Doc",
                    "chunk_id": chunk_b.id,
                    "similarity": 0.95
                }
            ]
        }
        res_a = Resource(
            user_id=test_user_id,
            resource_type='quiz',
            topic='Leaked quiz test',
            content_json=json.dumps({"questions": MOCK_QUIZ_QUESTIONS, "sources": ["User B Confidential Doc"]}),
            telemetry_json=json.dumps(telemetry)
        )
        db.session.add(res_a)
        db.session.commit()
        res_a_id = res_a.id

    with client.session_transaction() as sess:
        sess['user_id'] = test_user_id
        sess['username'] = "teststudent"
        sess['session_version'] = 1

    resp = client.get(f'/resource/{res_a_id}')
    assert resp.status_code == 200
    html = resp.data.decode()
    assert "TOP_SECRET_USER_B_PASSAGE_CONTENT_DO_NOT_LEAK" not in html
    assert "Source passages are no longer available." in html


def test_xss_chunk_content_escaped(app, auth_client, test_user_id):
    """Test 4: A chunk containing <script>alert(1)</script> renders as escaped text."""
    xss_payload = "<script>alert(1)</script>"

    with app.app_context():
        ks = KnowledgeSource(user_id=test_user_id, title="XSS Document Test", chunk_count=1)
        db.session.add(ks)
        db.session.flush()

        chunk = KnowledgeChunk(
            source_id=ks.id,
            content=f"{xss_payload} Safe content here.",
            chunk_index=0,
            embedding=[0.1] * 768
        )
        db.session.add(chunk)
        db.session.flush()

        telemetry = {
            "retrieval_ms": 10.0,
            "generation_ms": 100.0,
            "total_ms": 110.0,
            "generation_model": gemini.GENERATION_MODEL_NAME,
            "embedding_model": "v1beta/models/text-embedding-004",
            "grounded": True,
            "sources": [
                {
                    "source_id": ks.id,
                    "document_name": "XSS Document Test",
                    "chunk_id": chunk.id,
                    "similarity": 0.88
                }
            ]
        }
        resource = Resource(
            user_id=test_user_id,
            resource_type='quiz',
            topic='XSS Protection Quiz',
            content_json=json.dumps({"questions": MOCK_QUIZ_QUESTIONS, "sources": ["XSS Document Test"]}),
            telemetry_json=json.dumps(telemetry)
        )
        db.session.add(resource)
        db.session.commit()
        res_id = resource.id

    resp = auth_client.get(f'/resource/{res_id}')
    assert resp.status_code == 200
    html = resp.data.decode()
    assert xss_payload not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_topic_only_guest_general_knowledge_label(client, auth_client):
    """Test 5: Topic-only/guest generation shows the general-knowledge label and no sources."""
    with patch('app.services.gemini.generate_quiz_content', return_value=MOCK_QUIZ_QUESTIONS):
        resp_guest = client.post('/generate_quiz', data={'topic': 'World History'})
        assert resp_guest.status_code == 200
        html_guest = resp_guest.data.decode()
        assert "Generated from general knowledge, not your notes." in html_guest
        assert "source-doc-card" not in html_guest

    with patch('app.services.gemini.generate_quiz_content', return_value=MOCK_QUIZ_QUESTIONS):
        resp_auth = auth_client.post('/generate_quiz', data={'topic': 'Philosophy 101'})
        assert resp_auth.status_code == 200
        html_auth = resp_auth.data.decode()
        assert "Generated from general knowledge, not your notes." in html_auth
        assert "source-doc-card" not in html_auth


def test_forced_telemetry_exception_does_not_break_generation(app, auth_client, test_user_id, user_with_source):
    """Test 6: A forced telemetry exception does not break generation."""
    ks_id, _ = user_with_source

    with patch('app.services.gemini.generate_quiz_content', return_value=MOCK_QUIZ_QUESTIONS), \
         patch('app.services.retrieval.embed_query', return_value=[0.1] * 768), \
         patch('app.routes.generation.build_telemetry_payload', side_effect=RuntimeError("Forced telemetry failure")):

        response = auth_client.post('/generate_quiz', data={
            'topic': 'Fault Tolerance in Telemetry',
            'knowledge_source_id': str(ks_id)
        })
        assert response.status_code == 200
        html = response.data.decode()
        assert "Quiz generated successfully!" in html or "Mitochondria" in html
        assert "sources-used" not in html


def test_resource_with_telemetry_null_renders(app, auth_client, test_user_id):
    """Test 7: A resource with telemetry_json NULL renders without errors and hides sources section."""
    with app.app_context():
        old_resource = Resource(
            user_id=test_user_id,
            resource_type='quiz',
            topic='Legacy Quiz with Null Telemetry',
            content_json=json.dumps({"questions": MOCK_QUIZ_QUESTIONS}),
            telemetry_json=None
        )
        db.session.add(old_resource)
        db.session.commit()
        res_id = old_resource.id

    resp = auth_client.get(f'/resource/{res_id}')
    assert resp.status_code == 200
    html = resp.data.decode()
    assert "Legacy Quiz with Null Telemetry" in html
    assert "sources-used" not in html
    assert "Passages provided to the model" not in html


def test_pdf_records_theme_ms_and_quiz_has_null_theme_ms(app, auth_client, test_user_id):
    """S2 Test: PDF generation records numeric theme_ms and generation_ms; quiz generation records theme_ms as null."""
    theme_resp = _make_response(200, {
        "candidates": [{"content": {"parts": [{"text": "font-title: Roboto; font-body: Roboto; bg-color: #FFFFFF; accent-color: #007BFF"}]}}],
        "usageMetadata": {"promptTokenCount": 20, "candidatesTokenCount": 10, "totalTokenCount": 30}
    })
    content_resp = _make_response(200, {
        "candidates": [{"content": {"parts": [{"text": "## Optics\n* Light bends."}]}}],
        "usageMetadata": {"promptTokenCount": 80, "candidatesTokenCount": 40, "totalTokenCount": 120}
    })
    with patch('app.services.gemini.requests.post', side_effect=[theme_resp, content_resp]), \
         patch('app.services.pdf_builder.create_pdf_reportlab', return_value=io.BytesIO(b'%PDF-1.4 dummy')), \
         patch('app.utils.resource_helper.cloudinary.uploader.upload', return_value={'secure_url': 'https://example.com/optics.pdf'}):
        resp_pdf = auth_client.post('/generate_pdf', data={'topic': 'Geometric Optics'})
        assert resp_pdf.status_code == 200

    with app.app_context():
        pdf_res = Resource.query.filter_by(user_id=test_user_id, resource_type='pdf').order_by(Resource.id.desc()).first()
        assert pdf_res is not None
        pdf_telem = json.loads(pdf_res.telemetry_json)
        assert isinstance(pdf_telem['theme_ms'], (int, float)) and not isinstance(pdf_telem['theme_ms'], bool)
        assert isinstance(pdf_telem['generation_ms'], (int, float)) and not isinstance(pdf_telem['generation_ms'], bool)

    quiz_resp = _make_response(200, {
        "candidates": [{"content": {"parts": [{"text": json.dumps(MOCK_QUIZ_QUESTIONS)}]}}],
        "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 25, "totalTokenCount": 75}
    })
    with patch('app.services.gemini.requests.post', return_value=quiz_resp):
        resp_quiz = auth_client.post('/generate_quiz', data={'topic': 'Optics Quiz'})
        assert resp_quiz.status_code == 200

    with app.app_context():
        quiz_res = Resource.query.filter_by(user_id=test_user_id, resource_type='quiz').order_by(Resource.id.desc()).first()
        assert quiz_res is not None
        quiz_telem = json.loads(quiz_res.telemetry_json)
        assert 'theme_ms' in quiz_telem
        assert quiz_telem['theme_ms'] is None


def test_telemetry_report_honest_aggregation_and_formatting():
    """S3 Test: Synthetic rows verify NULL exclusion, malformed skip, grounded/ungrounded split, n<20 marker, and percentiles."""
    from scripts.telemetry_report import aggregate_telemetry_stats, format_telemetry_report

    rows = [
        # NULL and malformed rows for quiz (counted in rows_total only)
        ('quiz', None),
        ('quiz', None),
        ('quiz', '{malformed json'),
        ('quiz', '"not a dict"'),
        # Grounded quiz rows: total_ms [10, 20, 30, 40, 50] -> Med=30.0, P95=48.0 (linear interp k=3.8)
        ('quiz', json.dumps({'grounded': True, 'total_ms': 10.0, 'generation_ms': 8.0, 'total_tokens': 100})),
        ('quiz', json.dumps({'grounded': True, 'total_ms': 20.0, 'generation_ms': 16.0, 'total_tokens': 200})),
        ('quiz', json.dumps({'grounded': True, 'total_ms': 30.0, 'generation_ms': 24.0, 'total_tokens': 300})),
        ('quiz', json.dumps({'grounded': True, 'total_ms': 40.0, 'generation_ms': 32.0, 'total_tokens': None})),
        ('quiz', json.dumps({'grounded': True, 'total_ms': 50.0, 'generation_ms': 40.0, 'total_tokens': 400})),
        # Ungrounded quiz rows: total_ms [5, 15] -> Med=10.0, P95=14.5
        ('quiz', json.dumps({'grounded': False, 'total_ms': 5.0, 'generation_ms': 4.0, 'total_tokens': 50})),
        ('quiz', json.dumps({'grounded': False, 'total_ms': 15.0, 'generation_ms': 12.0, 'total_tokens': 70})),
        # PDF row with theme_ms
        ('pdf', json.dumps({'grounded': True, 'theme_ms': 125.5, 'generation_ms': 500.0, 'total_ms': 700.0, 'total_tokens': 900})),
    ]

    stats = aggregate_telemetry_stats(rows)
    q = stats['quiz']
    assert q['rows_total'] == 11
    assert q['n_with_telemetry'] == 7
    assert q['grounded_n'] == 5
    assert q['ungrounded_n'] == 2

    # Grounded split percentiles (hand-computed)
    assert q['grounded']['n'] == 5
    assert q['grounded']['small_sample'] is True
    assert q['grounded']['total_ms_med'] == pytest.approx(30.0)
    assert q['grounded']['total_ms_p95'] == pytest.approx(48.0)
    assert q['grounded']['generation_ms_med'] == pytest.approx(24.0)
    assert q['grounded']['generation_ms_p95'] == pytest.approx(38.4)
    assert q['grounded']['theme_ms_med'] is None
    assert q['grounded']['avg_tokens'] == pytest.approx(250.0)

    # Ungrounded split
    assert q['ungrounded']['n'] == 2
    assert q['ungrounded']['total_ms_med'] == pytest.approx(10.0)
    assert q['ungrounded']['total_ms_p95'] == pytest.approx(14.5)
    assert q['ungrounded']['avg_tokens'] == pytest.approx(60.0)

    # PDF theme_ms median
    assert stats['pdf']['grounded']['theme_ms_med'] == pytest.approx(125.5)

    report_text = format_telemetry_report(stats)
    assert "(n<20)" in report_text
    assert "[grounded]" in report_text
    assert "[ungrounded]" in report_text
    assert "Theme ms Med" in report_text
    assert "Latency stats cover successful generations only." in report_text

    # Empty input handling
    empty_stats = aggregate_telemetry_stats([])
    assert empty_stats == {}
    empty_text = format_telemetry_report(empty_stats)
    assert "No resources found." in empty_text
    assert "Latency stats cover successful generations only." in empty_text


def test_telemetry_report_excludes_retrieval_failed_from_splits():
    """Rows with retrieval_failed=True are counted on their own line and excluded from grounded/ungrounded medians."""
    from scripts.telemetry_report import aggregate_telemetry_stats, format_telemetry_report

    rows = [
        ('quiz', json.dumps({'grounded': True, 'retrieval_failed': False, 'total_ms': 10.0, 'generation_ms': 8.0, 'total_tokens': 100})),
        ('quiz', json.dumps({'grounded': False, 'retrieval_failed': False, 'total_ms': 20.0, 'generation_ms': 15.0, 'total_tokens': 80})),
        # retrieval_failed=True must NOT distort grounded or ungrounded counts/medians
        ('quiz', json.dumps({'grounded': False, 'retrieval_failed': True, 'total_ms': 9999.0, 'generation_ms': 500.0, 'total_tokens': 900})),
        ('quiz', json.dumps({'grounded': True, 'retrieval_failed': True, 'total_ms': 8888.0, 'generation_ms': 400.0, 'total_tokens': 700})),
    ]

    stats = aggregate_telemetry_stats(rows)
    q = stats['quiz']
    assert q['rows_total'] == 4
    assert q['n_with_telemetry'] == 4
    assert q['grounded_n'] == 1
    assert q['ungrounded_n'] == 1
    assert q['retrieval_failed_n'] == 2
    assert q['grounded']['total_ms_med'] == pytest.approx(10.0)
    assert q['ungrounded']['total_ms_med'] == pytest.approx(20.0)

    report_text = format_telemetry_report(stats)
    assert "[retrieval_failed]" in report_text
    assert "2 (n<20)" in report_text
