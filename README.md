<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11+-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python" />
  <img src="https://img.shields.io/badge/Flask-3.x-000000?style=for-the-badge&logo=flask&logoColor=white" alt="Flask" />
  <img src="https://img.shields.io/badge/Gemini_AI-3.1_Flash_Lite-4285F4?style=for-the-badge&logo=google&logoColor=white" alt="Gemini AI" />
  <img src="https://img.shields.io/badge/Embeddings-gemini--embedding--2-4285F4?style=for-the-badge&logo=google&logoColor=white" alt="Gemini Embeddings" />
  <img src="https://img.shields.io/badge/RAG-pgvector-00E599?style=for-the-badge&logo=postgresql&logoColor=black" alt="pgvector" />
  <img src="https://img.shields.io/badge/Neon-Postgres-00E599?style=for-the-badge&logo=neon&logoColor=black" alt="Neon" />
  <img src="https://img.shields.io/badge/Docker-Ready-2496ED?style=for-the-badge&logo=docker&logoColor=white" alt="Docker" />
  <img src="https://img.shields.io/badge/PyTest-CI_Configured-green?style=for-the-badge&logo=pytest&logoColor=white" alt="PyTest" />
  <img src="https://img.shields.io/badge/Cloudinary-3448C5?style=for-the-badge&logo=cloudinary&logoColor=white" alt="Cloudinary" />
</p>

<h1 align="center">EduWise</h1>

<p align="center">
  <strong>Grounded AI Study Material Generator &amp; Knowledge Hub</strong><br/>
  <em>Turn lecture notes, PDFs, and textbooks into presentations, study notes, quizzes, flashcards, explanations, and summaries with RAG.</em>
</p>

<p align="center">
  <a href="#features">Features</a> &bull;
  <a href="#rag-pipeline-architecture">RAG Architecture</a> &bull;
  <a href="#tech-stack">Tech Stack</a> &bull;
  <a href="#getting-started">Getting Started</a> &bull;
  <a href="#testing--verification">Testing &amp; CI</a> &bull;
  <a href="#known-limitations">Known Limitations</a>
</p>

<p align="center">
  <strong>Live App:</strong> <a href="https://eduwise-i8v3.onrender.com/">https://eduwise-i8v3.onrender.com/</a>
</p>

---

## Features

EduWise is a Flask web application powered by the **Google Gemini API** and **Retrieval-Augmented Generation (RAG)**.

### Grounded Study Materials with RAG
- **Course Document Ingestion**: Upload PDF, DOCX, or TXT study materials (`16 MB` default request limit via `MAX_CONTENT_LENGTH`).
- **Sentence-Aware Chunking**: Splits extracted text near paragraph/sentence boundaries (`1400` characters per chunk with `200`-character overlap).
- **Gemini Embeddings (`models/gemini-embedding-2`)**: Generates 768-dimensional vectors via the Gemini Embeddings REST API (avoiding local ML model weights). Failures raise `EmbeddingError` explicitly instead of storing zero vectors.
- **Vector Search (`pgvector` + SQLite Fallback)**: Cosine similarity search (`1 - <=> distance`, top `k = 5`) inside PostgreSQL (`pgvector`), with a Python cosine similarity fallback on SQLite.
- **Multi-Tenant Isolation**: Retrieval and view-time passage lookups are scoped to the logged-in user's `user_id`.
- **Passages Provided to the Model & Telemetry**: Saves per-generation timings, model names, token counts, and chunk IDs in `Resource.telemetry_json`, and renders collapsed passage previews on quiz, flashcard, explanation, summary, and dashboard preview views.

### AI-Generated Presentations (PPTX)
- Builds 16:9 PowerPoint decks (`python-pptx`) from topics or indexed knowledge sources with AI-chosen color/font themes (`get_dynamic_theme`).
- Optional visual slides using Google Custom Search (`CUSTOM_SEARCH_API_KEY` + `CUSTOM_SEARCH_CX_ID`), with size/pixel validation and WEBP-to-PNG conversion.
- Configurable slide count (`3–10`), intro/thank-you slides, theme/font options, and visual instructions.

### AI-Generated Study Notes (PDF)
- Converts Markdown output (headings, lists, tables, callouts, formulas, code blocks, optional images) into formatted PDFs via ReportLab.
- Bundles four font families (`Roboto`, `Lato`, `Montserrat`, `Merriweather`) under `fonts/`.
- Adjustable target length (`2–15` pages).

