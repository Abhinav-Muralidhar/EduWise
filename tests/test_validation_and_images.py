import io
import json
import logging
import os
from unittest.mock import MagicMock, patch

from PIL import Image as PilImage
from pptx import Presentation
from pptx.util import Inches
from reportlab.lib.pagesizes import letter
from reportlab.lib.units import inch
from reportlab.platypus import Image as RlImage, SimpleDocTemplate

from app.models.resource import Resource
from app.services import gemini, image_search, pdf_builder, pptx_builder


def test_quiz_rejects_malformed_shapes_and_drops_bad_items(app, auth_client, caplog):
    caplog.set_level(logging.WARNING)

    malformed_payloads = [
        '{"questions": [{"question": "Q", "options": ["A", "B", "C", "D"], "answer_index": 0}]}',
        '["string one", "string two"]',
        '[{"foo": "bar"}]',
        json.dumps([
            {"question": "Bad empty option", "options": ["A", " ", "C", "D"], "answer_index": 0},
            {"question": "Bad non-str option", "options": ["A", 2, "C", "D"], "answer_index": 0},
            {"question": "Bad bool index", "options": ["A", "B", "C", "D"], "answer_index": True},
            {"question": "Bad out of range", "options": ["A", "B", "C", "D"], "answer_index": 4},
        ]),
    ]

    for payload in malformed_payloads:
        with patch("app.services.gemini._call_gemini", return_value=payload):
            resp = auth_client.post("/generate_quiz", data={"topic": "Cells"})
            assert resp.status_code == 302
            assert "/dashboard" in resp.headers["Location"]

    with app.app_context():
        assert Resource.query.filter_by(resource_type="quiz").count() == 0

    caplog.clear()
    mixed_payload = json.dumps([
        {"question": "Broken item"},
        {"question": "Bad option", "options": ["One", ""], "answer_index": 0},
        {
            "question": "Powerhouse of the cell?",
            "options": ["Nucleus", "Ribosome", "Mitochondria", "Golgi"],
            "answer_index": "2",
        },
    ])
    with patch("app.services.gemini._call_gemini", return_value=mixed_payload):
        resp_ok = auth_client.post("/generate_quiz", data={"topic": "Cell Biology"})
        assert resp_ok.status_code == 200
        assert b"Powerhouse of the cell?" in resp_ok.data

    assert "Dropped 2 invalid Gemini quiz item(s); keeping 1" in caplog.text

    resp_submit = auth_client.post("/submit_quiz", data={"question_0": "2"})
    assert resp_submit.status_code == 200
    assert b"[1 / 1]" in resp_submit.data
    assert b"1/1 COMPLETED" in resp_submit.data


def test_quiz_correct_index_string_normalized_to_int(auth_client):
    payload = json.dumps([
        {
            "question": "Which organelle synthesizes ATP?",
            "options": ["Nucleus", "Ribosome", "Mitochondria", "Lysosome"],
            "correct_index": "2",
        }
    ])
    with patch("app.services.gemini._call_gemini", return_value=payload):
        resp = auth_client.post("/generate_quiz", data={"topic": "Organelles"})
        assert resp.status_code == 200

    resp_right = auth_client.post("/submit_quiz", data={"question_0": "2"})
    assert resp_right.status_code == 200
    assert b"[1 / 1]" in resp_right.data
    assert b"1/1 COMPLETED" in resp_right.data

    resp_wrong = auth_client.post("/submit_quiz", data={"question_0": "0"})
    assert resp_wrong.status_code == 200
    assert b"[0 / 1]" in resp_wrong.data
    assert b"0/1 COMPLETED" in resp_wrong.data


def test_flashcards_rejects_malformed_shapes_and_drops_bad_items(app, auth_client, caplog):
    caplog.set_level(logging.WARNING)

    malformed_payloads = [
        '{"cards": [{"question": "Q", "answer": "A"}]}',
        '["card one", "card two"]',
        '[{"foo": "bar"}]',
        json.dumps([
            {"question": "Missing answer"},
            {"question": "Blank answer", "answer": "   "},
        ]),
    ]

    for payload in malformed_payloads:
        with patch("app.services.gemini._call_gemini", return_value=payload):
            resp = auth_client.post("/generate_flashcards", data={"topic_or_text": "Cells"})
            assert resp.status_code == 302
            assert "/dashboard" in resp.headers["Location"]

    with app.app_context():
        assert Resource.query.filter_by(resource_type="flashcard").count() == 0

    caplog.clear()
    mixed_payload = json.dumps([
        {"question": "Missing answer"},
        {"question": "What is ATP?", "answer": "Cellular energy currency"},
    ])
    with patch("app.services.gemini._call_gemini", return_value=mixed_payload):
        resp_ok = auth_client.post("/generate_flashcards", data={"topic_or_text": "Metabolism"})
        assert resp_ok.status_code == 200
        assert b"What is ATP?" in resp_ok.data

    assert "Dropped 1 invalid Gemini flashcards item(s); keeping 1" in caplog.text


