import time
from flask import Blueprint, render_template, request, redirect, url_for, flash, make_response, send_file, session, jsonify, current_app
from werkzeug.utils import secure_filename
from flask_limiter.util import get_remote_address
from app.utils.decorators import login_required
from app.utils.resource_helper import save_resource_to_db
from app.services import gemini, pptx_builder, pdf_builder, embeddings
from app.services.retrieval import get_relevant_chunks
from app.utils.telemetry import (
    build_telemetry_payload,
    resolve_sources_display,
    reset_telemetry_metrics,
    set_source_requested,
    get_retrieval_failed,
)
from app.extensions import limiter

generation_bp = Blueprint('generation', __name__)


@generation_bp.before_request
def _reset_request_telemetry():
    reset_telemetry_metrics()


def _get_rate_limit_key():
    """Key logged-in users by user_id, and guests by client IP (reverse-proxy safe)."""
    user_id = session.get('user_id')
    if user_id:
        return f"user:{user_id}"
    return f"ip:{get_remote_address()}"


def _get_generation_limit():
    """Stricter 5/hour rate limit for guests, 20/hour for authenticated users."""
    if session.get('user_id'):
        return "20 per hour"
    return "5 per hour"


def _is_fetch_request():
    return request.headers.get('X-Requested-With') == 'XMLHttpRequest'


def _generation_error(message, status_code=503):
    if _is_fetch_request():
        return jsonify({"success": False, "message": message}), status_code
    flash(message, "danger")
    if session.get('user_id'):
        return redirect(url_for('dashboard.index'))
    return redirect(url_for('dashboard.home'))


def _validate_non_empty_text(value, field_name):
    cleaned = (value or '').strip()
    if not cleaned:
        flash(f"{field_name} is required.", "danger")
        return None
    return cleaned


def _get_rag_context_and_sources(user_id, query_text, knowledge_source_id=None):
    if not user_id or not knowledge_source_id:
        return None, [], [], 0.0

    set_source_requested(True)
    
    try:
        source_id = int(knowledge_source_id) if str(knowledge_source_id).isdigit() else None
    except Exception:
        source_id = None
        
    t_retrieval_start = time.perf_counter()
    chunks = get_relevant_chunks(user_id=user_id, query=query_text, source_id=source_id, k=5)
    retrieval_ms = (time.perf_counter() - t_retrieval_start) * 1000.0
    if not chunks:
        return None, [], [], retrieval_ms
        
    rag_context = "\n\n---\n\n".join(
        f"[Source Document: {c['source_title']} (Passage {c['chunk_index'] + 1})]\n{c['content']}"
        for c in chunks
    )
    source_titles = list({c['source_title'] for c in chunks})
    return rag_context, source_titles, chunks, retrieval_ms

