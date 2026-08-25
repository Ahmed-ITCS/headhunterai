"""Import candidates from the existing QuickTalent Airtable base.

Per record:
- dedupe on `airtable:{record_id}` source id (re-runs only import new/updated rows)
- download the Resume attachment and extract raw text (stored for later LLM reprocessing)
- build a ResumeProfile from structured columns; upgrade it via LLM extraction
  of the resume text when an OpenRouter key is configured
- embed + index into the vector store; status tracked in IngestionJob rows so the
  existing upload-page monitor shows live progress
"""

import datetime as dt
import logging
import re
import time

import httpx

from app.config import settings as cfg
from app.database import SessionLocal, dump_json, load_json
from app.models import Candidate, IngestionJob
from app.schemas import ContactInfo, Education, ResumeProfile, WorkExperience
from app.services import doc_parser, embeddings, resume_extractor
from app.services.vector_store import get_store, tokenize

logger = logging.getLogger("hh.airtable")

_API = "https://api.airtable.com/v0"
_SOURCE_PREFIX = "airtable:"
_WATERMARK_KEY = "airtable_last_sync_started"


class AirtableConfigError(RuntimeError):
    pass


def _headers() -> dict:
    if not cfg.AIRTABLE_API_KEY or not cfg.AIRTABLE_BASE_ID:
        raise AirtableConfigError(
            "AIRTABLE_API_KEY / AIRTABLE_BASE_ID not set. Copy them from hrportal/.env."
        )
    return {"Authorization": f"Bearer {cfg.AIRTABLE_API_KEY}"}


def list_candidate_records(since_iso: str | None = None) -> list[dict]:
    """Fetch records, optionally only those modified after `since_iso` (UTC ISO)."""
    records, offset = [], None
    with httpx.Client(timeout=30) as client:
        while True:
            params: dict = {"pageSize": 100}
            if offset:
                params["offset"] = offset
            if since_iso:
                params["filterByFormula"] = f"IS_AFTER(LAST_MODIFIED_TIME(), '{since_iso}')"
            resp = client.get(
                f"{_API}/{cfg.AIRTABLE_BASE_ID}/{cfg.AIRTABLE_CANDIDATES_TABLE}",
                headers=_headers(), params=params,
            )
            if resp.status_code >= 400 and since_iso:
                logger.warning("filtered sync failed (%s); falling back to full fetch", resp.status_code)
                since_iso = None
                continue
            resp.raise_for_status()
            data = resp.json()
            records.extend(data.get("records", []))
            offset = data.get("offset")
            if not offset:
                break
    return records


def _get_watermark(db) -> str | None:
    from app.models import SyncState

    row = db.get(SyncState, _WATERMARK_KEY)
    return row.value if row else None


def _set_watermark(db, iso_value: str) -> None:
    from app.models import SyncState

    row = db.get(SyncState, _WATERMARK_KEY)
    if not row:
        row = SyncState(key=_WATERMARK_KEY)
        db.add(row)
    row.value = iso_value
    db.commit()


def sync_once() -> dict:
    """One incremental Airtable → index cycle.

    First run (no watermark): imports everything. Subsequent runs fetch only
    records modified since the previous cycle started. The watermark is set to
    the cycle START time so anything changed mid-cycle is re-fetched next time
    (at-least-once; imports are idempotent).
    """
    started = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    db = SessionLocal()
    try:
        raw = _get_watermark(db)
        watermark = dt.datetime.fromisoformat(raw) if raw else None
        db.close()
        records = list_candidate_records(since_iso=watermark.isoformat() if watermark else None)
        ready = sum(1 for r in records if import_record(r, use_llm=bool(cfg.OPENROUTER_API_KEY)) == "ready")

        db = SessionLocal()
        _set_watermark(db, started)
        result = {
            "fetched": len(records),
            "ready": ready,
            "failed": len(records) - ready,
            "incremental": watermark is not None,
            "watermark": started.isoformat(),
        }
        logger.info("airtable sync: %s", result)
        return result
    finally:
        db.close()


def _clean(value) -> str:
    """Strip control chars / unpaired surrogates that break SQLite + embeddings."""
    return (
        str(value or "")
        .encode("utf-8", errors="replace")
        .decode("utf-8")
        .strip()
    )


def _parse_years(raw) -> int:
    """'3-5 Years' -> 3, '5+' -> 5, 'Fresher' -> 0."""
    if isinstance(raw, (int, float)):
        return int(raw)
    m = re.search(r"(\d+)", str(raw or ""))
    return int(m.group(1)) if m else 0


