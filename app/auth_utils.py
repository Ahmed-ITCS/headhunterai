"""Session-based HR authentication: hashing, verification tokens, role helpers."""

import hashlib
import hmac
import os
import uuid

from fastapi import Request
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy.orm import Session

from app.config import settings
from app.models import HrAccount

_SESSION_KEY = "uid"
_VERIFY_SALT = "email-verify"

_serializer = URLSafeTimedSerializer(settings.APP_SECRET_KEY, salt=_VERIFY_SALT)

# ---------------------------------------------------------------- passwords

def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return f"pbkdf2${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _scheme, salt_hex, digest_hex = stored.split("$")
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), 200_000)
        return hmac.compare_digest(actual, expected)
    except (ValueError, AttributeError):
        return False


# ---------------------------------------------------------------- session

def sign_in(request: Request, user: HrAccount) -> None:
    request.session[_SESSION_KEY] = user.id


def sign_out(request: Request) -> None:
    request.session.pop(_SESSION_KEY, None)


def get_user(request: Request, db: Session) -> HrAccount | None:
    uid = request.session.get(_SESSION_KEY)
    return db.get(HrAccount, uid) if uid else None


def current_user(request: Request) -> HrAccount | None:
    """Lookup used by the auth middleware; result cached on request.state."""
    cached = getattr(request.state, "_user_cache", ...)
    if cached is not ...:
        return cached
    from app.database import SessionLocal

    with SessionLocal() as db:
        user = get_user(request, db)
    request.state._user_cache = user
    return user


# ------------------------------------------------------- email verification

def make_verify_token(email: str) -> str:
    return _serializer.dumps(email)


def read_verify_token(token: str) -> str | None:
    """Returns the email if the token is valid and < 24h old."""
    try:
        email = _serializer.loads(token, max_age=settings.VERIFY_TOKEN_MAX_AGE)
        return email if isinstance(email, str) else None
    except BadSignature:
        return None


def create_account(email: str, password: str) -> HrAccount:
    """New registrations start unverified; login is blocked until verified."""
    from app.database import SessionLocal

    with SessionLocal() as db:
        if db.query(HrAccount).filter_by(email=email.lower()).first():
            raise ValueError("An account with this email already exists.")
        user = HrAccount(
            id=str(uuid.uuid4()), email=email.lower(),
            password_hash=hash_password(password), role="hr", is_verified=False,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user


def seed_account_from_env() -> None:
    """Seed/upgrade the .env account as a verified admin."""
    import logging

    from app.config import settings
    from app.database import SessionLocal, init_db

    init_db()
    email, password = settings.HH_ADMIN_EMAIL.strip(), settings.HH_ADMIN_PASSWORD
    if not email or not password:
        return
    email = email.lower()
    with SessionLocal() as db:
        user = db.query(HrAccount).filter_by(email=email).first()
        if not user:
            user = db.query(HrAccount).filter(HrAccount.role == "admin").order_by(HrAccount.email.asc()).first()
        if not user:
            user = HrAccount(
                id=str(uuid.uuid4()),
                email=email,
            )
            db.add(user)

        user.email = email
        user.password_hash = hash_password(password)
        user.role = "admin"
        user.is_verified = True
        user.is_blocked = False
        db.commit()
        logging.getLogger("uvicorn.error").info("admin account ready: %s", email)
