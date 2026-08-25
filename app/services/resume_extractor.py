"""Resume text -> ResumeProfile. Experience years computed deterministically."""

import logging
import re
from datetime import date

from app.prompts import RESUME_EXTRACTION_PROMPT
from app.schemas import ResumeProfile
from app.services.llm_client import complete_structured

logger = logging.getLogger("hh.resume")

_MONTHS = {
    m.lower(): i
    for i, m in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"],
        start=1,
    )
}
_DATE_RE = re.compile(r"^(?:(\d{4})[-/](\d{1,2})?|(\d{1,2})[-/](\d{4}))$")
_PRESENT = {"present", "current", "now", "till date", "ongoing", ""}


def extract_resume(raw_text: str) -> ResumeProfile:
    profile: ResumeProfile = complete_structured(
        RESUME_EXTRACTION_PROMPT.format(resume_text=raw_text[:24000]), ResumeProfile
    )
    profile.total_years_experience = _compute_years(profile)
    return profile


def _parse_date(value: str) -> tuple[int, int] | None:
    v = value.strip().lower()
    if not v or v in _PRESENT:
        return None
    if re.fullmatch(r"\d{4}", v):
        return int(v), 12
    m = _DATE_RE.match(v.replace(" ", ""))
    if not m:
        # e.g. "mar 2021"
        parts = v.split()
        if len(parts) == 2 and parts[0][:3] in _MONTHS and parts[1].isdigit():
            return int(parts[1]), _MONTHS[parts[0][:3]]
        return None
    y1, m1, y2, m2 = m.groups()
    if y1:
        month = min(int(m1 or 12), 12) if m1 else 12
        return int(y1), month
    return int(y2), min(int(m1), 12) if m1 else 12


def _to_months(point: tuple[int, int], ref: tuple[int, int]) -> int:
    return point[0] * 12 + point[1]


def _compute_years(profile: ResumeProfile) -> int:
    today = (date.today().year, date.today().month)
    spans: list[tuple[int, int]] = []
    for job in profile.work_history:
        start = _parse_date(job.start_date)
        if not start:
            continue
        end = _parse_date(job.end_date)
        end = end or today
        if end < start:
            end = start
        spans.append((start[0] * 12 + start[1], end[0] * 12 + end[1]))

    if not spans:
        return 0

    # merge overlapping spans so concurrent roles aren't double-counted
    spans.sort()
    merged = [spans[0]]
    for s, e in spans[1:]:
        ls, le = merged[-1]
        if s <= le:
            merged[-1] = (ls, max(le, e))
        else:
            merged.append((s, e))

    total_months = sum(e - s for s, e in merged)
    return max(0, round(total_months / 12))
