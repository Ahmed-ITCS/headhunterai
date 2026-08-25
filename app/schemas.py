"""Canonical schemas. Every LLM output is validated against these before persisting."""

from typing import Literal

from pydantic import BaseModel, Field, field_validator

Seniority = Literal["intern", "junior", "mid", "senior", "staff", "lead", "principal"]


class ContactInfo(BaseModel):
    name: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""
    linkedin_url: str = ""
    other_urls: list[str] = Field(default_factory=list)

    @field_validator("email")
    @classmethod
    def _email_shape(cls, v: str) -> str:
        return v.strip() if "@" in v else ""


class WorkExperience(BaseModel):
    company: str = ""
    role: str = ""
    start_date: str = ""  # YYYY-MM or YYYY; free text tolerated but normalized best-effort
    end_date: str = ""  # empty/"present" => current
    responsibilities: list[str] = Field(default_factory=list)
    key_achievements: list[str] = Field(default_factory=list)
    technologies: list[str] = Field(default_factory=list)


class Education(BaseModel):
    institution: str = ""
    degree: str = ""
    field_of_study: str = ""
    graduation_year: int | None = None


class ResumeProfile(BaseModel):
    """FSD 4.1 canonical resume schema."""

    contact_info: ContactInfo = Field(default_factory=ContactInfo)
    summary: str = ""
    work_history: list[WorkExperience] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)  # normalized, lowercase on ingest
    education: list[Education] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    total_years_experience: int = 0  # computed deterministically from dates, not trusted from LLM
    current_seniority: Seniority = "mid"

    @field_validator("skills", "certifications", "languages", mode="before")
    @classmethod
    def _normalize_list(cls, v):
        if isinstance(v, str):
            return [s.strip().lower() for s in v.split(",") if s.strip()]
        if isinstance(v, list):
            return [str(s).strip().lower() for s in v if str(s).strip()]
        return []


class JDProfile(BaseModel):
    """FSD Pipeline B parsed job description."""

    title: str = ""
    company: str = ""
    location: str = ""
    remote_policy: Literal["onsite", "hybrid", "remote", "unspecified"] = "unspecified"
    seniority: Seniority = "mid"
    min_years_experience: int = 0
    mandatory_skills: list[str] = Field(default_factory=list)
    preferred_skills: list[str] = Field(default_factory=list)
    domain_context: str = ""
    responsibilities: list[str] = Field(default_factory=list)
    nice_to_have_certifications: list[str] = Field(default_factory=list)
    compensation_range: str = ""

    @field_validator("mandatory_skills", "preferred_skills", "nice_to_have_certifications", mode="before")
    @classmethod
    def _normalize_list(cls, v):
        if isinstance(v, str):
            return [s.strip().lower() for s in v.split(",") if s.strip()]
        if isinstance(v, list):
            return [str(s).strip().lower() for s in v if str(s).strip()]
        return []


class FitReport(BaseModel):
    """FSD 4.3 LLM synthesis output (advisory; ranking uses deterministic composite)."""

    fit_score: float = Field(ge=0, le=100)
    strengths: list[str] = Field(min_length=2, max_length=3)
    gaps: list[str] = Field(max_length=5)


class SearchFilters(BaseModel):
    location_contains: str | None = None
    min_years_experience: int | None = None
    max_years_experience: int | None = None
    seniority: str | None = None
    status: str = "available"