def _split_skills(raw) -> list[str]:
    if isinstance(raw, list):
        parts = [str(s) for s in raw]
    else:
        parts = re.split(r"[;,]", str(raw or ""))
    out = []
    for p in parts:
        s = _clean(p).rstrip(".").lower()
        if s:
            out.append(s)
    return sorted(set(out))


def _map_status(raw) -> str:
    v = str(raw or "").lower()
    if "employ" in v and "un" not in v:
        return "hired"
    if "closed" in v or "archived" in v:
        return "archived"
    return "available"


def _attachment(record_fields: dict) -> tuple[str, bytes] | None:
    """Return (filename, bytes) of the first resume attachment, if any."""
    value = record_fields.get(cfg.AIR_RESUME)
    items = value if isinstance(value, list) else []
    for item in items:
        url = item.get("url")
        if not url:
            continue
        try:
            resp = httpx.get(url, timeout=60, follow_redirects=True)
            resp.raise_for_status()
            return item.get("filename") or "resume.pdf", resp.content
        except Exception as exc:  # noqa: BLE001
            logger.warning("attachment download failed (%s): %s", item.get("filename"), exc)
    # plain URL fallback
    if isinstance(value, str) and value.startswith(("http://", "https://")):
        try:
            resp = httpx.get(value, timeout=60, follow_redirects=True)
            resp.raise_for_status()
            name = value.rsplit("/", 1)[-1].split("?")[0] or "resume.pdf"
            return name, resp.content
        except Exception as exc:  # noqa: BLE001
            logger.warning("resume URL download failed: %s", exc)
    return None


def _structured_profile(f: dict) -> ResumeProfile:
    years = _parse_years(f.get(cfg.AIR_YEARS_EXPERIENCE))
    title = _clean(f.get(cfg.AIR_JOB_TITLE))
    employer = _clean(f.get(cfg.AIR_LAST_EMPLOYER))
    skills = _split_skills(f.get(cfg.AIR_SKILLS))
    history = [WorkExperience(company=employer, role=title)] if (employer or title) else []
    domain = _clean(f.get(cfg.AIR_FIELD_DOMAIN))
    summary_parts = [p for p in [
        title and f"{title}" + (f" at {employer}" if employer else ""),
        domain and f"Domain: {domain}",
        f"Experience: around {years} years." if years else "",
    ] if p]
    return ResumeProfile(
        contact_info=ContactInfo(
            name=_clean(f.get(cfg.AIR_NAME)),
            email=_clean(f.get(cfg.AIR_EMAIL)),
            phone=_clean(f.get(cfg.AIR_PHONE)),
            location=_clean(f.get(cfg.AIR_LOCATION)),
            linkedin_url=_clean(f.get(cfg.AIR_LINKEDIN)),
        ),
        summary=". ".join(summary_parts),
        work_history=history,
        skills=skills,
        education=[],
        total_years_experience=years,
        current_seniority="senior" if years >= 5 else ("mid" if years >= 2 else "junior"),
    )


def _index(candidate_id: str, profile: ResumeProfile, status: str) -> None:
    titles = [w.role for w in profile.work_history[:3]]
    vector = embeddings.embed(embeddings.profile_text(profile.summary, titles, profile.skills))
    get_store().upsert(
        candidate_id, vector, tokenize(" ".join(titles + profile.skills)),
        {
            "location": profile.contact_info.location,
            "years_experience": profile.total_years_experience,
            "seniority": profile.current_seniority,
            "status": status,
            "title": titles[0] if titles else "",
            "skills": profile.skills[:40],
        },
    )


def _apply_profile(candidate: Candidate, profile: ResumeProfile, status: str) -> None:
    c = profile.contact_info
    candidate.full_name = c.name or candidate.full_name
    candidate.email = c.email or candidate.email
    candidate.phone = c.phone or candidate.phone
    candidate.location = c.location or candidate.location
    candidate.current_title = profile.work_history[0].role if profile.work_history else ""
    candidate.seniority = profile.current_seniority
    candidate.years_experience = profile.total_years_experience
    candidate.status = status
    candidate.profile_json = dump_json(profile.model_dump(mode="json"))
    candidate.parse_status = "ready"


