"""PII anonymization toggle (FSD NFR: data privacy)."""

import re

from app.schemas import ResumeProfile

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_PHONE = re.compile(r"(?:\+?\d[\d\s().-]{7,}\d)")
_URL = re.compile(r"https?://\S+|www\.\S+")


def anonymize_profile(profile: ResumeProfile) -> ResumeProfile:
    """Return a copy with PII replaced by placeholders; skills/history preserved."""
    clone = profile.model_copy(deep=True)
    c = clone.contact_info
    if c.name:
        first_initial, _, _ = c.name.partition(" ")
        c.name = f"{first_initial[:1]}***"
    if c.email:
        domain = c.email.split("@")[-1] if "@" in c.email else "***"
        c.email = f"***@{domain}"
    if c.phone:
        c.phone = f"***{c.phone[-4:]}" if len(c.phone) >= 4 else "***"
    c.linkedin_url = ""
    c.other_urls = []
    if clone.summary:
        clone.summary = _URL.sub("[url]", _EMAIL.sub("[email]", _PHONE.sub("[phone]", clone.summary)))
    return clone


def anonymize_text(text: str) -> str:
    text = _EMAIL.sub("[email]", text)
    text = _PHONE.sub("[phone]", text)
    return _URL.sub("[url]", text)