@generation_bp.route('/generate', methods=['POST'])
@limiter.limit("10 per hour", key_func=_get_rate_limit_key)
@login_required
def generate_pptx():
    t_route_start = time.perf_counter()
    try:
        raw_count = int(request.form.get('slide_count', 5))
        slide_count = max(3, min(raw_count, 10))
    except ValueError:
        slide_count = 5

    customization = {
        'resource_type': 'pptx',
        'topic': request.form.get('topic', 'Untitled'),
        'subtopics': request.form.get('subtopics', ''),
        'context': request.form.get('context', ''),
        'image_strategy': request.form.get('image_strategy', 'all_slides'),
        'intro_slide': request.form.get('intro_slide', 'false'),
        'thanks_slide': request.form.get('thanks_slide', 'false'),
        'theme_base': request.form.get('theme_base', 'ai_choice'),
        'font_style': request.form.get('font_style', 'ai_choice'),
        'bg_color': request.form.get('bg_color', '#FFFFFF'),
        'font_color': request.form.get('font_color', '#333333'),
        'accent_color': request.form.get('accent_color', '#007BFF'),
        'extra_instructions': request.form.get('extra_instructions', ''),
        'slide_count': str(slide_count),
        'visual_instructions': request.form.get('visual_instructions', '')
    }
    topic = _validate_non_empty_text(customization['topic'], "Topic")
    if topic is None:
        return redirect(url_for('dashboard.index'))
    customization['topic'] = topic

    try:
        user_id = session.get('user_id')
        ks_id = request.form.get('knowledge_source_id')
        rag_context, _, chunks, retrieval_ms = _get_rag_context_and_sources(user_id, topic, ks_id)

        t_theme_start = time.perf_counter()
        theme_data = gemini.get_dynamic_theme(topic, customization)
        theme_ms = (time.perf_counter() - t_theme_start) * 1000.0
        if not theme_data:
            theme_data = {
                'font-title': 'Roboto', 'font-body': 'Roboto',
                'font-color-title': '#000000', 'font-color-body': '#333333',
                'bg-color': '#FFFFFF', 'accent-color': '#007BFF'
            }

        t_gen_start = time.perf_counter()
        slides_data = gemini.generate_slide_content(topic, customization, theme_data, rag_context=rag_context)
        generation_ms = (time.perf_counter() - t_gen_start) * 1000.0

        if not slides_data:
            return _generation_error("We couldn't generate slides right now. Please try again in a moment.")

        telemetry = None
        try:
            total_ms = (time.perf_counter() - t_route_start) * 1000.0
            telemetry = build_telemetry_payload(
                retrieval_ms=retrieval_ms,
                generation_ms=generation_ms,
                total_ms=total_ms,
                generation_model=gemini.GENERATION_MODEL_NAME,
                embedding_model=embeddings.get_last_embedding_model(),
                usage_metadata=gemini.get_last_usage_metadata(),
                chunks=chunks if rag_context else [],
                grounded=bool(rag_context and chunks),
                theme_ms=theme_ms
            )
        except Exception as te:
            current_app.logger.warning("Telemetry collection error in PPTX: %s", te)
        
        file_bytes = pptx_builder.create_pptx_file(slides_data, theme_data, customization)
        resource = save_resource_to_db(
            topic, 'pptx', file_bytes.getvalue(),
            content={'slides': slides_data, 'theme': theme_data, 'customization': customization},
            telemetry=telemetry
        )
        file_bytes.seek(0)
        
        filename = f"{secure_filename(topic)}.pptx"
        response = make_response(send_file(
            file_bytes, 
            as_attachment=True, 
            download_name=filename, 
            mimetype='application/vnd.openxmlformats-officedocument.presentationml.presentation'
        ))
        response.set_cookie('fileDownload', 'true', max_age=20, samesite='Lax')
        if resource:
            import urllib.parse, json
            resource_data = {
                'id': resource.id,
                'topic': resource.topic,
                'type': resource.resource_type,
                'date': resource.created_at.strftime('%b %d, %Y'),
                'message': "PPTX generated and saved to your dashboard!"
            }
            response.set_cookie('resourceUpdate', urllib.parse.quote(json.dumps(resource_data)), max_age=20, samesite='Lax')
            if _is_fetch_request():
                response.headers['X-Resource-Id'] = str(resource.id)
                response.headers['X-Resource-Topic'] = urllib.parse.quote(resource.topic)
                response.headers['X-Resource-Type'] = resource.resource_type
                response.headers['X-Resource-Date'] = urllib.parse.quote(resource.created_at.strftime('%b %d, %Y'))
                response.headers['X-Resource-Message'] = urllib.parse.quote(resource_data['message'])
        return response
    except Exception:
        current_app.logger.exception("PPTX generation failed for topic '%s'.", topic)
        return _generation_error("We couldn't generate slides right now. Please try again in a moment.")

