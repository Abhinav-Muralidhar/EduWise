from flask import Blueprint, render_template, session, redirect, url_for, send_from_directory, current_app, request, jsonify
from app.models.resource import Resource
from app.models.knowledge_source import KnowledgeSource
from app.utils.decorators import login_required
from app.extensions import db
import os
import requests as req
from flask import Response, flash
import re

dashboard_bp = Blueprint('dashboard', __name__)

@dashboard_bp.route('/')
def home():
    if 'user_id' in session:
        return redirect(url_for('dashboard.index'))
    return render_template('index.html')

@dashboard_bp.route('/dashboard')
@login_required
def index():
    user_id = session['user_id']
    
    search_query = ''
    showing_favorites = False
    
    # Client-side JS handles filtering, fetch visible entries
    resources = Resource.visible_for_user(user_id).order_by(Resource.created_at.desc()).all()
    knowledge_sources = KnowledgeSource.query.filter_by(user_id=user_id).order_by(KnowledgeSource.created_at.desc()).all()
    
    # Filter by resource type for tabs
    pptx_files = [r for r in resources if r.resource_type == 'pptx']
    pdf_files = [r for r in resources if r.resource_type == 'pdf']
    quizzes = [r for r in resources if r.resource_type == 'quiz']
    flashcards = [r for r in resources if r.resource_type == 'flashcard']
    
    return render_template('dashboard.html', 
                         resources=resources,
                         knowledge_sources=knowledge_sources,
                         pptx_files=pptx_files,
                         pdf_files=pdf_files,
                         quizzes=quizzes,
                         flashcards=flashcards,
                         search_query=search_query,
                         showing_favorites=showing_favorites)

@dashboard_bp.route('/download/<int:resource_id>')
@login_required
def download(resource_id):
    resource = Resource.query.get_or_404(resource_id)
    if resource.user_id != session['user_id']:
        return "Unauthorized", 403
    
    # No file for quiz/flashcard/explanation/summary
    ext_map = {
        'pptx': ('pptx', 'application/vnd.openxmlformats-officedocument.presentationml.presentation'),
        'pdf': ('pdf', 'application/pdf'),
    }
    
    if resource.resource_type not in ext_map or not resource.file_url:
        flash("This resource has no downloadable file.", "info")
        return redirect(url_for('dashboard.index'))
    
    ext, mimetype = ext_map[resource.resource_type]
    
    # Always use topic as filename
    safe_name = re.sub(r'[^a-zA-Z0-9_-]', '_', resource.topic)[:50]
    download_name = f"{safe_name}.{ext}"
    
    is_preview = (request.args.get('preview') == '1')
    disposition = f'inline; filename="{download_name}"' if is_preview else f'attachment; filename="{download_name}"'
    
    try:
        response = req.get(resource.file_url, timeout=30)
        response.raise_for_status()
        return Response(
            response.content,
            mimetype=mimetype,
            headers={
                'Content-Disposition': disposition
            }
        )
    except Exception as e:
        current_app.logger.exception("Download failed for resource: %s", e)
        flash("Download failed. Please try again in a moment.", "danger")
        return redirect(url_for('dashboard.index'))

@dashboard_bp.route('/api/resource/<int:resource_id>/preview')
@login_required
def resource_preview(resource_id):
    """API endpoint providing structured slide/document preview data."""
    import json
    from app.utils.telemetry import resolve_sources_display
    resource = Resource.query.filter_by(id=resource_id, user_id=session['user_id']).first_or_404()
    
    content_data = {}
    if resource.content_json:
        try:
            content_data = json.loads(resource.content_json)
        except Exception:
            content_data = {}

    sources_ctx = resolve_sources_display(resource.telemetry_json, session.get('user_id'))
            
    return jsonify({
        "success": True,
        "id": resource.id,
        "topic": resource.topic,
        "resource_type": resource.resource_type,
        "file_url": resource.file_url,
        "created_at": resource.created_at.strftime('%b %d, %Y'),
        "content": content_data,
        "sources_state": sources_ctx['sources_state'],
        "is_grounded": sources_ctx['is_grounded'],
        "sources_used": sources_ctx['sources_used']
    })

@dashboard_bp.route('/keep-alive', methods=['GET'])
def keep_alive():
    """Endpoint for cron jobs (e.g. cron-job.org) to ping every 5-10 minutes
    to keep the server awake."""
    return jsonify({"status": "alive"}), 200

@dashboard_bp.route('/toggle_favorite/<int:resource_id>', methods=['POST'])
@login_required
def toggle_favorite(resource_id):
    resource = Resource.query.get_or_404(resource_id)
    if resource.user_id != session['user_id']:
        return jsonify({"success": False, "error": "Unauthorized"}), 403
    
    resource.is_favorite = not resource.is_favorite
    db.session.commit()
    return jsonify({"success": True, "is_favorite": resource.is_favorite})


