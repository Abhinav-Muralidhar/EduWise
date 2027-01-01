import io
from unittest.mock import patch
from app.models.knowledge_source import KnowledgeSource

def test_unauthenticated_dashboard_redirects(client):
    res = client.get('/dashboard')
    assert res.status_code == 302
    assert '/login' in res.headers['Location'] or '/' in res.headers['Location']

def test_authenticated_dashboard_access(auth_client):
    res = auth_client.get('/dashboard')
    assert res.status_code == 200
    assert b"Knowledge Base" in res.data or b"Hey, teststudent" in res.data

def test_keep_alive_endpoint(client):
    res = client.get('/keep-alive')
    assert res.status_code == 200
    assert res.json == {"status": "alive"}

def test_knowledge_list_endpoint(auth_client, app, test_user_id):
    with app.app_context():
        from app.extensions import db
        ks = KnowledgeSource(user_id=test_user_id, title="Calculus Chapter 1", chunk_count=3)
        db.session.add(ks)
        db.session.commit()

    res = auth_client.get('/knowledge/')
    assert res.status_code == 200
    data = res.get_json()
    assert 'sources' in data
    assert len(data['sources']) == 1
    assert data['sources'][0]['title'] == "Calculus Chapter 1"
    assert data['sources'][0]['chunk_count'] == 3

def test_knowledge_upload_route(auth_client):
    dummy_text = b"Photosynthesis transforms light into energy. Chloroplasts contain chlorophyll."
    data = {
        'file': (io.BytesIO(dummy_text), 'biology.txt'),
        'title': 'Biology Unit 1'
    }
    
    with patch('app.services.embeddings.embed_texts', return_value=[[0.1]*768, [0.2]*768]):
        res = auth_client.post('/knowledge/upload', data=data, content_type='multipart/form-data', follow_redirects=True)
        assert res.status_code == 200
        assert b"Biology Unit 1" in res.data or b"Successfully indexed" in res.data


def test_quiz_generation_requires_topic(auth_client):
    res = auth_client.post('/generate_quiz', data={'topic': ''}, follow_redirects=True)
    assert res.status_code == 200
    assert b"Topic is required." in res.data


def test_quiz_generation_topic_only(auth_client):
    dummy_questions = [
        {"question": "What is the capital of Italy?", "options": ["Rome", "Milan", "Naples", "Turin"], "answer_index": 0}
    ]
    with patch('app.services.gemini.generate_quiz_content', return_value=dummy_questions):
        res = auth_client.post('/generate_quiz', data={'topic': 'Roman History'}, follow_redirects=True)
        assert res.status_code == 200
        assert b"What is the capital of Italy?" in res.data


def test_quiz_generation_with_rag_knowledge_source(auth_client, app, test_user_id):
    with app.app_context():
        from app.extensions import db
        from app.models.chunk import KnowledgeChunk
        ks = KnowledgeSource(user_id=test_user_id, title="Physics 101", chunk_count=1)
        db.session.add(ks)
        db.session.flush()
        chunk = KnowledgeChunk(source_id=ks.id, content="Newton's second law is F = ma.", chunk_index=0, embedding=[0.1]*768)
        db.session.add(chunk)
        db.session.commit()
        ks_id = ks.id

    dummy_questions = [
        {"question": "What is Newton second law?", "options": ["F=ma", "E=mc^2", "V=IR", "P=IV"], "answer_index": 0}
    ]
    with patch('app.services.retrieval.embed_query', return_value=[0.1]*768), \
         patch('app.services.gemini.generate_quiz_content', return_value=dummy_questions) as mock_gen:
        res = auth_client.post('/generate_quiz', data={
            'topic': 'Second Law of Motion',
            'knowledge_source_id': str(ks_id)
        }, follow_redirects=True)
        assert res.status_code == 200
        assert b"What is Newton second law?" in res.data
        assert mock_gen.called
        # Verify rag_context was passed to Gemini
        call_kwargs = mock_gen.call_args[1]
        assert "Newton's second law is F = ma." in call_kwargs.get('rag_context', '')