@generation_bp.route('/generate_pdf', methods=['POST'])
@limiter.limit("10 per hour", key_func=_get_rate_limit_key)
@login_required
def generate_pdf():
    t_route_start = time.perf_counter()
    try:
        raw_pages = int(request.form.get('page_count', 5))
        page_count = max(2, min(raw_pages, 15))
    except ValueError:
        page_count = 5

    customization = {
        'resource_type': 'pdf',
        'topic': request.form.get('topic', 'Untitled'),
        'subtopics': request.form.get('subtopics', ''),
        'context': request.form.get('context', ''),
        'image_strategy': request.form.get('image_strategy', 'all_slides'),
        'intro_slide': request.form.get('intro_slide', 'false'),
        'thanks_slide': request.form.get('thanks_slide', 'false'),
        'theme_base': request.form.get('theme_base', 'ai_choice'),
        'font_style': request.form.get('font_style', 'ai_choice'),
        'bg_color': '#FFFFFF',
        'font_color': request.form.get('font_color', '#333333'),
        'accent_color': request.form.get('accent_color', '#007BFF'),
        'extra_instructions': request.form.get('extra_instructions', ''),
        'page_count': str(page_count)
    }
    topic = _validate_non_empty_text(customization['topic'], "Topic")
    if topic is None:
        return redirect(url_for('dashboard.index'))
    customization['topic'] = topic

    try:
        user_id = session.get('user_id')
        ks_id = request.form.get('knowledge_source_id')
        rag_context, _, chunks, retrieval_ms = _get_rag_context_and_sources(user_id, topic, ks_id)

        t_theme_start = time.perf_counter()
        theme_data = gemini.get_dynamic_theme(topic, customization)
        theme_ms = (time.perf_counter() - t_theme_start) * 1000.0
        if not theme_data:
            theme_data = {
                'font-title': 'Roboto', 'font-body': 'Roboto',
                'font-color-title': customization['accent_color'], 
                'font-color-body': customization['font_color'],
                'bg-color': '#FFFFFF', 'accent-color': customization['accent_color']
            }

        t_gen_start = time.perf_counter()
        content = gemini.generate_detailed_content(topic, customization, theme_data, rag_context=rag_context)
        generation_ms = (time.perf_counter() - t_gen_start) * 1000.0

        if not content:
            return _generation_error("We couldn't generate notes right now. Please try again in a moment.")

        telemetry = None
        try:
            total_ms = (time.perf_counter() - t_route_start) * 1000.0
            telemetry = build_telemetry_payload(
                retrieval_ms=retrieval_ms,
                generation_ms=generation_ms,
                total_ms=total_ms,
                generation_model=gemini.GENERATION_MODEL_NAME,
                embedding_model=embeddings.get_last_embedding_model(),
                usage_metadata=gemini.get_last_usage_metadata(),
                chunks=chunks if rag_context else [],
                grounded=bool(rag_context and chunks),
                theme_ms=theme_ms
            )
        except Exception as te:
            current_app.logger.warning("Telemetry collection error in PDF: %s", te)
            
        file_bytes = pdf_builder.create_pdf_reportlab(topic, content, theme_data, customization)
        resource = save_resource_to_db(
            topic, 'pdf', file_bytes.getvalue(),
            content={'markdown': content, 'theme': theme_data, 'customization': customization},
            telemetry=telemetry
        )
        file_bytes.seek(0)
        
        filename = f"{secure_filename(topic)}.pdf"
        response = make_response(send_file(
            file_bytes, 
            as_attachment=True, 
            download_name=filename, 
            mimetype='application/pdf'
        ))
        response.set_cookie('fileDownload', 'true', max_age=20, samesite='Lax')
        if resource:
            import urllib.parse, json
            resource_data = {
                'id': resource.id,
                'topic': resource.topic,
                'type': resource.resource_type,
                'date': resource.created_at.strftime('%b %d, %Y'),
                'message': "PDF generated and saved to your dashboard!"
            }
            response.set_cookie('resourceUpdate', urllib.parse.quote(json.dumps(resource_data)), max_age=20, samesite='Lax')
            if _is_fetch_request():
                response.headers['X-Resource-Id'] = str(resource.id)
                response.headers['X-Resource-Topic'] = urllib.parse.quote(resource.topic)
                response.headers['X-Resource-Type'] = resource.resource_type
                response.headers['X-Resource-Date'] = urllib.parse.quote(resource.created_at.strftime('%b %d, %Y'))
                response.headers['X-Resource-Message'] = urllib.parse.quote(resource_data['message'])
        return response
    except Exception:
        current_app.logger.exception("PDF generation failed for topic '%s'.", topic)
        return _generation_error("We couldn't generate notes right now. Please try again in a moment.")