@dashboard_bp.route('/delete_resource/<int:resource_id>', methods=['POST'])
@login_required
def delete_resource(resource_id):
    resource = Resource.query.get_or_404(resource_id)
    if resource.user_id != session['user_id']:
        return jsonify({"success": False, "error": "Unauthorized"}), 403

    db.session.delete(resource)
    db.session.commit()
    return jsonify({"success": True})


@dashboard_bp.route('/resource/<int:resource_id>')
@login_required
def view_resource(resource_id):
    # Only load if resource belongs to current user, else 404
    resource = Resource.query.filter_by(id=resource_id, user_id=session['user_id']).first_or_404()

    if not resource.content_json:
        flash("This resource was created before saving was added.", "info")
        return redirect(url_for('dashboard.index'))

    import json
    from app.utils.telemetry import resolve_sources_display

    try:
        data = json.loads(resource.content_json)
    except Exception:
        flash("Unable to load saved resource content.", "danger")
        return redirect(url_for('dashboard.index'))

    sources = data.get('sources', []) if isinstance(data, dict) else []

    sources_ctx = resolve_sources_display(resource.telemetry_json, session.get('user_id'))

    if resource.resource_type == 'quiz':
        questions = data.get('questions', []) if isinstance(data, dict) else data
        session['questions'] = questions
        return render_template('quiz.html', questions=questions, topic=resource.topic, sources=sources, **sources_ctx)

    elif resource.resource_type == 'flashcard':
        flashcards = data.get('flashcards', []) if isinstance(data, dict) else data
        return render_template('flashcards.html', flashcards=flashcards, sources=sources, **sources_ctx)

    elif resource.resource_type == 'explanation':
        explanation = data.get('explanation', '') if isinstance(data, dict) else str(data)
        if not isinstance(explanation, str) or not explanation.strip():
            flash("Unable to load saved resource content.", "danger")
            return redirect(url_for('dashboard.index'))
        return render_template('explain.html', explanation=explanation, topic=resource.topic, sources=sources, **sources_ctx)

    return redirect(url_for('dashboard.index'))


@dashboard_bp.route('/about')
def about():
    """About EduWise & Creator showcase page."""
    return render_template('about.html')


@dashboard_bp.route('/privacy')
def privacy():
    """Privacy notice and data protection terms."""
    return render_template('privacy.html')


@dashboard_bp.route('/terms')
def terms():
    """Terms of service and permitted use."""
    return render_template('terms.html')


@dashboard_bp.route('/favicon.ico')
def favicon():
    return send_from_directory(
        os.path.join(current_app.root_path, 'static', 'images'),
        'favicon.ico',
        mimetype='image/vnd.microsoft.icon'
    )


@dashboard_bp.route('/robots.txt')
def robots():
    """Search engine crawler directives."""
    content = f"""User-agent: *
Allow: /
Allow: /about
Allow: /login
Allow: /signup
Allow: /privacy
Allow: /terms
Disallow: /dashboard
Disallow: /resource/
Disallow: /download/
Disallow: /profile
Disallow: /knowledge/

Sitemap: {request.url_root.rstrip('/')}/sitemap.xml
"""
    return Response(content, mimetype='text/plain')


@dashboard_bp.route('/sitemap.xml')
def sitemap():
    """XML Sitemap for search engine indexation."""
    base = request.url_root.rstrip('/')
    pages = [
        {'loc': f"{base}/", 'changefreq': 'weekly', 'priority': '1.0'},
        {'loc': f"{base}/about", 'changefreq': 'monthly', 'priority': '0.9'},
        {'loc': f"{base}/signup", 'changefreq': 'monthly', 'priority': '0.8'},
        {'loc': f"{base}/login", 'changefreq': 'monthly', 'priority': '0.6'},
        {'loc': f"{base}/privacy", 'changefreq': 'yearly', 'priority': '0.3'},
        {'loc': f"{base}/terms", 'changefreq': 'yearly', 'priority': '0.3'},
    ]

    xml_lines = ['<?xml version="1.0" encoding="UTF-8"?>']
    xml_lines.append('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">')
    for p in pages:
        xml_lines.append('  <url>')
        xml_lines.append(f"    <loc>{p['loc']}</loc>")
        xml_lines.append(f"    <changefreq>{p['changefreq']}</changefreq>")
        xml_lines.append(f"    <priority>{p['priority']}</priority>")
        xml_lines.append('  </url>')
    xml_lines.append('</urlset>')

    return Response("\n".join(xml_lines), mimetype='application/xml')

