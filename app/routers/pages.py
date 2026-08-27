"""Server-rendered UI routes."""

import json
import logging

from fastapi import APIRouter, BackgroundTasks, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.config import BASE_DIR, settings
from app.database import SessionLocal, load_json
from app.models import Candidate, IngestionJob, JobDescription, MatchResult

logger = logging.getLogger("hh.pages")

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
templates.env.filters["from_json"] = lambda raw: load_json(raw, {})
router = APIRouter(tags=["pages"])


def _normalize_profile(raw: str | dict | None) -> dict:
    profile = load_json(raw, {}) if isinstance(raw, str) else (raw or {})
    if not isinstance(profile, dict):
        profile = {}
    profile.setdefault("contact_info", {})
    profile.setdefault("summary", "")
    profile.setdefault("skills", [])
    profile.setdefault("work_history", [])
    profile.setdefault("education", [])
    profile["contact_info"].setdefault("email", "")
    profile["contact_info"].setdefault("phone", "")
    return profile


def _tpl(request: Request, name: str, ctx: dict) -> HTMLResponse:
    ctx.setdefault("app_name", settings.APP_NAME)
    ctx.setdefault("llm_configured", bool(settings.openrouter_api_key_value))
    return templates.TemplateResponse(request, name, ctx)


@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    with SessionLocal() as s:
        stats = {
            "candidates": s.query(Candidate).count(),
            "ready": s.query(Candidate).filter(Candidate.parse_status == "ready").count(),
            "failed": s.query(Candidate).filter(Candidate.parse_status == "failed").count(),
            "jobs": s.query(JobDescription).count(),
        }
        recent = s.query(Candidate).order_by(Candidate.created_at.desc()).limit(8).all()
        jds = s.query(JobDescription).order_by(JobDescription.created_at.desc()).limit(5).all()
        jobs = s.query(IngestionJob).order_by(IngestionJob.created_at.desc()).limit(8).all()
    return _tpl(request, "dashboard.html", {
        "stats": stats, "recent": recent, "jds": jds, "jobs": jobs,
        "vector_backend": _backend_name(),
    })


def _backend_name() -> str:
    from app.services.vector_store import QdrantStore, get_store

    return "Qdrant (hybrid)" if isinstance(get_store(), QdrantStore) else "SQLite fallback"


@router.get("/upload", response_class=HTMLResponse)
def upload_page(request: Request):
    with SessionLocal() as s:
        jobs = s.query(IngestionJob).order_by(IngestionJob.created_at.desc()).limit(25).all()
    return _tpl(request, "upload.html", {"jobs": jobs})


@router.get("/candidates", response_class=HTMLResponse)
def candidates_page(request: Request, q: str = "", status: str = "", page: int = 1):
    per_page = 12
    with SessionLocal() as s:
        query = s.query(Candidate)
        if q:
            like = f"%{q}%"
            query = query.filter(
                Candidate.full_name.ilike(like) | Candidate.current_title.ilike(like)
            )
        if status:
            query = query.filter(Candidate.status == status)
        total = query.count()
        rows = (
            query.order_by(Candidate.created_at.desc())
            .offset((max(page, 1) - 1) * per_page)
            .limit(per_page)
            .all()
        )
        pages = max(1, -(-total // per_page))
        skills_map = {c.id: load_json(c.profile_json, {}).get("skills", [])[:6] for c in rows}
    return _tpl(request, "candidates.html", {
        "rows": rows, "skills_map": skills_map, "q": q, "status": status,
        "page": page, "pages": pages, "total": total,
    })


@router.get("/candidates/{candidate_id}", response_class=HTMLResponse)
def candidate_detail(request: Request, candidate_id: str):
    with SessionLocal() as s:
        cand = s.get(Candidate, candidate_id)
        if not cand:
            return templates.TemplateResponse(request, "error.html", {"code": 404, "message": "Candidate not found."}, status_code=404)
        profile = _normalize_profile(cand.profile_json)
    return _tpl(request, "candidate_detail.html", {"c": cand, "profile": profile})


# ---------- Jobs ----------

@router.get("/jobs", response_class=HTMLResponse)
def jobs_page(request: Request):
    with SessionLocal() as s:
        rows = s.query(JobDescription).order_by(JobDescription.created_at.desc()).all()
        counts = {
            r.id: s.query(MatchResult).filter(MatchResult.job_id == r.id).count() for r in rows
        }
    return _tpl(request, "jobs.html", {"rows": rows, "counts": counts})


@router.get("/jobs/{job_id}", response_class=HTMLResponse)
def job_detail(request: Request, job_id: str):
    with SessionLocal() as s:
        jd = s.get(JobDescription, job_id)
        if not jd:
            return templates.TemplateResponse(request, "error.html", {"code": 404, "message": "Job not found."}, status_code=404)
    return _tpl(request, "job_detail.html", {"jd": jd})


@router.post("/jobs/{job_id}/run-search")
def run_search_page(
    request: Request,
    job_id: str,
    background: BackgroundTasks,
    location_contains: str = Form(""),
    min_years_experience: int | None = Form(None),
    anonymize: str = Form(""),
):
    """Runs the same pipeline as the API then redirects to results view.
    Plain def -> FastAPI runs this blocking handler in the threadpool."""
    from app.schemas import SearchFilters

    from app.routers.api import _run_search

    try:
        result = _run_search(job_id, SearchFilters(
            location_contains=location_contains or None,
            min_years_experience=min_years_experience,
        ), bool(anonymize), background)
        matched = result["matched"]
    except Exception:  # noqa: BLE001
        logger.exception("form search failed for job %s", job_id)
        matched = 0
    return RedirectResponse(f"/jobs/{job_id}?matched={matched}", status_code=303)


@router.get("/jobs/{job_id}/results-view", response_class=HTMLResponse)
def results_view(request: Request, job_id: str):
    with SessionLocal() as s:
        jd = s.get(JobDescription, job_id)
        rows = (
            s.query(MatchResult, Candidate)
            .join(Candidate, MatchResult.candidate_id == Candidate.id)
            .filter(MatchResult.job_id == job_id)
            .order_by(MatchResult.composite_score.desc())
            .all()
        )
        payload = [
            {
                "candidate_id": c.id, "name": c.full_name, "title": c.current_title,
                "location": c.location, "years": c.years_experience,
                "composite": r.composite_score, "semantic": r.semantic_score,
                "skill": r.skill_score, "experience": r.experience_score,
                "llm_fit": r.llm_fit_score,
                "strengths": load_json(r.strengths, []), "gaps": load_json(r.gaps, []),
                "synthesis": r.synthesis_status,
            }
            for r, c in rows
        ]
    return _tpl(request, "results.html", {
        "jd": jd,
        "results": json.dumps(payload),
        "initial_done": all(p["synthesis"] != "pending" for p in payload) if payload else True,
    })