@generation_bp.route('/present', methods=['POST'])
@limiter.limit(_get_generation_limit, key_func=_get_rate_limit_key)
def present():
    t_route_start = time.perf_counter()
    user_id = session.get('user_id')
    ks_id = request.form.get('knowledge_source_id')

    if not user_id and ks_id:
        flash("Sign up to use your own documents with AI.", "warning")
        return redirect(url_for('auth.signup'))

    topic = _validate_non_empty_text(request.form.get('topic'), "Topic")
    if topic is None:
        return redirect(url_for('dashboard.index') if user_id else url_for('dashboard.home'))
    
    rag_context, sources, chunks, retrieval_ms = _get_rag_context_and_sources(user_id, topic, ks_id)

    t_gen_start = time.perf_counter()
    explanation = gemini.generate_explanation(topic, rag_context=rag_context)
    generation_ms = (time.perf_counter() - t_gen_start) * 1000.0

    if not explanation:
        flash("We couldn't generate an explanation right now. Please try again in a moment.", "danger")
        return redirect(url_for('dashboard.index') if user_id else url_for('dashboard.home'))
    explanation = gemini.clean_generated_text(explanation)
    if not explanation:
        flash("We couldn't generate an explanation right now. Please try again in a moment.", "danger")
        return redirect(url_for('dashboard.index') if user_id else url_for('dashboard.home'))

    telemetry = None
    try:
        total_ms = (time.perf_counter() - t_route_start) * 1000.0
        telemetry = build_telemetry_payload(
            retrieval_ms=retrieval_ms,
            generation_ms=generation_ms,
            total_ms=total_ms,
            generation_model=gemini.GENERATION_MODEL_NAME,
            embedding_model=embeddings.get_last_embedding_model(),
            usage_metadata=gemini.get_last_usage_metadata(),
            chunks=chunks if rag_context else [],
            grounded=bool(rag_context and chunks)
        )
    except Exception as te:
        current_app.logger.warning("Telemetry collection error in explain: %s", te)

    if user_id:
        explanation_payload = {
            'explanation': explanation,
            'sources': sources,
        }
        save_resource_to_db(topic, 'explanation', file_data=None, content=explanation_payload, telemetry=telemetry)

    sources_ctx = resolve_sources_display(telemetry, user_id)
    if get_retrieval_failed():
        flash("We couldn't search your notes right now, so this answer uses general knowledge.", "warning")
    flash("Explanation generated successfully!", "success")
    return render_template('explain.html', explanation=explanation, topic=topic, sources=sources, **sources_ctx)