def test_view_saved_quiz_and_submit(auth_client, app, test_user_id):
    import json
    from app.extensions import db
    from app.models.resource import Resource

    quiz_data = {
        'questions': [
            {'id': 0, 'question': 'What is H2O?', 'options': ['Water', 'Oxygen', 'Hydrogen', 'Carbon'], 'correct_index': 0, 'answer_index': 0}
        ],
        'sources': ['Chemistry 101']
    }
    with app.app_context():
        res_obj = Resource(
            user_id=test_user_id,
            resource_type='quiz',
            topic='Quiz: Chemistry',
            content_json=json.dumps(quiz_data)
        )
        db.session.add(res_obj)
        db.session.commit()
        res_id = res_obj.id

    # 1. Owner can open the saved quiz
    get_res = auth_client.get(f'/resource/{res_id}')
    assert get_res.status_code == 200
    assert b"What is H2O?" in get_res.data
    assert b"Grounded" in get_res.data

    # 2. Owner can submit the quiz and receive a score
    post_res = auth_client.post('/submit_quiz', data={'question_0': '0'})
    assert post_res.status_code == 200
    assert b"1 / 1" in post_res.data or b"Score" in post_res.data or b"Result" in post_res.data or b"What is H2O?" in post_res.data


def test_view_saved_flashcards(auth_client, app, test_user_id):
    import json
    from app.extensions import db
    from app.models.resource import Resource

    cards_data = {
        'flashcards': [
            {'question': 'What is ATP?', 'answer': 'Adenosine Triphosphate, energy currency of the cell.'}
        ],
        'sources': ['Bio Chapter 3']
    }
    with app.app_context():
        res_obj = Resource(
            user_id=test_user_id,
            resource_type='flashcard',
            topic='Flashcards on: ATP',
            content_json=json.dumps(cards_data)
        )
        db.session.add(res_obj)
        db.session.commit()
        res_id = res_obj.id

    get_res = auth_client.get(f'/resource/{res_id}')
    assert get_res.status_code == 200
    assert b"What is ATP?" in get_res.data
    assert b"Bio Chapter 3" in get_res.data


def test_view_resource_unauthorized_returns_404(client, app, test_user_id):
    import json
    from app.extensions import db
    from app.models.resource import Resource
    from app.models.user import User
    from werkzeug.security import generate_password_hash

    # Create another user and a resource belonging to test_user_id
    with app.app_context():
        user2 = User(username='otheruser', email='other@example.com', password=generate_password_hash('pass12345'), session_version=1)
        db.session.add(user2)
        
        res_obj = Resource(
            user_id=test_user_id,
            resource_type='quiz',
            topic='Quiz: Secret Physics',
            content_json=json.dumps({'questions': [], 'sources': []})
        )
        db.session.add(res_obj)
        db.session.commit()
        user2_id = user2.id
        res_id = res_obj.id

    # Log in as user2
    with client.session_transaction() as sess:
        sess['user_id'] = user2_id
        sess['username'] = 'otheruser'
        sess['session_version'] = 1

    # User 2 tries to access User 1's resource
    get_res = client.get(f'/resource/{res_id}')
    assert get_res.status_code == 404


def test_view_resource_null_content_graceful_redirect(auth_client, app, test_user_id):
    from app.extensions import db
    from app.models.resource import Resource

    with app.app_context():
        # Older row with null content_json
        res_obj = Resource(
            user_id=test_user_id,
            resource_type='quiz',
            topic='Quiz: Old Era Topic',
            content_json=None
        )
        db.session.add(res_obj)
        db.session.commit()
        res_id = res_obj.id

    get_res = auth_client.get(f'/resource/{res_id}', follow_redirects=True)
    assert get_res.status_code == 200
    assert b"This resource was created before saving was added." in get_res.data


