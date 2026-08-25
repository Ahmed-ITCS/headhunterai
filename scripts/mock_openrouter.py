"""Local mock of the OpenRouter chat-completions API.

Returns schema-valid canned JSON for each of the three prompt types
(resume extraction / JD parsing / fit synthesis). Used to PROVE the full
LLM pipeline wiring works end-to-end without spending real API credits.
Run:  python scripts/mock_openrouter.py   (listens on :9000)
"""

import json
import os

import httpx
from fastapi import FastAPI, Request

app = FastAPI(title="Mock OpenRouter")

RESUME_JSON = json.dumps({
    "contact_info": {
        "name": "Sara Iqbal",
        "email": "sara.iqbal@example.com",
        "phone": "+92 300 1234567",
        "location": "Lahore, Pakistan",
        "linkedin_url": "linkedin.com/in/sariq",
        "other_urls": [],
    },
    "summary": "Senior backend engineer with 6 years building Python microservices, RAG pipelines and event-driven systems on AWS.",
    "work_history": [
        {
            "company": "CloudScale",
            "role": "Senior Backend Engineer",
            "start_date": "2022-03",
            "end_date": "present",
            "responsibilities": ["Own the LLM inference platform", "Lead a team of 4 engineers"],
            "key_achievements": ["Cut p95 latency by 45%", "Shipped RAG search used by 200k users"],
            "technologies": ["python", "fastapi", "langchain", "pgvector", "aws"],
        },
        {
            "company": "DataForge",
            "role": "Backend Engineer",
            "start_date": "2019-06",
            "end_date": "2022-02",
            "responsibilities": ["Built REST APIs and ETL jobs"],
            "key_achievements": [],
            "technologies": ["django", "postgresql", "celery"],
        },
    ],
    "skills": ["python", "fastapi", "langchain", "rag", "vector databases", "aws", "docker",
               "postgresql", "llm fine-tuning", "kubernetes"],
    "education": [{"institution": "FAST-NU", "degree": "BS", "field_of_study": "Computer Science", "graduation_year": 2019}],
    "certifications": ["AWS Solutions Architect"],
    "languages": ["English", "Urdu"],
    "total_years_experience": 0,
    "current_seniority": "senior",
})

JD_JSON = json.dumps({
    "title": "AI Platform Engineer",
    "company": "HeadHunter Demo Corp",
    "location": "Remote (PK)",
    "remote_policy": "remote",
    "seniority": "senior",
    "min_years_experience": 4,
    "mandatory_skills": ["python", "fastapi", "langchain", "rag", "vector databases", "aws"],
    "preferred_skills": ["kubernetes", "llm fine-tuning", "terraform"],
    "domain_context": "Building an internal AI sourcing platform with LLM-powered semantic search.",
    "responsibilities": ["Design RAG pipelines", "Operate LLM infrastructure", "Mentor engineers"],
    "nice_to_have_certifications": ["AWS Solutions Architect"],
    "compensation_range": "",
})

FIT_JSON = json.dumps({
    "fit_score": 87.5,
    "strengths": [
        "6 years of Python/FastAPI work directly matches the core stack requirement",
        "Already built production RAG pipelines with LangChain and vector databases",
        "AWS certified — platform runs entirely on AWS infrastructure",
    ],
    "gaps": [
        "No explicit Kubernetes operations experience at scale",
        "Terraform/IaC exposure not evidenced in resume",
    ],
})


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    body = await request.json()
    prompt = body["messages"][0]["content"]
    if "resume-to-JSON" in prompt:
        content = RESUME_JSON
    elif "job-description-to-JSON" in prompt:
        content = JD_JSON
    elif "technical recruiter" in prompt:
        content = FIT_JSON
    else:
        content = json.dumps({"error": "unknown prompt"})
    return {
        "id": "mock-gen-001",
        "model": body.get("model", "mock"),
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 100, "total_tokens": 110},
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("MOCK_PORT", 9100)), log_level="warning")