@generation_bp.route('/generate_quiz', methods=['POST'])
@limiter.limit(_get_generation_limit, key_func=_get_rate_limit_key)
def generate_quiz():
    t_route_start = time.perf_counter()
    user_id = session.get('user_id')
    ks_id = request.form.get('knowledge_source_id')

    if not user_id and ks_id:
        flash("Sign up to use your own documents with AI.", "warning")
        return redirect(url_for('auth.signup'))

    topic = _validate_non_empty_text(
        request.form.get('topic') or request.form.get('topic_manual'),
        "Topic"
    )
    if topic is None:
        return redirect(url_for('dashboard.index') if user_id else url_for('dashboard.home'))
        
    rag_context = None
    sources = []
    chunks = []
    retrieval_ms = 0.0

    # If Knowledge Source is selected, retrieve relevant chunks for the topic
    if ks_id:
        rag_context, sources, chunks, retrieval_ms = _get_rag_context_and_sources(user_id, topic, ks_id)

    # Generate quiz questions (grounded if rag_context present)
    session.pop('questions', None)
    t_gen_start = time.perf_counter()
    questions = gemini.generate_quiz_content(topic, rag_context=rag_context)
    generation_ms = (time.perf_counter() - t_gen_start) * 1000.0
    
    if not questions:
        flash("We couldn't generate a quiz right now. Please try again in a moment.", "warning")
        return redirect(url_for('dashboard.index') if user_id else url_for('dashboard.home'))

    telemetry = None
    try:
        total_ms = (time.perf_counter() - t_route_start) * 1000.0
        telemetry = build_telemetry_payload(
            retrieval_ms=retrieval_ms,
            generation_ms=generation_ms,
            total_ms=total_ms,
            generation_model=gemini.GENERATION_MODEL_NAME,
            embedding_model=embeddings.get_last_embedding_model(),
            usage_metadata=gemini.get_last_usage_metadata(),
            chunks=chunks if rag_context else [],
            grounded=bool(rag_context and chunks)
        )
    except Exception as te:
        current_app.logger.warning("Telemetry collection error in quiz: %s", te)
        
    # Add ID for form handling
    for i, q in enumerate(questions):
        q['id'] = i
        q['correct_index'] = q.get('correct_index', q.get('answer_index'))
        
    session['questions'] = questions
    quiz_topic = f"Quiz: {topic}"
    if user_id:
        quiz_payload = {
            'questions': questions,
            'sources': sources
        }
        save_resource_to_db(quiz_topic, 'quiz', file_data=None, content=quiz_payload, telemetry=telemetry)
    
    sources_ctx = resolve_sources_display(telemetry, user_id)
    if get_retrieval_failed():
        flash("We couldn't search your notes right now, so this answer uses general knowledge.", "warning")
    flash("Quiz generated successfully!", "success")
    return render_template('quiz.html', questions=questions, topic=quiz_topic, sources=sources, **sources_ctx)

@generation_bp.route('/submit_quiz', methods=['POST'])
def submit_quiz():
    questions = session.get('questions', [])
    if not questions:
        flash("Quiz session expired or not found.", "warning")
        return redirect(url_for('dashboard.index') if session.get('user_id') else url_for('dashboard.home'))
    
    score = 0
    user_answers = {}
    
    for q in questions:
        user_answer_str = request.form.get(f'question_{q["id"]}')
        user_answer_idx = -1
        
        if user_answer_str is not None:
            try:
                user_answer_idx = int(user_answer_str)
                user_answers[q['id']] = user_answer_idx
                correct_idx = q.get('correct_index', q.get('answer_index'))
                if user_answer_idx == correct_idx:
                    score += 1
            except ValueError:
                user_answers[q['id']] = -1
        else:
            user_answers[q['id']] = -1
            
    return render_template('result.html', questions=questions, user_answers=user_answers, score=score)

