"""Pipeline A (resume ingestion), match synthesis, and bulk AI re-enrichment."""

import logging
import threading
import time
import uuid

from sqlalchemy.orm import Session

from app import prompts
from app.database import SessionLocal, dump_json
from app.models import Candidate, IngestionJob, JobDescription, MatchResult
from app.schemas import FitReport, JDProfile, ResumeProfile
from app.services import doc_parser, embeddings, llm_client, resume_extractor, scoring
from app.services.anonymizer import anonymize_profile
from app.services.vector_store import get_store, tokenize

logger = logging.getLogger("hh.tasks")

# ----------------------------------------------------------- re-enrich all

_reenrich_lock = threading.Lock()
reenrich_state: dict = {
    "running": False, "total": 0, "done": 0, "failed": 0,
    "skipped": 0, "started": None, "finished": None,
}


def reenrich_all() -> None:
    """Re-run LLM extraction over every stored resume text and re-index.

    Upgrades 'structured-only' imports (no API key at import time) to full
    profiles once OPENROUTER_API_KEY becomes available. Safe to re-run.
    """
    with _reenrich_lock:
        if reenrich_state["running"]:
            return
        reenrich_state.update(running=True, done=0, failed=0, skipped=0, total=0,
                              started=time.strftime("%Y-%m-%dT%H:%M:%S"), finished=None)

    db = SessionLocal()
    try:
        targets = [
            c for c in db.query(Candidate).all()
            if (c.raw_text or "").strip() and c.parse_status == "ready"
        ]
        reenrich_state["total"] = len(targets)

        from app.services.airtable_import import _index, _merge_profiles

        for i, cand in enumerate(targets):
            try:
                old_profile = ResumeProfile.model_validate_json(cand.profile_json)
                extracted = resume_extractor.extract_resume(cand.raw_text)
                merged = _merge_profiles(extracted, old_profile)

                c = merged.contact_info
                cand.full_name = c.name or cand.full_name
                cand.email = c.email or cand.email
                cand.phone = c.phone or cand.phone
                cand.location = c.location or cand.location
                cand.current_title = merged.work_history[0].role if merged.work_history else ""
                cand.seniority = merged.current_seniority
                cand.years_experience = merged.total_years_experience or cand.years_experience
                cand.profile_json = dump_json(merged.model_dump(mode="json"))
                db.commit()

                _index(cand.id, merged, cand.status)
                reenrich_state["done"] += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning("re-enrich failed for %s: %s", cand.id, exc)
                reenrich_state["failed"] += 1
            time.sleep(2.5)  # stay under free-tier rate limits
    finally:
        db.close()
        reenrich_state["running"] = False
        reenrich_state["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        logger.info("re-enrichment finished: %s", {k: reenrich_state[k] for k in ("total", "done", "failed", "skipped")})


def start_reenrich() -> bool:
    """Kick off re-enrichment in a daemon thread; False if already running."""
    with _reenrich_lock:
        if reenrich_state["running"]:
            return False
    threading.Thread(target=reenrich_all, daemon=True, name="reenrich").start()
    return True


# ----------------------------------------------------------- pipeline A


def _db() -> Session:
    return SessionLocal()


def process_resume(job_id: str, filename: str, data: bytes) -> None:
    """Full Pipeline A. Never raises; records failure on the job row."""
    started = time.monotonic()
    candidate_id = str(uuid.uuid4())
    db = _db()
    try:
        def _set_job(status: str, error: str = "", cid: str | None = None):
            job = db.get(IngestionJob, job_id)
            if job:
                job.status = status
                job.error = error
                if cid:
                    job.candidate_id = cid
                db.commit()

        _set_job("parsing", cid=candidate_id)
        candidate = Candidate(
            id=candidate_id,
            source_filename=filename,
            parse_status="parsing",
        )
        db.add(candidate)

        # 1. Text extraction
        raw_text = doc_parser.extract_text(filename, data)
        candidate.raw_text = raw_text[:100000]
        candidate.parse_status = "extracting"
        db.commit()

        # 2. LLM structured extraction (validated against ResumeProfile)
        profile = resume_extractor.extract_resume(raw_text)

        c = profile.contact_info
        candidate.full_name = c.name or filename.rsplit(".", 1)[0]
        candidate.email = c.email
        candidate.phone = c.phone
        candidate.location = c.location
        candidate.current_title = (
            profile.work_history[0].role if profile.work_history else ""
        )
        candidate.seniority = profile.current_seniority
        candidate.years_experience = profile.total_years_experience
        candidate.profile_json = dump_json(profile.model_dump(mode="json"))
        candidate.parse_status = "embedding"
        db.commit()
        _set_job("embedding")

        # 3+4. Embed & index
        titles = [w.role for w in profile.work_history[:3]]
        text = embeddings.profile_text(profile.summary, titles, profile.skills)
        vector = embeddings.embed(text)
        terms = tokenize(" ".join(titles + profile.skills))
        get_store().upsert(
            candidate_id,
            vector,
            terms,
            {
                "location": candidate.location,
                "years_experience": candidate.years_experience,
                "seniority": candidate.seniority,
                "status": "available",
                "title": candidate.current_title,
                "skills": profile.skills[:40],
            },
        )

        candidate.parse_status = "ready"
        db.commit()
        _set_job("ready")
    except Exception as exc:  # noqa: BLE001
        logger.exception("resume ingestion failed for %s", filename)
        db.rollback()
        job = db.get(IngestionJob, job_id)
        cand = db.get(Candidate, candidate_id)
        if job:
            job.status, job.error = "failed", f"{type(exc).__name__}: {exc}"
        if cand:
            cand.parse_status, cand.parse_error = "failed", f"{type(exc).__name__}: {exc}"
        db.commit()
    finally:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        job = db.get(IngestionJob, job_id)
        if job:
            job.duration_ms = elapsed_ms
            db.commit()
        db.close()


def reindex_candidate(candidate_id: str) -> bool:
    """Re-embed + re-upsert an existing candidate (used after edits/model changes)."""
    db = _db()
    try:
        cand = db.get(Candidate, candidate_id)
        if not cand or cand.parse_status != "ready":
            return False
        profile = ResumeProfile.model_validate_json(cand.profile_json)
        titles = [w.role for w in profile.work_history[:3]]
        vector = embeddings.embed(embeddings.profile_text(profile.summary, titles, profile.skills))
        get_store().upsert(
            candidate_id, vector, tokenize(" ".join(titles + profile.skills)),
            {"location": cand.location, "years_experience": cand.years_experience,
             "seniority": cand.seniority, "status": cand.status, "title": cand.current_title},
        )
        return True
    finally:
        db.close()


def embed_jd(job_row_id: str) -> None:
    """Store nothing extra — JD vectors are computed at search time (cheap, single query)."""
    del job_row_id  # placeholder for future JD caching


def synthesize_match(job_id: str, candidate_id: str, jd: JDProfile, fused: float, anonymize: bool) -> None:
    """LLM fit narrative for one (job, candidate) pair. Advisory only."""
    db = _db()
    try:
        cand = db.get(Candidate, candidate_id)
        if not cand:
            return
        row = (
            db.query(MatchResult)
            .filter_by(job_id=job_id, candidate_id=candidate_id)
            .first()
        )
        if not row:
            scores = scoring.composite(fused, ResumeProfile.model_validate_json(cand.profile_json), jd)
            row = MatchResult(
                job_id=job_id, candidate_id=candidate_id,
                composite_score=scores["composite"], semantic_score=scores["semantic"],
                skill_score=scores["skill"], experience_score=scores["experience"],
            )
            db.add(row)
            db.commit()
        try:
            profile = ResumeProfile.model_validate_json(cand.profile_json)
            if anonymize:
                profile = anonymize_profile(profile)
            report: FitReport = llm_client.complete_structured(
                prompts.FIT_SYNTHESIS_PROMPT.format(
                    job_summary=dump_json(jd.model_dump(mode="json")),
                    candidate_profile=dump_json(profile.model_dump(mode="json")),
                ),
                FitReport,
            )
            row.llm_fit_score = report.fit_score
            row.strengths = dump_json(report.strengths)
            row.gaps = dump_json(report.gaps)
            row.synthesis_status = "done"
        except Exception as exc:  # noqa: BLE001
            logger.warning("synthesis failed for %s/%s: %s", job_id, candidate_id, exc)
            row.synthesis_status = "failed"
            row.summary = str(exc)[:500]
        db.commit()
    finally:
        db.close()


def delete_candidate_vectors(candidate_id: str) -> None:
    try:
        get_store().delete(candidate_id)
    except Exception:  # noqa: BLE001
        logger.exception("vector deletion failed for %s", candidate_id)


# ----------------------------------------------------------- reprocess failed

def reprocess_candidate(candidate_id: str) -> bool:
    """Re-run extraction + embedding for a single candidate by id.

    Returns True on success, False on failure or if candidate not found / no raw_text.
    """
    db = _db()
    try:
        cand = db.get(Candidate, candidate_id)
        if not cand:
            return False
        raw_text = cand.raw_text or ""
        if not raw_text.strip():
            logger.warning("no raw_text to reprocess for %s", candidate_id)
            return False
        try:
            # 1. Extract
            profile = resume_extractor.extract_resume(raw_text)
            c = profile.contact_info
            cand.full_name = c.name or cand.source_filename or cand.full_name
            cand.email = c.email or cand.email
            cand.phone = c.phone or cand.phone
            cand.location = c.location or cand.location
            cand.current_title = profile.work_history[0].role if profile.work_history else cand.current_title
            cand.seniority = profile.current_seniority
            cand.years_experience = profile.total_years_experience
            cand.profile_json = dump_json(profile.model_dump(mode="json"))
            cand.parse_status = "embedding"
            cand.parse_error = ""
            db.commit()

            # 2. Embed & index
            titles = [w.role for w in profile.work_history[:3]]
            text = embeddings.profile_text(profile.summary, titles, profile.skills)
            vector = embeddings.embed(text)
            terms = tokenize(" ".join(titles + profile.skills))
            get_store().upsert(
                candidate_id,
                vector,
                terms,
                {
                    "location": cand.location,
                    "years_experience": cand.years_experience,
                    "seniority": cand.seniority,
                    "status": "available",
                    "title": cand.current_title,
                    "skills": profile.skills[:40],
                },
            )

            cand.parse_status = "ready"
            db.commit()
            return True
        except Exception as exc:  # noqa: BLE001
            logger.exception("reprocess failed for %s: %s", candidate_id, exc)
            try:
                cand.parse_status = "failed"
                cand.parse_error = f"{type(exc).__name__}: {exc}"[:500]
                db.commit()
            except Exception:
                db.rollback()
            return False
    finally:
        db.close()


def reprocess_failed_all() -> None:
    """Re-run extraction for all candidates with parse_status == 'failed'."""
    db = _db()
    try:
        targets = [c.id for c in db.query(Candidate).filter(Candidate.parse_status == "failed").all()]
    finally:
        db.close()

    logger.info("reprocessing %d failed candidates", len(targets))
    for cid in targets:
        try:
            reprocess_candidate(cid)
        except Exception:  # noqa: BLE001
            logger.exception("reprocess loop failed for %s", cid)


def job_summary_for_search(jd: JobDescription) -> tuple[JDProfile, list[str]]:
    profile = JDProfile.model_validate_json(jd.jd_json) if jd.jd_json.strip() else JDProfile(title=jd.title)
    return profile, tokenize(" ".join([jd.title] + profile.mandatory_skills + profile.preferred_skills))