def test_public_pages_and_seo(client):
    """Verify that About, Privacy, Terms, robots.txt, and sitemap.xml load correctly without authentication."""
    # About page
    res_about = client.get('/about')
    assert res_about.status_code == 200
    assert b"Abhinav M" in res_about.data
    assert b"Abhinav Muralidhar" in res_about.data
    assert b"https://github.com/Abhinav-Muralidhar" in res_about.data
    assert b"https://www.linkedin.com/in/abhinav-muralidhar/" in res_about.data

    # Privacy page
    res_privacy = client.get('/privacy')
    assert res_privacy.status_code == 200
    assert b"Privacy Policy" in res_privacy.data

    # Terms page
    res_terms = client.get('/terms')
    assert res_terms.status_code == 200
    assert b"Terms of Service" in res_terms.data

    # robots.txt
    res_robots = client.get('/robots.txt')
    assert res_robots.status_code == 200
    assert res_robots.mimetype == 'text/plain'
    assert b"User-agent: *" in res_robots.data
    assert b"Sitemap:" in res_robots.data

    # sitemap.xml
    res_sitemap = client.get('/sitemap.xml')
    assert res_sitemap.status_code == 200
    assert res_sitemap.mimetype == 'application/xml'
    assert b"<urlset" in res_sitemap.data
    assert b"/about</loc>" in res_sitemap.data


def test_resource_preview_api_endpoint(auth_client, app, test_user_id):
    """Verify that /api/resource/<id>/preview returns structured JSON slide/doc data."""
    import json
    from app.extensions import db
    from app.models.resource import Resource

    deck_data = {
        'slides': [
            {'slide_type': 'intro', 'title': 'Quantum Mechanics 101', 'points': ['Wave function', 'Superposition']}
        ],
        'theme': {'bg-color': '#18181B', 'font-color-title': '#FFFFFF', 'accent-color': '#3B82F6'}
    }
    with app.app_context():
        res_obj = Resource(
            user_id=test_user_id,
            resource_type='pptx',
            topic='Quantum Mechanics 101',
            file_url='https://res.cloudinary.com/dummy/raw/upload/test.pptx',
            content_json=json.dumps(deck_data)
        )
        db.session.add(res_obj)
        db.session.commit()
        res_id = res_obj.id

    res = auth_client.get(f'/api/resource/{res_id}/preview')
    assert res.status_code == 200
    data = res.get_json()
    assert data['success'] is True
    assert data['topic'] == 'Quantum Mechanics 101'
    assert data['resource_type'] == 'pptx'
    assert 'slides' in data['content']
    assert len(data['content']['slides']) == 1
    assert data['content']['slides'][0]['title'] == 'Quantum Mechanics 101'


def test_resource_preview_unauthorized_returns_404(client, app, test_user_id):
    """Verify unauthorized users cannot access another user's preview data."""
    import json
    from app.extensions import db
    from app.models.resource import Resource
    from app.models.user import User
    from werkzeug.security import generate_password_hash

    with app.app_context():
        user2 = User(username='previewuser2', email='preview2@example.com', password=generate_password_hash('pass12345'), session_version=1)
        db.session.add(user2)
        res_obj = Resource(
            user_id=test_user_id,
            resource_type='pptx',
            topic='Private Notes',
            content_json=json.dumps({'slides': []})
        )
        db.session.add(res_obj)
        db.session.commit()
        user2_id = user2.id
        res_id = res_obj.id

    with client.session_transaction() as sess:
        sess['user_id'] = user2_id
        sess['username'] = 'previewuser2'
        sess['session_version'] = 1

    res = client.get(f'/api/resource/{res_id}/preview')
    assert res.status_code == 404