@generation_bp.route('/generate_flashcards', methods=['POST'])
@limiter.limit(_get_generation_limit, key_func=_get_rate_limit_key)
def generate_flashcards():
    t_route_start = time.perf_counter()
    user_id = session.get('user_id')
    ks_id = request.form.get('knowledge_source_id')

    if not user_id and ks_id:
        flash("Sign up to use your own documents with AI.", "warning")
        return redirect(url_for('auth.signup'))

    topic_or_text = _validate_non_empty_text(
        request.form.get('topic_or_text', request.form.get('topic', '')),
        "Topic or text"
    )
    if topic_or_text is None:
        return redirect(url_for('dashboard.index') if user_id else url_for('dashboard.home'))
        
    rag_context, sources, chunks, retrieval_ms = _get_rag_context_and_sources(user_id, topic_or_text, ks_id)

    t_gen_start = time.perf_counter()
    flashcards_data = gemini.generate_flashcards(topic_or_text, rag_context=rag_context)
    generation_ms = (time.perf_counter() - t_gen_start) * 1000.0
    
    if not flashcards_data:
        flash("We couldn't generate flashcards right now. Please try again in a moment.", "danger")
        return redirect(url_for('dashboard.index') if user_id else url_for('dashboard.home'))

    telemetry = None
    try:
        total_ms = (time.perf_counter() - t_route_start) * 1000.0
        telemetry = build_telemetry_payload(
            retrieval_ms=retrieval_ms,
            generation_ms=generation_ms,
            total_ms=total_ms,
            generation_model=gemini.GENERATION_MODEL_NAME,
            embedding_model=embeddings.get_last_embedding_model(),
            usage_metadata=gemini.get_last_usage_metadata(),
            chunks=chunks if rag_context else [],
            grounded=bool(rag_context and chunks)
        )
    except Exception as te:
        current_app.logger.warning("Telemetry collection error in flashcards: %s", te)
        
    topic = f"Flashcards on: {topic_or_text[:50]}..."
    if user_id:
        cards_payload = {
            'flashcards': flashcards_data,
            'sources': sources
        }
        save_resource_to_db(topic, 'flashcard', file_data=None, content=cards_payload, telemetry=telemetry)
    
    sources_ctx = resolve_sources_display(telemetry, user_id)
    if get_retrieval_failed():
        flash("We couldn't search your notes right now, so this answer uses general knowledge.", "warning")
    flash("Flashcards generated successfully!", "success")
    return render_template('flashcards.html', flashcards=flashcards_data, sources=sources, **sources_ctx)

@generation_bp.route('/summarize_text', methods=['POST'])
@limiter.limit(_get_generation_limit, key_func=_get_rate_limit_key)
def summarize_text():
    t_route_start = time.perf_counter()
    user_id = session.get('user_id')
    ks_id = request.form.get('knowledge_source_id')

    if not user_id and ks_id:
        flash("Sign up to use your own documents with AI.", "warning")
        return redirect(url_for('auth.signup'))

    text_to_summarize = _validate_non_empty_text(request.form.get('text', ''), "Text")
    if text_to_summarize is None:
        return redirect(url_for('dashboard.index') if user_id else url_for('dashboard.home'))
        
    rag_context, sources, chunks, retrieval_ms = _get_rag_context_and_sources(user_id, text_to_summarize, ks_id)

    t_gen_start = time.perf_counter()
    summary = gemini.generate_summary(text_to_summarize, rag_context=rag_context)
    generation_ms = (time.perf_counter() - t_gen_start) * 1000.0
    
    if not summary:
        flash("We couldn't generate a summary right now. Please try again in a moment.", "danger")
        return redirect(url_for('dashboard.index') if user_id else url_for('dashboard.home'))
    summary = gemini.clean_generated_text(summary)
    if not summary:
        flash("We couldn't generate a summary right now. Please try again in a moment.", "danger")
        return redirect(url_for('dashboard.index') if user_id else url_for('dashboard.home'))

    telemetry = None
    try:
        total_ms = (time.perf_counter() - t_route_start) * 1000.0
        telemetry = build_telemetry_payload(
            retrieval_ms=retrieval_ms,
            generation_ms=generation_ms,
            total_ms=total_ms,
            generation_model=gemini.GENERATION_MODEL_NAME,
            embedding_model=embeddings.get_last_embedding_model(),
            usage_metadata=gemini.get_last_usage_metadata(),
            chunks=chunks if rag_context else [],
            grounded=bool(rag_context and chunks)
        )
    except Exception as te:
        current_app.logger.warning("Telemetry collection error in summarize: %s", te)

    sources_ctx = resolve_sources_display(telemetry, user_id)
    if get_retrieval_failed():
        flash("We couldn't search your notes right now, so this answer uses general knowledge.", "warning")
    flash("Summary generated successfully!", "success")
    return render_template('summary.html', summary_text=summary, sources=sources, **sources_ctx)
