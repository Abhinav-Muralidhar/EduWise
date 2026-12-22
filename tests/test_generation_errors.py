import logging
from unittest.mock import patch


def test_pptx_generation_error_returns_friendly_response_and_logs(app, auth_client, monkeypatch, caplog):
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-mock-gemini-key")
    caplog.set_level(logging.ERROR)

    with patch("app.services.gemini.get_dynamic_theme", side_effect=RuntimeError("boom")):
        # Standard form POST -> redirect with friendly flash message (never AttributeError / 500)
        resp = auth_client.post("/generate", data={"topic": "Thermodynamics"})
        assert resp.status_code == 302
        assert "/dashboard" in resp.headers["Location"]
        with auth_client.session_transaction() as sess:
            flashes = [msg for _, msg in sess.get("_flashes", [])]
        assert any("couldn't generate" in m.lower() for m in flashes)

        # XHR POST -> 503 JSON with friendly error message
        resp_xhr = auth_client.post(
            "/generate",
            data={"topic": "Thermodynamics"},
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        assert resp_xhr.status_code == 503
        data = resp_xhr.get_json()
        assert data["success"] is False
        assert "couldn't generate" in data["message"].lower()

    assert "PPTX generation failed for topic 'Thermodynamics'." in caplog.text


def test_pdf_generation_error_returns_friendly_response_and_logs(app, auth_client, monkeypatch, caplog):
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-mock-gemini-key")
    caplog.set_level(logging.ERROR)

    with patch("app.services.gemini.get_dynamic_theme", side_effect=RuntimeError("boom")):
        # Standard form POST -> redirect with friendly flash message (never AttributeError / 500)
        resp = auth_client.post("/generate_pdf", data={"topic": "Organic Chemistry"})
        assert resp.status_code == 302
        assert "/dashboard" in resp.headers["Location"]
        with auth_client.session_transaction() as sess:
            flashes = [msg for _, msg in sess.get("_flashes", [])]
        assert any("couldn't generate" in m.lower() for m in flashes)

        # XHR POST -> 503 JSON with friendly error message
        resp_xhr = auth_client.post(
            "/generate_pdf",
            data={"topic": "Organic Chemistry"},
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        assert resp_xhr.status_code == 503
        data = resp_xhr.get_json()
        assert data["success"] is False
        assert "couldn't generate" in data["message"].lower()

    assert "PDF generation failed for topic 'Organic Chemistry'." in caplog.text


def test_quiz_and_flashcards_json_parse_error_logs_warning(app, caplog):
    from app.services import gemini

    caplog.set_level(logging.WARNING)
    bad_payload = "{invalid-json-" + ("x" * 220) + "-TAIL_SHOULD_NOT_APPEAR"

    with app.app_context():
        with patch("app.services.gemini._call_gemini", return_value=bad_payload):
            assert gemini.generate_quiz_content("Thermodynamics") == []
            assert gemini.generate_flashcards("Thermodynamics") == []

    assert "Error parsing Gemini quiz JSON:" in caplog.text
    assert "Error parsing Gemini flashcards JSON:" in caplog.text
    assert bad_payload[:200] in caplog.text
    assert "TAIL_SHOULD_NOT_APPEAR" not in caplog.text


def test_pptx_and_pdf_rate_limit_use_get_rate_limit_key(app):
    from app.extensions import limiter
    from app.routes.generation import _get_rate_limit_key

    with app.test_request_context():
        pptx_limits = [
            (str(lim.limit), lim.key_func)
            for grp in limiter.limit_manager._decorated_limits["app.routes.generation.generate_pptx.generate_pptx"]
            for lim in grp
        ]
        pdf_limits = [
            (str(lim.limit), lim.key_func)
            for grp in limiter.limit_manager._decorated_limits["app.routes.generation.generate_pdf.generate_pdf"]
            for lim in grp
        ]

    assert ("10 per 1 hour", _get_rate_limit_key) in pptx_limits
    assert ("10 per 1 hour", _get_rate_limit_key) in pdf_limits

    with app.test_request_context("/", environ_base={"REMOTE_ADDR": "203.0.113.5"}):
        assert _get_rate_limit_key() == "ip:203.0.113.5"

    with app.test_request_context("/", environ_base={"REMOTE_ADDR": "203.0.113.5"}):
        from flask import session
        session["user_id"] = 42
        assert _get_rate_limit_key() == "user:42"
