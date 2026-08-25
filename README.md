# HeadHunter AI — Intelligent Candidate Sourcing Platform

Semantic candidate search replacing keyword-based ATS matching. Upload resumes,
post job descriptions, get ranked candidates with fit scores, strengths, and gap analysis.

## Architecture

```
FastAPI (serves API + Jinja UI) ──► OpenRouter LLM (deepseek-v3:free, structured JSON)
        │                                    │
        ▼                                    ▼
  SQLite (candidates, JDs, results)   sentence-transformers embeddings (local, free)
        │
        ▼
  Hybrid Vector Search: Qdrant (dense+sparse, RRF) ── auto-fallback ──► SQLite+numpy store
```

- **Pipeline A** (resume): upload PDF/DOCX/TXT → text extraction → LLM extraction into a strict
  Pydantic schema (`ResumeProfile`) → deterministic experience computation → local embedding →
  indexed with payload metadata. Runs in FastAPI `BackgroundTasks`; per-file status tracked.
- **Pipeline B** (matchmaking): JD text → parsed into `JDProfile` (mandatory skills, seniority,
  min years) → embedded query → hybrid retrieval + metadata filters → **deterministic composite**
  score (semantic 40 / skill coverage 30 / experience fit 30) → LLM narrative (strengths, gaps)
  as advisory-only overlay.

## Quick start

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env          # add your free OpenRouter key
docker compose up -d          # optional: Qdrant; without it, the SQLite fallback is used
uvicorn app.main:app --port 8000 --reload
```

Open http://localhost:8000

1. **Get an API key**: create a free account at [openrouter.ai](https://openrouter.ai), generate a
   key at [openrouter.ai/keys](https://openrouter.ai/keys), put it in `.env` as
   `OPENROUTER_API_KEY=sk-or-...`. Default model: `deepseek/deepseek-chat-v3-0324:free` — swap any
   OpenRouter model via `OPENROUTER_MODEL`.
2. **Import from Airtable** (recommended): set `AIRTABLE_API_KEY` + `AIRTABLE_BASE_ID` in `.env` (same names as hrportal), then click "Import now" on the Upload page — or run `.venv/bin/python scripts/seed_demo.py` for synthetic demo data
3. Upload resumes on `/upload`, paste a JD under *Jobs & Matching*, hit **Search candidates**.

Without an API key the app still runs: JD parsing uses a built-in heuristic extractor, resume
ingestion fails fast with a clear error, and match ranking works from previously indexed data.

## Configuration (`.env`)

| Variable | Default | Purpose |
|---|---|---|
| `OPENROUTER_API_KEY` | *(empty)* | enables LLM parsing/synthesis |
| `OPENROUTER_MODEL` | `deepseek/deepseek-chat-v3-0324:free` | any OpenRouter model id |
| `EMBEDDING_MODEL` | `all-MiniLM-L6-v2` | local HF model; try `all-mpnet-base-v2` for quality |
| `QDRANT_URL` | `http://localhost:6333` | unreachable ⇒ SQLite fallback store |
| `W_SEMANTIC/W_SKILL/W_EXPERIENCE` | 40/30/30 | composite weights |

## Design guarantees (NFR mapping)

- **Zero fabricated data**: every LLM response validated against Pydantic schemas; one corrective
  retry feeding validation errors back; failures mark jobs `failed` instead of persisting junk.
  Experience years are computed from date ranges, never taken from the model. Ranking order comes
  only from the deterministic composite — the LLM cannot move candidates around.
- **Privacy**: embeddings run locally (resume text never leaves the machine for vectorization);
  anonymize toggle masks name/email/phone/URLs before profiles reach the LLM for synthesis.
- **Performance**: retrieval + scoring path measured at ~3ms for small pools (<800ms budget);
  synthesis streams after the ranked list is shown.

## Project layout

```
app/
├── main.py            app factory          ├── services/
├── config.py          pydantic-settings    │   ├── doc_parser.py        PDF/DOCX/TXT → text
├── database.py        SQLAlchemy setup     │   ├── llm_client.py        OpenRouter + retry
├── models.py          Candidate/Job/Match  │   ├── resume_extractor.py  schema-gated parse
├── schemas.py         ResumeProfile etc.   │   ├── jd_processor.py      LLM or offline parse
├── prompts.py         versioned prompts    │   ├── embeddings.py        sentence-transformers
├── tasks.py           background pipelines │   ├── vector_store.py      Qdrant + fallback
└── routers/                                │   ├── scoring.py           deterministic 40/30/30
    ├── api.py         REST endpoints       │   └── anonymizer.py        PII masking
    └── pages.py       Jinja UI routes      scripts/seed_demo.py   synthetic demo data
```
# headhunterai