def _mock_image_response(raw_bytes, content_type):
    resp = MagicMock()
    resp.headers = {"content-type": content_type}
    resp.iter_content.return_value = [raw_bytes[i:i + 512] for i in range(0, len(raw_bytes), 512)]
    resp.raise_for_status.return_value = None
    return resp


def test_download_image_converts_webp_for_pptx_and_pdf(app):
    buf = io.BytesIO()
    PilImage.new("RGBA", (24, 24), color=(10, 120, 220, 255)).save(buf, format="WEBP")
    webp_bytes = buf.getvalue()

    path = None
    try:
        with app.app_context():
            with patch("app.services.image_search.requests.get", return_value=_mock_image_response(webp_bytes, "image/webp")):
                path = image_search.download_image_to_tempfile("https://example.com/diagram.webp")

        assert path is not None
        assert path.endswith(".png")

        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        pic = slide.shapes.add_picture(path, Inches(1), Inches(1), width=Inches(1), height=Inches(1))
        assert pic.image.ext == "png"

        pdf_out = io.BytesIO()
        doc = SimpleDocTemplate(pdf_out, pagesize=letter)
        doc.build([RlImage(path, width=1 * inch, height=1 * inch, kind="proportional")])
        assert pdf_out.getvalue().startswith(b"%PDF")
    finally:
        if path and os.path.exists(path):
            os.remove(path)


def test_download_image_catches_truncated_file_and_callers_handle_none(app):
    buf = io.BytesIO()
    PilImage.new("RGB", (64, 64), color=(180, 50, 90)).save(buf, format="PNG")
    truncated_png = buf.getvalue()[:len(buf.getvalue()) // 2]

    with app.app_context():
        with patch("app.services.image_search.requests.get", return_value=_mock_image_response(truncated_png, "image/png")):
            path = image_search.download_image_to_tempfile("https://example.com/broken.png")
            assert path is None

        slides_data = [
            {
                "slide_type": "content",
                "title": "Visual Slide",
                "layout_style": "split_image",
                "points": ["Concept A: Description", "Concept B: Description"],
                "image_query": "cell diagram",
            }
        ]
        theme_data = {
            "font-title": "Roboto",
            "font-body": "Roboto",
            "font-color-title": "#000000",
            "font-color-body": "#333333",
            "bg-color": "#FFFFFF",
            "accent-color": "#007BFF",
        }
        customization = {"topic": "Biology", "image_strategy": "all_slides"}

        with patch("app.services.pptx_builder.get_image_urls_for_topic_google", return_value=["https://example.com/broken.png"]), \
             patch("app.services.pdf_builder.get_image_urls_for_topic_google", return_value=["https://example.com/broken.png"]), \
             patch("app.services.image_search.requests.get", return_value=_mock_image_response(truncated_png, "image/png")):
            pptx_io = pptx_builder.create_pptx_file(slides_data, theme_data, customization)
            assert pptx_io.getvalue()[:2] == b"PK"
            assert "image_url" not in slides_data[0]

            pdf_io = pdf_builder.create_pdf_reportlab(
                "Biology",
                "## Cell Structure\n\n[IMAGE: cell diagram]\n\nCells are fundamental units of life.",
                theme_data,
                customization,
            )
            assert pdf_io.getvalue().startswith(b"%PDF")


def test_download_image_enforces_byte_and_pixel_limits(app, monkeypatch):
    buf = io.BytesIO()
    PilImage.new("RGB", (20, 20), color=(40, 140, 200)).save(buf, format="PNG")
    png_bytes = buf.getvalue()

    # 1. Byte limit: stop reading as soon as chunk sum exceeds MAX_IMAGE_BYTES
    consumed = []

    def chunk_gen():
        for chunk in (b"x" * 60, b"y" * 60, b"z" * 60):
            consumed.append(chunk)
            yield chunk

    resp_big = MagicMock()
    resp_big.headers = {"content-type": "image/png"}
    resp_big.iter_content.return_value = chunk_gen()
    resp_big.raise_for_status.return_value = None

    monkeypatch.setattr(image_search, "MAX_IMAGE_BYTES", 100)
    with app.app_context():
        with patch("app.services.image_search.requests.get", return_value=resp_big):
            assert image_search.download_image_to_tempfile("https://example.com/huge.png") is None
    assert len(consumed) == 2

    # 2. Pixel limit: reject width * height > MAX_IMAGE_PIXELS before load()
    monkeypatch.setattr(image_search, "MAX_IMAGE_BYTES", 1024 * 1024)
    monkeypatch.setattr(image_search, "MAX_IMAGE_PIXELS", 100)  # 20x20 = 400 > 100
    with app.app_context():
        with patch("app.services.image_search.requests.get", return_value=_mock_image_response(png_bytes, "image/png")), \
             patch.object(PilImage.Image, "load", side_effect=AssertionError("load() should not be called")) as mock_load:
            assert image_search.download_image_to_tempfile("https://example.com/wide.png") is None
            mock_load.assert_not_called()
