"""API routes: resume upload/ingestion, JD CRUD, hybrid search trigger, candidate admin."""

import logging
import uuid

from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal, dump_json, load_json
from app.models import Candidate, IngestionJob, JobDescription, MatchResult
from app.schemas import SearchFilters
from app.services import embeddings, jd_processor, scoring
from app.services.vector_store import get_store, tokenize
from app.tasks import delete_candidate_vectors, process_resume, synthesize_match

logger = logging.getLogger("hh.api")
router = APIRouter(prefix="/api", tags=["api"])

SYNTH_TOP_N = 12  # LLM synthesis for top N only (free-tier rate limits)


# ---------- Pipeline A: resume ingestion ----------

@router.post("/candidates/upload")
async def upload_resumes(background: BackgroundTasks, files: list[UploadFile] = File(...)):
    job_ids = []
    for f in files:
        data = await f.read()
        if len(data) > settings.MAX_UPLOAD_MB * 1024 * 1024:
            raise HTTPException(413, f"{f.filename} exceeds {settings.MAX_UPLOAD_MB}MB limit")
        job_id = str(uuid.uuid4())
        with SessionLocal() as s:
            s.add(IngestionJob(id=job_id, filename=f.filename or "untitled", status="queued"))
            s.commit()
        background.add_task(process_resume, job_id, f.filename or "untitled", data)
        job_ids.append(job_id)
    return {"queued": len(job_ids), "job_ids": job_ids}


@router.get("/ingestion/status")
def ingestion_status():
    with SessionLocal() as s:
        jobs = s.query(IngestionJob).order_by(IngestionJob.created_at.desc()).limit(50).all()
        return [
            {
                "id": j.id, "filename": j.filename, "status": j.status,
                "error": j.error, "candidate_id": j.candidate_id, "duration_ms": j.duration_ms,
            }
            for j in jobs
        ]


@router.delete("/candidates/{candidate_id}")
def delete_candidate(candidate_id: str):
    with SessionLocal() as s:
        cand = s.get(Candidate, candidate_id)
        if not cand:
            raise HTTPException(404, "Candidate not found")
        s.query(MatchResult).filter_by(candidate_id=candidate_id).delete()
        s.delete(cand)
        s.commit()
    delete_candidate_vectors(candidate_id)
    return {"deleted": candidate_id}


# ---------- Airtable import ----------

@router.post("/import/airtable")
def import_airtable(background: BackgroundTasks, limit: int = 0):
    """Pull all candidates from the configured QuickTalent Airtable base."""
    from app.config import settings
    from app.services import airtable_import

    if not (settings.AIRTABLE_API_KEY and settings.AIRTABLE_BASE_ID):
        raise HTTPException(400, "AIRTABLE_API_KEY / AIRTABLE_BASE_ID not set in .env")
    background.add_task(airtable_import.run_import, limit or None)
    return {"started": True, "mode": "llm+structured" if settings.openrouter_api_key_value else "structured-only"}


@router.get("/import/airtable/status")
def import_status():
    from app.services.airtable_import import imported_record_ids

    with SessionLocal() as s:
        total_airtable = s.query(IngestionJob).filter(IngestionJob.id.like("air-%")).count()
        failed = (
            s.query(IngestionJob)
            .filter(IngestionJob.id.like("air-%"), IngestionJob.status == "failed")
            .count()
        )
    return {"records_seen": total_airtable, "ready": total_airtable - failed, "failed": failed,
            "known_record_ids": len(imported_record_ids())}


# ---------- Sync control (admin-only; middleware enforces role) ----------

@router.get("/admin/sync/status")
def sync_status():
    from app.scheduler import scheduler

    return scheduler.status


@router.post("/admin/sync/now")
def sync_now():
    """Trigger an immediate Airtable cycle (works even when auto-import is off)."""
    from app.services.airtable_import import sync_once
    from app.scheduler import scheduler

    if scheduler.status["enabled"]:
        scheduler.request_sync()
        return {"triggered": True, "mode": "scheduler"}
    result = sync_once()  # one-off cycle when the poller isn't running
    return {"triggered": True, "mode": "one-off", "result": result}


# ---------- AI re-enrichment (admin-only) ----------

@router.post("/admin/reenrich")
def start_reenrich_endpoint():
    """Re-run LLM extraction over all stored resumes (needs OPENROUTER_API_KEY)."""
    from app.config import settings
    from app import tasks

    if not settings.openrouter_api_key_value:
        raise HTTPException(400, "Set OPENROUTER_API_KEY (or OPENAI_API_KEY) in .env first — re-enrichment runs real LLM calls.")
    started = tasks.start_reenrich()
    return {"started": started, "state": tasks.reenrich_state}


@router.get("/admin/reenrich/status")
def reenrich_status():
    from app import tasks

    return tasks.reenrich_state


@router.post("/admin/reprocess-failed")
def reprocess_failed_all_endpoint(background: BackgroundTasks):
    """Trigger reprocessing of all candidates with parse_status == 'failed' in the background."""
    from app import tasks

    background.add_task(tasks.reprocess_failed_all)
    return {"started": True}


@router.post("/admin/reprocess-failed/{candidate_id}")
def reprocess_failed_one(candidate_id: str, background: BackgroundTasks):
    """Reprocess a single failed candidate by id in the background."""
    from app import tasks

    background.add_task(tasks.reprocess_candidate, candidate_id)
    return {"started": True, "candidate_id": candidate_id}


# ---------- Pipeline B: JD + matchmaking ----------

