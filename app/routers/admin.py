"""Admin console: manage HR accounts (verify / block / unblock / delete)."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.auth_utils import current_user
from app.config import BASE_DIR, settings
from app.database import SessionLocal
from app.models import Candidate, HrAccount, IngestionJob, JobDescription

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
router = APIRouter(prefix="/admin", tags=["admin"])


def _admin(request: Request) -> HrAccount | RedirectResponse | None:
    user = current_user(request)
    if not user or user.role != "admin":
        return None
    return user


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse)
def overview(request: Request):
    me = _admin(request)
    if not me:
        return templates.TemplateResponse(
            request, "error.html",
            {"code": 403, "message": "Admin access required.", "app_name": settings.APP_NAME},
            status_code=403,
        )
    with SessionLocal() as s:
        stats = {
            "hr_accounts": s.query(HrAccount).count(),
            "pending": s.query(HrAccount).filter(HrAccount.is_verified.is_(False)).count(),
            "blocked": s.query(HrAccount).filter(HrAccount.is_blocked.is_(True)).count(),
            "candidates": s.query(Candidate).count(),
            "ready": s.query(Candidate).filter(Candidate.parse_status == "ready").count(),
            "failed": s.query(Candidate).filter(Candidate.parse_status == "failed").count(),
            "jobs": s.query(JobDescription).count(),
        }
        accounts = s.query(HrAccount).order_by(HrAccount.created_at.desc()).all()
        recent_jobs = s.query(IngestionJob).order_by(IngestionJob.created_at.desc()).limit(10).all()
    return templates.TemplateResponse(request, "admin.html", {
        "me": me, "stats": stats, "accounts": accounts,
        "recent_jobs": recent_jobs, "app_name": settings.APP_NAME,
        "llm_configured": bool(settings.openrouter_api_key_value),
    })


ACTIONS = {"verify", "block", "unblock", "delete"}


@router.post("/accounts/{account_id}/{action}")
def account_action(request: Request, account_id: str, action: str):
    me = _admin(request)
    if not me:
        return templates.TemplateResponse(
            request, "error.html",
            {"code": 403, "message": "Admin access required.", "app_name": settings.APP_NAME},
            status_code=403,
        )
    if action not in ACTIONS or account_id == me.id:
        return RedirectResponse("/admin", status_code=303)  # can't act on yourself
    with SessionLocal() as s:
        target = s.get(HrAccount, account_id)
        if target and target.role != "admin":  # env admin is untouchable
            if action == "verify":
                target.is_verified = True
            elif action == "block":
                target.is_blocked = True
            elif action == "unblock":
                target.is_blocked = False
            elif action == "delete":
                s.delete(target)
        s.commit()
    return RedirectResponse("/admin", status_code=303)
