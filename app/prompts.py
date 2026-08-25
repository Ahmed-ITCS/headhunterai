RESUME_EXTRACTION_PROMPT = """You are a precise resume-to-JSON extraction engine.
Convert the resume text below into JSON matching EXACTLY this schema (output ONLY raw JSON, no markdown fences, no commentary):

{{
  "contact_info": {{"name": str, "email": str, "phone": str, "location": str, "linkedin_url": str, "other_urls": [str]}},
  "summary": str,
  "work_history": [{{"company": str, "role": str, "start_date": "YYYY-MM or YYYY or ''", "end_date": "YYYY-MM or YYYY or 'present' or ''", "responsibilities": [str], "key_achievements": [str], "technologies": [str]}}],
  "skills": [str],
  "education": [{{"institution": str, "degree": str, "field_of_study": str, "graduation_year": int|null}}],
  "certifications": [str],
  "languages": [str],
  "current_seniority": "intern"|"junior"|"mid"|"senior"|"staff"|"lead"|"principal"
}}

Rules:
- NEVER invent data. If a field is absent in the text, use "" / [] / null.
- Copy names of companies/roles/skills verbatim from the text.
- Do NOT output total_years_experience; it is computed elsewhere.
- current_seniority: infer only from the most recent role title.

RESUME TEXT:
---
{resume_text}
---"""

JD_PARSE_PROMPT = """You are a precise job-description-to-JSON parsing engine.
Parse the job description into JSON matching EXACTLY this schema (output ONLY raw JSON, no markdown fences):

{{
  "title": str,
  "company": str,
  "location": str,
  "remote_policy": "onsite"|"hybrid"|"remote"|"unspecified",
  "seniority": "intern"|"junior"|"mid"|"senior"|"staff"|"lead"|"principal",
  "min_years_experience": int,
  "mandatory_skills": [str],
  "preferred_skills": [str],
  "domain_context": str,
  "responsibilities": [str],
  "nice_to_have_certifications": [str],
  "compensation_range": str
}}

Rules:
- NEVER invent requirements. Only skills explicitly demanded go in mandatory_skills; soft/nice-to-have wording goes to preferred_skills.
- If min years is not stated, use 0.

JOB DESCRIPTION:
---
{jd_text}
---"""

FIT_SYNTHESIS_PROMPT = """You are an expert technical recruiter evaluating one candidate against a job.
Base your analysis STRICTLY on the two structured profiles provided. Never invent facts about either side.

Return ONLY raw JSON matching:
{{
  "fit_score": float between 0 and 100,
  "strengths": [2 or 3 short strings — concrete reasons this candidate fits],
  "gaps": [up to 5 short strings — concrete things the candidate lacks vs the JD]
}}

Scoring guidance for fit_score: strong overlap on mandatory skills + experience >= requirement => 75+;
partial overlap => 40-74; weak overlap => below 40. Be honest; do not inflate scores.

JOB: {job_summary}

CANDIDATE PROFILE: {candidate_profile}"""

REPAIR_SUFFIX = """

Your previous output was invalid for this reason: {error}
Previous output:
{previous}
Re-output ONLY corrected raw JSON matching the schema exactly."""
