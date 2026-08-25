"""FSD 4.3 — Deterministic composite scoring (authoritative rank order).

semantic_relevance x W_SEMANTIC + skill_coverage x W_SKILL + experience_fit x W_EXPERIENCE
LLM narrative is advisory only.
"""

import math

from app.config import settings
from app.schemas import JDProfile, ResumeProfile


def semantic_component(fused_score: float) -> float:
    return max(0.0, min(1.0, fused_score)) * settings.W_SEMANTIC


def skill_component(resume: ResumeProfile, jd: JDProfile) -> float:
    required = jd.mandatory_skills
    if not required:
        return float(settings.W_SKILL)
    have = set(resume.skills)
    matched = sum(1 for s in required if _skill_hit(s, have))
    return (matched / len(required)) * settings.W_SKILL


def experience_component(years: int, jd: JDProfile) -> float:
    """Asymmetric alignment: mild taper above requirement, steep below."""
    target = max(jd.min_years_experience, 2)
    if years >= target:
        sigma = max(4.0, target * 1.5)
        fit = math.exp(-((years - target) ** 2) / (2 * sigma**2))
    else:
        sigma = max(1.5, target * 0.5)
        fit = math.exp(-((target - years) ** 2) / (2 * sigma**2))
    return fit * settings.W_EXPERIENCE


def composite(fused: float, resume: ResumeProfile, jd: JDProfile) -> dict[str, float]:
    sem = semantic_component(fused)
    skill = skill_component(resume, jd)
    exp = experience_component(resume.total_years_experience, jd)
    return {
        "semantic": round(sem, 2),
        "skill": round(skill, 2),
        "experience": round(exp, 2),
        "composite": round(sem + skill + exp, 2),
    }


def _skill_hit(required: str, have: set[str]) -> bool:
    req = required.strip().lower()
    if req in have:
        return True
    # token containment handles variants: "k8s" vs "kubernetes", "node.js" vs "nodejs"
    req_norm = req.replace(".", "").replace("-", "")
    for candidate_skill in have:
        norm = candidate_skill.replace(".", "").replace("-", "")
        if req_norm == norm or (len(req_norm) > 3 and req_norm in norm):
            return True
    return False