@router.post("/jobs")
async def create_job(
    background: BackgroundTasks,
    title: str = Form(""),
    company: str = Form(""),
    raw_text: str = Form(...),
):
    if len(raw_text.strip()) < 40:
        raise HTTPException(400, "Job description text is too short.")
    jd_id = str(uuid.uuid4())
    row = JobDescription(
        id=jd_id, title=title or "Parsing…", company=company,
        raw_text=raw_text[:50000], embedding_status="parsing",
    )
    with SessionLocal() as s:
        s.add(row)
        s.commit()

    def _parse():
        try:
            profile = jd_processor.parse_jd(raw_text)
            with SessionLocal() as db:
                r = db.get(JobDescription, jd_id)
                r.title = title or profile.title or "Untitled role"
                r.company = company or profile.company
                r.location = profile.location
                r.min_years_experience = profile.min_years_experience
                r.required_skills = dump_json(profile.mandatory_skills)
                r.jd_json = dump_json(profile.model_dump(mode="json"))
                r.embedding_status = "ready"
                db.commit()
        except Exception as exc:  # noqa: BLE001
            logger.exception("JD parse failed")
            with SessionLocal() as db:
                r = db.get(JobDescription, jd_id)
                r.embedding_status, r.jd_json = "failed", dump_json({"error": str(exc)})
                db.commit()

    background.add_task(_parse)
    return {"id": jd_id}


def _run_search(job_id: str, filters: SearchFilters, anonymize: bool, background: BackgroundTasks):
    with SessionLocal() as s:
        jd_row = s.get(JobDescription, job_id)
        if not jd_row or jd_row.embedding_status != "ready":
            raise HTTPException(400, "Job description is not ready.")
        from app.schemas import JDProfile

        jd = JDProfile.model_validate_json(jd_row.jd_json)

    # Query vector from parsed JD context (FSD Pipeline B step 3)
    query_text = ". ".join(
        [f"role: {jd.title}", f"domain: {jd.domain_context}", f"skills: {', '.join(jd.mandatory_skills + jd.preferred_skills)}"]
    )
    dense = embeddings.embed(query_text)
    terms = tokenize(" ".join([jd.title] + jd.mandatory_skills + jd.preferred_skills))

    store_filters = {
        "status": filters.status,
        "location_contains": filters.location_contains,
        "min_years_experience": filters.min_years_experience,
        "max_years_experience": filters.max_years_experience,
        "seniority": filters.seniority,
    }
    hits = get_store().search(dense, terms, store_filters, limit=settings.SEARCH_CANDIDATE_POOL)

    # Deterministic composite scoring over the retrieved pool
    scored: list[tuple[str, dict[str, float]]] = []
    with SessionLocal() as s:
        for point_id, _payload, fused in hits:
            cand = s.get(Candidate, point_id)
            if not cand or cand.parse_status != "ready":
                continue
            from app.schemas import ResumeProfile

            profile = ResumeProfile.model_validate_json(cand.profile_json)
            scores = scoring.composite(fused, profile, jd)
            scores["_fused"] = fused
            scored.append((point_id, scores))

    scored.sort(key=lambda t: t[1]["composite"], reverse=True)
    top = scored[: settings.SEARCH_TOP_K]

    with SessionLocal() as s:
        s.query(MatchResult).filter_by(job_id=job_id).delete()
        for cid, scores in top:
            s.add(MatchResult(
                job_id=job_id, candidate_id=cid,
                composite_score=scores["composite"], semantic_score=scores["semantic"],
                skill_score=scores["skill"], experience_score=scores["experience"],
                synthesis_status="pending",
            ))
        s.commit()

    for cid, _scores in top[:SYNTH_TOP_N]:
        background.add_task(synthesize_match, job_id, cid, jd, 0.0, anonymize)
    return {"job_id": job_id, "matched": len(top), "synthesizing": min(len(top), SYNTH_TOP_N)}


@router.post("/jobs/{job_id}/search")
async def search_job(
    job_id: str,
    background: BackgroundTasks,
    location_contains: str = Form(""),
    min_years_experience: int | None = Form(None),
    max_years_experience: int | None = Form(None),
    seniority: str | None = Form(None),
    anonymize: bool | str = Form(False),
):
    filters = SearchFilters(
        location_contains=location_contains or None,
        min_years_experience=min_years_experience,
        max_years_experience=max_years_experience,
        seniority=seniority or None,
    )
    result = _run_search(job_id, filters, anonymize in {True, "true", "on"}, background)
    return result


@router.get("/jobs/{job_id}/results")
def job_results(job_id: str):
    """Polling endpoint for the results page."""
    with SessionLocal() as s:
        rows = (
            s.query(MatchResult, Candidate)
            .join(Candidate, MatchResult.candidate_id == Candidate.id)
            .filter(MatchResult.job_id == job_id)
            .order_by(MatchResult.composite_score.desc())
            .all()
        )
        return JSONResponse({
            "done": all(r.synthesis_status in {"done", "failed", "skipped"} for r, _c in rows) if rows else True,
            "results": [
                {
                    "candidate_id": c.id,
                    "name": c.full_name,
                    "title": c.current_title,
                    "location": c.location,
                    "years": c.years_experience,
                    "seniority": c.seniority,
                    "composite": r.composite_score,
                    "semantic": r.semantic_score,
                    "skill": r.skill_score,
                    "experience": r.experience_score,
                    "llm_fit": r.llm_fit_score,
                    "strengths": load_json(r.strengths, []),
                    "gaps": load_json(r.gaps, []),
                    "synthesis": r.synthesis_status,
                }
                for r, c in rows
            ],
        })
