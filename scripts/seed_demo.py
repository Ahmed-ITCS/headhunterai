"""Generate synthetic demo resumes (TXT) and ingest them through the real pipeline.

Usage:
    python scripts/seed_demo.py            # writes + ingests 15 resumes
    python scripts/seed_demo.py --no-ingest  # only write TXT files to var/demo_resumes/
"""

import asyncio
import pathlib
import random
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FIRST = ["Aisha", "Boris", "Chen", "Diego", "Elena", "Farid", "Grace", "Hiro", "Ines", "Jonas",
         "Kavya", "Liam", "Mona", "Nikhil", "Olga"]
LAST = ["Rahman", "Ivanov", "Wu", "Alvarez", "Petrova", "Haddad", "Okafor", "Tanaka", "Silva", "Weber"]

SKILL_SETS = {
    "backend": ["python", "django", "fastapi", "postgresql", "redis", "docker", "aws", "celery", "rest apis"],
    "data": ["python", "sql", "spark", "airflow", "dbt", "snowflake", "pandas", "etl pipelines"],
    "ml": ["python", "pytorch", "tensorflow", "scikit-learn", "nlp", "llm fine-tuning", "mlops", "docker"],
    "frontend": ["javascript", "typescript", "react", "next.js", "tailwind css", "graphql", "jest"],
    "devops": ["kubernetes", "terraform", "ansible", "jenkins", "aws", "prometheus", "ci/cd", "linux"],
    "fullstack": ["typescript", "react", "node.js", "postgresql", "prisma", "aws", "next.js"],
}
ROLES = {
    "backend": ["Backend Engineer", "Senior Backend Engineer", "Platform Engineer"],
    "data": ["Data Engineer", "Senior Data Engineer", "Analytics Engineer"],
    "ml": ["Machine Learning Engineer", "Senior ML Engineer", "AI Engineer"],
    "frontend": ["Frontend Developer", "Senior Frontend Engineer"],
    "devops": ["DevOps Engineer", "Site Reliability Engineer", "Infrastructure Engineer"],
    "fullstack": ["Full Stack Developer", "Senior Full Stack Engineer"],
}
COMPANIES = ["TechNova", "CloudSprint", "DataForge", "FinEdge", "HealthSync", "RetailRocket", "AutoMata"]
CITIES = ["Berlin, Germany", "Lisbon, Portugal", "Dubai, UAE", "Remote — Europe", "London, UK", "Cairo, Egypt"]


def make_resume(i: int) -> str:
    rng = random.Random(i)
    track = list(SKILL_SETS)[i % len(SKILL_SETS)]
    name = f"{FIRST[i % len(FIRST)]} {LAST[(i * 7) % len(LAST)]}"
    years = rng.choice([1, 2, 3, 4, 5, 6, 8, 10, 12])
    email = f"{name.split()[0].lower()}.{name.split()[1].lower()}@example.com"
    city = CITIES[i % len(CITIES)]
    skills = SKILL_SETS[track]
    roles = ROLES[track]

    history = []
    remaining = years
    start_year = 2026 - years
    for j in range(min(3, max(1, years // 2 + 1))):
        span = max(1, remaining if j == 2 else rng.randint(1, max(1, remaining)))
        end_year = start_year + span
        history.append(
            f"{roles[min(j, len(roles) - 1)]}, {COMPANIES[(i + j) % len(COMPANIES)]} ({start_year} - {end_year if j < 2 else 'present'})\n"
            f"- Built and maintained services using {', '.join(rng.sample(skills, k=min(4, len(skills))))}\n"
            f"- Improved deployment reliability and reduced incident rate by {rng.randint(15, 60)}%\n"
            f"- Mentored junior engineers and led code reviews\n"
        )
        start_year = end_year
        remaining -= span

    return (
        f"{name}\n{email} | +49-30-555-{1000 + i:04d} | {city}\nlinkedin.com/in/{name.split()[0].lower()}{i}\n\n"
        f"SUMMARY\nExperienced {track.replace('_', ' ')} professional with around {years} years of experience "
        f"building production systems. Core stack: {', '.join(skills)}.\n\n"
        f"SKILLS\n{', '.join(skills)}\n\n"
        f"EXPERIENCE\n{''.join(history)}\n"
        f"EDUCATION\nBSc Computer Science, University of Example ({2026 - years - 4})\n\n"
        f"CERTIFICATIONS\nAWS Certified Solutions Architect\n\nLANGUAGES\nEnglish (fluent), German (intermediate)\n"
    )


async def main(no_ingest: bool) -> None:
    out_dir = pathlib.Path(__file__).resolve().parent.parent / "var" / "demo_resumes"
    out_dir.mkdir(parents=True, exist_ok=True)

    files = []
    for i in range(15):
        text = make_resume(i)
        path = out_dir / f"resume_{i:02d}.txt"
        path.write_text(text, encoding="utf-8")
        files.append((path.name, path.read_bytes()))
    print(f"wrote {len(files)} resumes to {out_dir}")

    if no_ingest:
        return

    from app.database import init_db
    from app.tasks import process_resume

    init_db()
    import uuid as _uuid

    for name, data in files:
        job_id = str(_uuid.uuid4())
        process_resume(job_id, name, data)
    print("ingestion complete")


if __name__ == "__main__":
    asyncio.run(main("--no-ingest" in sys.argv))