### Interactive Study Modes & Guest Mode
- **Quizzes**: Multiple-choice quizzes with schema validation, interactive answering, and score breakdown.
- **Flashcards**: Flip-card UI with keyboard navigation (`Left`, `Right`, `Space`).
- **Explain Like a Teacher**: Conversational plain-English explanations saved to `Resource.content_json` (with source titles and telemetry) so logged-in users can reopen them from the dashboard without calling Gemini again.
- **Summarizer**: Concise one-time summaries from pasted text or uploaded sources, shown once and not saved to the database. Legacy summary and empty explanation rows are hidden from dashboard/profile counts without deleting existing records.
- **Guest Mode**: Logged-out visitors can try topic-only quizzes, flashcards, explanations, and summaries (results are not persisted to the database).

### User Accounts & Dashboard
- Authentication with PBKDF2-SHA256 password hashing, login/signup, profile customization, resource filtering/pagination, favorites, and cascade database deletion on account removal.

---

## RAG Pipeline Architecture

```mermaid
graph LR
    subgraph Ingestion Pipeline
        A[User Uploads PDF/DOCX/TXT] --> B[Text Extraction]
        B --> C[Sentence-Aware Chunking<br/>1400 chars, 200-char overlap]
        C --> D[Gemini Embeddings API<br/>models/gemini-embedding-2, 768-dim]
        D --> E[(Neon PostgreSQL<br/>pgvector Table)]
    end

    subgraph Retrieval & Grounded Generation
        F[User Query / Topic Prompt] --> G[Query Embedding]
        G --> H[pgvector Cosine Search<br/>1 - <=> distance, top-k = 5]
        E -. Top-k Chunks .-> H
        H --> I[Prompt Context Injection]
        I --> J[gemini-3.1-flash-lite]
        J --> K[Grounded PPTX, PDF, Quizzes, Flashcards, Explain & Summary]
    end
```

---

## Tech Stack

| Layer | Technology |
|-------|-----------|
| **Backend** | Python 3.11+, Flask 3.x, Gunicorn (`--workers 2 --threads 4`) |
| **AI Generation** | Google Gemini API (`gemini-3.1-flash-lite` via REST) |
| **Embeddings & RAG** | Google Gemini API (`models/gemini-embedding-2`, 768-dim) + `pgvector` (SQLite Python fallback) |
| **Database** | SQLite (local dev/tests) / Neon PostgreSQL with `pgvector` (production) |
| **ORM & Migrations** | SQLAlchemy + Flask-Migrate (Alembic) |
| **CI** | GitHub Actions ([`.github/workflows/test.yml`](.github/workflows/test.yml)) |
| **Containerization** | Docker ([`Dockerfile`](Dockerfile)) |
| **PDF / PPTX / Images** | ReportLab, `python-pptx`, Pillow, Google Custom Search API |
| **File Storage** | Cloudinary (`resource_type="raw"`) |
| **Email** | Gmail SMTP (`smtplib.SMTP_SSL` port `465`) |
| **Security** | Flask-WTF CSRF, Flask-Limiter, Werkzeug password hashing |
| **Scheduler** | Flask-APScheduler (`/keep-alive` ping job) |
| **Frontend** | Jinja2 templates, Tailwind CSS CDN, Google Fonts, Font Awesome |

---

## Getting Started

### Prerequisites