def test_favicon_route_and_template_links(client):
    res_ico = client.get('/favicon.ico')
    assert res_ico.status_code == 200
    assert len(res_ico.data) > 0
    res_ico.close()

    for path in ('/', '/privacy'):
        res = client.get(path)
        assert res.status_code == 200
        assert b'favicon.svg' in res.data
        assert b'favicon-96x96.png' in res.data
        assert b'apple-touch-icon.png' in res.data
        assert b'favicon.ico' in res.data


def test_privacy_page_disclosures(client):
    res = client.get('/privacy')
    assert res.status_code == 200
    assert b'Last updated: December 2026' in res.data
    assert b'https://ai.google.dev/gemini-api/terms' in res.data
    assert b"don't upload anything private or confidential" in res.data
    assert b'free tier' in res.data
    assert b'human reviewers may read it' in res.data
    assert b'including guest ones' in res.data
    assert b'Cloudinary' in res.data
    assert b'Anyone with the link can open them' in res.data
    assert b'Google Search' not in res.data
    assert b'Wikipedia' not in res.data
    assert b'Openverse' not in res.data
    assert b'Wikimedia Commons' not in res.data
    assert b'its slide or PDF file stays on Cloudinary' in res.data
    assert b'Slide and PDF files on Cloudinary are not deleted' in res.data


def test_save_and_reopen_explanation_without_gemini_and_with_passages(auth_client, app, test_user_id):
    import json
    from app.extensions import db
    from app.models.chunk import KnowledgeChunk
    from app.models.resource import Resource

    with app.app_context():
        ks = KnowledgeSource(user_id=test_user_id, title="Quantum Intro", chunk_count=1)
        db.session.add(ks)
        db.session.flush()
        chunk = KnowledgeChunk(
            source_id=ks.id,
            content="Wave-particle duality describes quantum entities exhibiting both wave and particle traits.",
            chunk_index=0,
            embedding=[0.1] * 768,
        )
        db.session.add(chunk)
        db.session.commit()
        ks_id = ks.id

    with patch('app.services.retrieval.embed_query', return_value=[0.1] * 768), \
         patch('app.services.gemini.generate_explanation', return_value="Light behaves like both a wave and a particle."):
        res_gen = auth_client.post('/present', data={
            'topic': 'Wave-Particle Duality',
            'knowledge_source_id': str(ks_id),
        })
        assert res_gen.status_code == 200
        assert b"Light behaves like both a wave and a particle." in res_gen.data

    with app.app_context():
        saved = Resource.query.filter_by(user_id=test_user_id, resource_type='explanation').one()
        res_id = saved.id
        payload = json.loads(saved.content_json)
        assert payload['explanation'] == "Light behaves like both a wave and a particle."
        assert payload['sources'] == ["Quantum Intro"]

    res_dash = auth_client.get('/dashboard')
    assert res_dash.status_code == 200
    assert f'/resource/{res_id}'.encode() in res_dash.data
    assert b'Open' in res_dash.data

    with patch('app.services.gemini.generate_explanation', side_effect=AssertionError("Gemini must not be called")), \
         patch('app.services.gemini._call_gemini', side_effect=AssertionError("Gemini must not be called")):
        res_open = auth_client.get(f'/resource/{res_id}')
        assert res_open.status_code == 200
        assert b"Light behaves like both a wave and a particle." in res_open.data
        assert b"Grounded in: Quantum Intro" in res_open.data
        assert b"Passages provided to the model" in res_open.data
        assert b"Wave-particle duality describes quantum entities" in res_open.data


def test_explanation_empty_or_failed_gemini_not_saved(auth_client, app, test_user_id):
    from app.models.resource import Resource

    for bad_output in (None, "``` ```", "###   "):
        with patch('app.services.gemini._call_gemini', return_value=bad_output):
            res = auth_client.post('/present', data={'topic': 'Failing Topic'}, follow_redirects=False)
            assert res.status_code == 302
            assert '/dashboard' in res.headers['Location']
            with auth_client.session_transaction() as sess:
                flashes = [msg for _, msg in sess.get('_flashes', [])]
            assert any("couldn't generate an explanation" in m.lower() for m in flashes)

    with app.app_context():
        assert Resource.query.filter_by(user_id=test_user_id, resource_type='explanation').count() == 0


