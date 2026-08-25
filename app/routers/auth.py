"""Register (with email verification) / login / logout for HR users."""

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.auth_utils import (
    create_account,
    current_user,
    make_verify_token,
    read_verify_token,
    sign_in,
    sign_out,
    verify_password,
)
from app.config import BASE_DIR, settings
from app.database import SessionLocal
from app.email_service import send_email
from app.models import HrAccount

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
router = APIRouter(tags=["auth"])


def _render(request: Request, template: str, ctx: dict, status: int = 200) -> HTMLResponse:
    ctx.setdefault("app_name", settings.APP_NAME)
    return templates.TemplateResponse(request, template, ctx, status_code=status)


@router.get("/register", response_class=HTMLResponse)
def register_page(request: Request):
    if current_user(request):
        return RedirectResponse("/", status_code=303)
    return _render(request, "register.html", {})


@router.post("/register")
def register(request: Request, email: str = Form(...), password: str = Form(...),
             confirm: str = Form(...)):
    email = email.strip()
    error = None
    if "@" not in email or "." not in email.split("@")[-1]:
        error = "Enter a valid email address."
    elif len(password) < 8:
        error = "Password must be at least 8 characters."
    elif password != confirm:
        error = "Passwords do not match."
    if not error:
        try:
            user = create_account(email, password)
        except ValueError as exc:
            error = str(exc)
    if error:
        return _render(request, "register.html", {"error": error, "email": email}, status=400)

    token = make_verify_token(user.email)
    link = f"{settings.APP_BASE_URL}/verify/{token}"
    mode = send_email(
        user.email,
        "Verify your HeadHunter AI account",
        f"Welcome to HeadHunter AI!\n\nConfirm your email address to activate your HR account:\n{link}\n\n"
        f"This link expires in 24 hours.\n\nIf you didn't register, ignore this email.",
    )
    return _render(request, "verify_sent.html", {"email": user.email, "mode": mode})


@router.get("/verify/{token}", response_class=HTMLResponse)
def verify(request: Request, token: str):
    email = read_verify_token(token)
    if not email:
        return _render(request, "verify_result.html", {
            "ok": False, "message": "This verification link is invalid or has expired (links last 24 hours)."
        }, status=400)
    with SessionLocal() as db:
        user = db.query(HrAccount).filter_by(email=email.lower()).first()
        if not user:
            return _render(request, "verify_result.html", {
                "ok": False, "message": "Account no longer exists."
            }, status=404)
        user.is_verified = True
        db.commit()
    return _render(request, "verify_result.html", {
        "ok": True, "message": "Email verified! Your HR account is active — you can sign in now.",
    })


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if current_user(request):
        return RedirectResponse("/", status_code=303)
    return _render(request, "login.html", {"next": request.query_params.get("next", "/")})


@router.post("/login")
def login(request: Request, email: str = Form(...), password: str = Form(...),
          next: str = Form("/")):
    with SessionLocal() as db:
        user = db.query(HrAccount).filter_by(email=email.strip().lower()).first()
        ok = bool(user and verify_password(password, user.password_hash))
        if ok and user.is_blocked:
            return _render(request, "login.html", {
                "error": "This account has been blocked. Contact your administrator.",
                "email": email, "next": next,
            }, status=403)
        if ok and not user.is_verified:
            token = make_verify_token(user.email)
            link = f"{settings.APP_BASE_URL}/verify/{token}"
            send_email(
                user.email, "Verify your HeadHunter AI account",
                f"Activate your HR account:\n{link}\n\nThe link expires in 24 hours.",
            )
            return _render(request, "verify_sent.html", {"email": user.email, "mode": "resent"}, status=403)
        if ok and user.role == "admin":
            pass  # admin flag handled by nav/admin routes
    if not ok:
        return _render(
            request, "login.html",
            {"error": "Invalid email or password.", "email": email, "next": next},
            status=401,
        )
    sign_in(request, user)
    safe_next = next if next.startswith("/") and not next.startswith("//") else "/"
    return RedirectResponse(safe_next, status_code=303)


@router.post("/logout")
def logout(request: Request):
    sign_out(request)
    return RedirectResponse("/login", status_code=303)