def import_record(record: dict, use_llm: bool) -> str:
    """Process one Airtable record through the pipeline. Returns final job status."""
    rec_id = record["id"]
    f = record.get("fields") or {}
    name = _clean(f.get(cfg.AIR_NAME)) or rec_id
    started = time.monotonic()
    db = SessionLocal()
    try:

        def _reset_job() -> IngestionJob:
            jid = f"air-{rec_id}"
            job = db.get(IngestionJob, jid)
            if job:  # re-import: reuse the row instead of violating the PK
                job.status, job.error, job.duration_ms = "queued", "", None
            else:
                job = IngestionJob(id=jid, filename=f"{name} (Airtable)", status="queued")
                db.add(job)
            return job

        job = _reset_job()

        # Dedupe by primary key: candidate id == Airtable record id
        candidate = db.get(Candidate, rec_id)
        if candidate:
            logger.info("re-importing %s (updating in place)", name)
        else:
            candidate = Candidate(id=rec_id, source_filename=f"{_SOURCE_PREFIX}{rec_id}")
        candidate.raw_text = _clean(candidate.raw_text or "")

        # 1. Download resume attachment + extract text when present
        att = _attachment(f)
        if att:
            job.status = "parsing"
            candidate.parse_status = "parsing"
            db.commit()
            filename, blob = att
            try:
                text = doc_parser.extract_text(filename, blob)
                candidate.raw_text = _clean(
                    (candidate.raw_text + "\n" + text)[:100000]
                ).strip()
                candidate.source_filename = f"{_SOURCE_PREFIX}{rec_id}:{_clean(filename)}"
            except Exception as exc:  # noqa: BLE001
                logger.info("text extraction skipped for %s: %s", name, exc)

        # 2. Build profile: structured fields always; LLM upgrade when possible
        profile = _structured_profile(f)
        llm_error = ""
        if use_llm and candidate.raw_text:
            job.status = "extracting"
            db.commit()
            try:
                extracted = resume_extractor.extract_resume(candidate.raw_text)
                profile = _merge_profiles(extracted, profile)
            except Exception as exc:  # noqa: BLE001
                logger.warning("LLM extraction unavailable for %s: %s", name, exc)
                llm_error = f"{type(exc).__name__}: {exc}"

        status = _map_status(f.get(cfg.AIR_STATUS))
        _apply_profile(candidate, profile, status)
        db.add(candidate)

        # 3. Embed + index
        job.status = "embedding"
        db.commit()
        _index(candidate.id, profile, status)

        job.status = "ready"
        job.candidate_id = candidate.id
        job.duration_ms = int((time.monotonic() - started) * 1000)
        job.error = llm_error[:500]
        db.commit()
        return "ready"
    except Exception as exc:  # noqa: BLE001
        logger.exception("airtable import failed for %s", name)
        db.rollback()
        job = db.get(IngestionJob, f"air-{rec_id}")
        cand = db.query(Candidate).filter_by(source_filename=f"{_SOURCE_PREFIX}{rec_id}").first()
        if job:
            job.status, job.error = "failed", f"{type(exc).__name__}: {exc}"
        if cand:
            cand.parse_status, cand.parse_error = "failed", f"{type(exc).__name__}: {exc}"
        db.commit()
        return "failed"
    finally:
        db.close()


def _merge_profiles(llm: ResumeProfile, base: ResumeProfile) -> ResumeProfile:
    """LLM extraction wins where it found data; structured columns fill gaps."""
    merged = llm.model_copy(deep=True)
    b = base.contact_info
    if not merged.contact_info.name:
        merged.contact_info.name = b.name
    if not merged.contact_info.email:
        merged.contact_info.email = b.email
    if not merged.contact_info.phone:
        merged.contact_info.phone = b.phone
    if not merged.contact_info.location:
        merged.contact_info.location = b.location
    if not merged.skills:
        merged.skills = base.skills
    else:
        known = set(merged.skills)
        merged.skills += [s for s in base.skills if s not in known]
    if merged.total_years_experience == 0:
        merged.total_years_experience = base.total_years_experience
    return merged


def run_import(limit: int | None = None) -> dict:
    """Synchronous bulk import entrypoint (runs in background task from API)."""
    records = list_candidate_records()
    if limit:
        records = records[:limit]
    ok = sum(1 for r in records if import_record(r, use_llm=bool(cfg.OPENROUTER_API_KEY)) == "ready")
    logger.info("airtable import finished: %d/%d ready", ok, len(records))
    return {"imported": len(records), "ready": ok}


def imported_record_ids() -> set[str]:
    with SessionLocal() as s:
        rows = (
            s.query(Candidate.source_filename)
            .filter(Candidate.source_filename.like(f"{_SOURCE_PREFIX}%"))
            .all()
        )
    return {r[0][len(_SOURCE_PREFIX):].split(":")[0] for r in rows}