- **Python 3.11+**
- **Google Gemini API key** ([Google AI Studio](https://aistudio.google.com/app/apikey))
- Optional: PostgreSQL with `pgvector` (defaults to local SQLite if `DATABASE_URL` is unset), Google Custom Search API key + CX ID, Cloudinary credentials, Gmail App Password

### Installation

1. **Clone the repository:**
   ```bash
   git clone https://github.com/Abhinav-Muralidhar/EduWise.git
   cd EduWise
   ```

2. **Create and activate a virtual environment:**
   ```bash
   python -m venv venv
   # On Windows:
   venv\Scripts\activate
   # On macOS/Linux:
   source venv/bin/activate
   ```

3. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

4. **Configure environment variables:**
   Copy `.env.example` to `.env` and fill in your values.

   | Variable | Required | Default / Purpose |
   |----------|----------|-------------------|
   | `SECRET_KEY` | Yes | Flask session/CSRF signing secret |
   | `GEMINI_API_KEY` | Yes | Google Gemini API key (generation + embeddings) |
   | `DATABASE_URL` | No | Local `sqlite:///.../eduwise.db` if unset; Postgres URL in production |
   | `MAX_CONTENT_LENGTH` | No | `16777216` (16 MB upload limit) |
   | `SESSION_COOKIE_SECURE` | No | `False` (`True` recommended behind HTTPS) |
   | `PERMANENT_SESSION_LIFETIME` | No | `2592000` (30 days for persistent "Remember me" sessions) |
   | `APP_BASE_URL` | No | `http://127.0.0.1:5000` (keep-alive target URL) |
   | `CUSTOM_SEARCH_API_KEY` | No | Google Custom Search key for slide/PDF images |
   | `CUSTOM_SEARCH_CX_ID` | No | Google Custom Search Engine ID |
   | `CLOUDINARY_CLOUD_NAME` | No | Cloudinary cloud name for `.pptx`/`.pdf` storage |
   | `CLOUDINARY_API_KEY` | No | Cloudinary API key |
   | `CLOUDINARY_API_SECRET` | No | Cloudinary API secret |
   | `MAIL_USERNAME` | No | Gmail address for password reset emails |
   | `MAIL_PASSWORD` | No | Gmail App Password for SMTP login |

5. **Run database migrations (for existing DB / Postgres) and start the app:**
   ```bash
   flask db upgrade
   python run.py
   ```
   The app runs at `http://127.0.0.1:5000`.

### Docker

```bash
docker build -t eduwise .
docker run -p 5000:5000 --env-file .env eduwise
```

---

## Testing & Verification

Run the test suite (`98` unit and integration tests with Gemini/network calls mocked; use an in-memory SQLite DB when running locally without Postgres):

```bash
DATABASE_URL=sqlite:///:memory: pytest tests/ -v
```

Owner telemetry summary CLI (read-only local inspection against `Resource.telemetry_json`):

```bash
python scripts/telemetry_report.py
```

---

## Project Structure

```
EduWise/
├── app/
│   ├── __init__.py              # Flask app factory, extension init, font loading
│   ├── config.py                # Env configuration, session cookies, fonts, scheduler
│   ├── extensions.py            # SQLAlchemy, CSRFProtect, Limiter, APScheduler, Migrate
│   ├── models/                  # User, Resource, KnowledgeSource, KnowledgeChunk
│   ├── routes/                  # auth, dashboard, generation, knowledge blueprints
│   ├── services/                # gemini, embeddings, chunking, retrieval, ingestion, builders, email, image_search
│   ├── utils/                   # decorators, text extraction, colors, math_formatter, pdf_patterns, telemetry, resource_helper, jobs
│   ├── templates/               # Jinja2 HTML templates & components
│   └── static/                  # CSS and image assets (icons, OG preview)
├── migrations/                  # Alembic schema migrations
├── scripts/                     # telemetry_report.py CLI
├── tests/                       # PyTest suite
├── .github/workflows/test.yml   # GitHub Actions CI workflow
├── Dockerfile                   # Gunicorn container image
├── .env.example                 # Environment variable placeholders
├── requirements.txt             # Python dependencies
└── run.py                       # Application entry point
```

---

## Security & Known Limitations

### Security Controls in Code
- **Multi-tenant RAG isolation**: Vector queries and passage previews scope chunks by `user_id`.
- **Password hashing & limits**: PBKDF2-SHA256 hashing (`werkzeug.security`), `8–128` character length checks on signup/reset/change, and `session_version` invalidation on password change/reset.
- **Password reset tokens**: Stored as SHA-256 hashes with `15`-minute expiration and uniform flash responses to prevent email enumeration.
- **CSRF & Rate Limiting**: Flask-WTF CSRF protection on forms/AJAX; Flask-Limiter (`20/min` login & signup, `5/hr` forgot-password, `10/hr` reset-password, `10/hr` PPTX/PDF, `20/hr` auth / `5/hr` guest other generations keyed by `user_id` or client IP, `60/hr` per-IP app default).
- **Frontend XSS protections**: Shared `escapeHtml()`, CSS color/URL whitelisting in slide previews, and Jinja autoescaping.

### Known Limitations
- **Password reset email does not work on Render free tier**: EduWise sends reset emails via `smtplib.SMTP_SSL('smtp.gmail.com', 465)`, and Render free instances block outbound SMTP traffic.
- **Per-worker in-memory rate limits**: Without Redis (`RATELIMIT_STORAGE_URI` unset), each Gunicorn worker (`--workers 2`) maintains independent counters, so effective hourly limits can reach up to `2×` across workers and reset on restart/redeploy.
- **Gemini free tier data terms**: Uploaded notes, prompts, and guest inputs sent to the free-tier Gemini API are subject to Google's free-tier data/review terms (`https://ai.google.dev/gemini-api/terms`).
- **Cloudinary raw URLs & deletion**: Generated PPTX/PDF files uploaded to Cloudinary use the default public `raw` upload delivery type (reachable by anyone with the URL) and are not deleted from Cloudinary when a resource or account is deleted from EduWise's database.
- **Duplicate background scheduler**: Running `--workers 2` starts `APScheduler` in each worker process (each executes the `/keep-alive` ping independently).
- **SQLite fallback**: Local SQLite tests/dev run cosine similarity in Python rather than `pgvector`.

---
<p align="center">
  <strong>Built by Abhinav Muralidhar (Abhinav M)</strong>
</p>
