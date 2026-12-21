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
