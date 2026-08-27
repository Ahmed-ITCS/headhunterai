"""JD text -> JDProfile. Uses OpenRouter when configured, heuristic parser otherwise."""

from app.config import settings
from app.prompts import JD_PARSE_PROMPT
from app.schemas import JDProfile
from app.services.llm_client import complete_structured

_KNOWN_SKILLS = [
    "python", "java", "javascript", "typescript", "go", "rust", "c++", "c#", "ruby", "php",
    "kotlin", "swift", "scala", "sql", "nosql", "react", "vue", "angular", "next.js", "node.js",
    "django", "flask", "fastapi", "spring", ".net", "rails", "graphql", "rest",
    "aws", "gcp", "azure", "docker", "kubernetes", "terraform", "ansible", "jenkins",
    "ci/cd", "linux", "git", "postgresql", "mysql", "mongodb", "redis", "kafka", "rabbitmq",
    "elasticsearch", "spark", "airflow", "snowflake", "dbt", "hadoop", "tableau", "power bi",
    "tensorflow", "pytorch", "scikit-learn", "pandas", "numpy", "llm", "nlp", "langchain",
    "machine learning", "deep learning", "data engineering", "etl", "microservices",
    "system design", "agile", "scrum", "jira", "figma", "selenium", "cypress", "playwright",
]
_YEARS_RE = __import__("re").compile(r"(\d+)\+?\s*(?:to\s*\d+\s*)?years?", __import__("re").I)


def parse_jd(raw_text: str) -> JDProfile:
    if settings.openrouter_api_key_value:
        return complete_structured(JD_PARSE_PROMPT.format(jd_text=raw_text[:16000]), JDProfile)
    return _heuristic_parse(raw_text)


def _heuristic_parse(raw_text: str) -> JDProfile:
    """Offline fallback so the pipeline works without an API key (dev/demo mode)."""
    import re

    lines = [l.strip() for l in raw_text.splitlines() if l.strip()]
    text_lower = raw_text.lower()
    title = ""
    for line in lines[:6]:
        if len(line) < 80 and not line.lower().startswith(("about", "we ", "our ", "job")):
            title = line.strip("-• ").rstrip(",.")
            break
    found = []
    for skill in _KNOWN_SKILLS:
        if re.search(rf"(?<![\w]){re.escape(skill)}(?![\w])", text_lower):
            found.append(skill)
    years_match = _YEARS_RE.search(raw_text)
    min_years = int(years_match.group(1)) if years_match else 0
    remote = "remote" if "remote" in text_lower else ("hybrid" if "hybrid" in text_lower else "unspecified")
    return JDProfile(
        title=title or "Untitled role",
        location="",
        remote_policy=remote,
        seniority="senior" if min_years >= 5 else ("mid" if min_years >= 2 else "junior"),
        min_years_experience=min_years,
        mandatory_skills=found,
        domain_context="(parsed offline — set OPENROUTER_API_KEY for full parsing)",
    )
