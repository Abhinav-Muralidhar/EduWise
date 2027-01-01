import json
import logging
from unittest.mock import patch

import fitz
from pptx import Presentation

from app.models.resource import Resource
from app.services import gemini, pdf_builder, pptx_builder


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


def test_pdf_grounding_label_heading_keep_together_and_silent_image_drop(app):
    theme_data = {
        "font-title": "Roboto",
        "font-body": "Roboto",
        "font-color-title": "#000000",
        "font-color-body": "#333333",
        "bg-color": "#FFFFFF",
        "accent-color": "#007BFF",
    }

    with app.app_context():
        # 1. Ungrounded PDF shows "General AI knowledge" and drops leftover [IMAGE: ...] tags silently
        pdf_ungrounded = pdf_builder.create_pdf_reportlab(
            "Microbiology",
            "## Cell Structure\n\n[IMAGE: bacterial cell]\n\nCells are fundamental units of life.",
            theme_data,
            {"intro_slide": "true", "grounded": False},
        )
        doc_ungrounded = fitz.open(stream=pdf_ungrounded.getvalue(), filetype="pdf")
        cover_text = doc_ungrounded[0].get_text()
        all_text_ungrounded = "\n".join(page.get_text() for page in doc_ungrounded)
        assert "General AI knowledge" in cover_text
        assert "Grounded in your documents" not in cover_text
        assert "Course Syllabus" not in cover_text
        assert "[IMAGE:" not in all_text_ungrounded
        assert doc_ungrounded.get_page_images(1) == []
        doc_ungrounded.close()

        # 2. Grounded PDF shows "Grounded in your documents" and keeps section headings with first paragraph
        filler_paras = "\n".join(f"Paragraph line {i}: microbes organize into structured communities." for i in range(24))
        markdown_doc = (
            "## First Section\n\n"
            f"{filler_paras}\n\n"
            "## Second Section\n\n"
            "First paragraph under second section stays attached across pages with extra explanation so it takes two lines of vertical height."
        )
        pdf_grounded = pdf_builder.create_pdf_reportlab(
            "Microbiology",
            markdown_doc,
            theme_data,
            {"intro_slide": "true", "grounded": True},
        )
        doc_grounded = fitz.open(stream=pdf_grounded.getvalue(), filetype="pdf")
        assert "Grounded in your documents" in doc_grounded[0].get_text()

        sec_pages = [idx for idx, p in enumerate(doc_grounded) if "Second Section" in p.get_text()]
        assert len(sec_pages) == 1
        assert "First paragraph under second section" in doc_grounded[sec_pages[0]].get_text()
        doc_grounded.close()

        # 3. PPTX generation succeeds cleanly without split_image or image lookup
        slides_data = [{
            "slide_type": "content",
            "title": "Biofilms",
            "points": ["Matrix: Extracellular polymeric substance", "Adhesion: Surface attachment mechanism"],
        }]
        pptx_io = pptx_builder.create_pptx_file(slides_data, theme_data, {"topic": "Microbiology"})
        assert pptx_io.getvalue()[:2] == b"PK"
        prs = Presentation(pptx_io)
        assert len(prs.slides) == 1