def test_explanation_owner_isolation_and_xss_inert(client, auth_client, app, test_user_id):
    import json
    from app.extensions import db
    from app.models.resource import Resource
    from app.models.user import User
    from werkzeug.security import generate_password_hash

    xss_text = "Safe intro </script><img src=x onerror=alert(1)> safe end"
    with app.app_context():
        res_obj = Resource(
            user_id=test_user_id,
            resource_type='explanation',
            topic='XSS Test',
            content_json=json.dumps({'explanation': xss_text, 'sources': []}),
        )
        other = User(username='otherexp', email='otherexp@example.com', password=generate_password_hash('pass12345'), session_version=1)
        db.session.add_all([res_obj, other])
        db.session.commit()
        res_id = res_obj.id
        other_id = other.id

    res_owner = auth_client.get(f'/resource/{res_id}')
    assert res_owner.status_code == 200
    assert b'</script><img' not in res_owner.data
    assert b'<img src=x onerror=alert(1)>' not in res_owner.data
    assert b'\\u003c/script\\u003e\\u003cimg src=x onerror=alert(1)\\u003e' in res_owner.data

    with client.session_transaction() as sess:
        sess['user_id'] = other_id
        sess['username'] = 'otherexp'
        sess['session_version'] = 1

    res_other = client.get(f'/resource/{res_id}')
    assert res_other.status_code == 404


def test_summary_not_saved_to_database(auth_client, app, test_user_id):
    from app.models.resource import Resource

    with patch('app.services.gemini.generate_summary', return_value="Concise summary sentence."):
        res = auth_client.post('/summarize_text', data={'text': 'Long lecture notes about cellular respiration.'})
        assert res.status_code == 200
        assert b"Concise summary sentence." in res.data

    with app.app_context():
        assert Resource.query.filter_by(user_id=test_user_id, resource_type='summary').count() == 0
        assert Resource.query.filter_by(user_id=test_user_id).count() == 0


def test_hidden_legacy_summary_and_empty_explanation_rows_excluded_everywhere(auth_client, app, test_user_id):
    import json
    from app.extensions import db
    from app.models.resource import Resource

    with app.app_context():
        legacy_summary = Resource(user_id=test_user_id, resource_type='summary', topic='Old Summary Row', content_json=None, is_favorite=True)
        legacy_expl = Resource(user_id=test_user_id, resource_type='explanation', topic='Old Empty Explanation', content_json=None, is_favorite=True)
        saved_expl = Resource(
            user_id=test_user_id,
            resource_type='explanation',
            topic='Saved Explanation Row',
            content_json=json.dumps({'explanation': 'Stored body', 'sources': []}),
            is_favorite=False,
        )
        saved_quiz = Resource(
            user_id=test_user_id,
            resource_type='quiz',
            topic='Saved Quiz Row',
            content_json=json.dumps({'questions': [], 'sources': []}),
            is_favorite=False,
        )
        db.session.add_all([legacy_summary, legacy_expl, saved_expl, saved_quiz])
        db.session.commit()

    res_dash = auth_client.get('/dashboard')
    assert res_dash.status_code == 200
    assert b"Old Summary Row" not in res_dash.data
    assert b"Old Empty Explanation" not in res_dash.data
    assert b"Saved Explanation Row" in res_dash.data
    assert b"Saved Quiz Row" in res_dash.data
    assert b"2 Saved" in res_dash.data

    res_prof = auth_client.get('/profile')
    assert res_prof.status_code == 200
    assert b">2</div>" in res_prof.data
    assert b">0</div>" in res_prof.data

    with app.app_context():
        # Rows are hidden, not deleted
        assert Resource.query.filter_by(user_id=test_user_id).count() == 4



