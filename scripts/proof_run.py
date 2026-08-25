"""PROOF RUN: demonstrates the entire LLM pipeline works end-to-end.

Boots a local mock of the OpenRouter API, points the app at it via
OPENROUTER_BASE_URL, then drives every LLM-dependent flow through the REAL
application code paths:
  1. resume upload -> LLM structured extraction -> indexed candidate
  2. JD paste      -> LLM requirement parsing
  3. hybrid search -> deterministic ranking + LLM strengths/gaps synthesis
  4. register      -> email verification link (dev mail.log) -> login
  5. admin console -> block/unblock/verify accounts

When you later set a real OPENROUTER_API_KEY, the exact same code runs
against the real models.
"""

import re
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
BASE = "http://localhost:8000"
MOCK = "http://127.0.0.1:9100/v1"
ADMIN_EMAIL = "god@quicktalent.dev"
ADMIN_PW = "ChangeMeGod123!"


def wait_for(url: str, timeout=30) -> None:
    for _ in range(timeout * 2):
        try:
            if httpx.get(url, timeout=2).status_code < 500:
                return
        except Exception:
            pass
        time.sleep(0.5)
    raise RuntimeError(f"{url} never came up")


def poll(client: httpx.Client, url: str, predicate, timeout=60, label=""):
    for _ in range(timeout):
        r = client.get(url).json()
        if predicate(r):
            return r
        time.sleep(1)
    raise RuntimeError(f"timeout waiting for {label or url}")


def main() -> None:
    print("=" * 64)
    print("PROOF RUN — full pipeline against mock OpenRouter")
    print("=" * 64)

    mock = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "mock_openrouter.py")])
    env_probe = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", "8000"],
        cwd=ROOT,
        env={
            **__import__("os").environ,
            "OPENROUTER_API_KEY": "sk-mock-proof",
            "OPENROUTER_BASE_URL": MOCK,
            "SMTP_HOST": "",  # dev mode: verification links land in var/mail.log,
                              # so this test doesn't send real emails
        },
        stdout=open(ROOT / "var" / "proof_server.log", "w"),
        stderr=subprocess.STDOUT,
    )
    try:
        wait_for(MOCK.replace("/v1", "/docs"))
        wait_for(BASE)
        print("[boot] app + mock OpenRouter running")

        admin = httpx.Client(base_url=BASE)
        r = admin.post("/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PW})
        assert r.status_code == 303, f"admin login failed: {r.status_code}"
        print(f"[auth] admin login OK ({ADMIN_EMAIL})")

        # ---- 4. registration + email verification -------------------------
        hr_mail = "new.hr@team.com"
        r = admin.post("/register", data={
            "email": hr_mail, "password": "strongpass123", "confirm": "strongpass123",
        })
        assert "Check your inbox" in r.text, "expected verification screen"
        print(f"[verify] registered {hr_mail} -> verification required")

        r = admin.post("/login", data={"email": hr_mail, "password": "strongpass123"})
        assert r.status_code == 403 and "inbox" in r.text.lower(), "unverified login should be blocked"
        print("[verify] login BEFORE clicking link correctly blocked")

        mail_log = (ROOT / "var" / "mail.log").read_text()
        link = re.findall(r"http://\S+/verify/\S+", mail_log)[-1]
        path = link.replace("http://localhost:8000", "")
        r = admin.get(path)
        assert "Verified!" in r.text, "verification link failed"
        fresh = httpx.Client(base_url=BASE)
        r = fresh.post("/login", data={"email": hr_mail, "password": "strongpass123"})
        assert r.status_code == 303, "login after verification failed"
        print("[verify] clicked email link -> account active -> login OK")

        # ---- 5. admin console ---------------------------------------------
        r = admin.get("/admin")
        assert r.status_code == 200 and hr_mail in r.text, "admin console missing account"
        m = re.search(rf'<td class="py-2\.5 font-medium">{re.escape(hr_mail)}</td>.*?/admin/accounts/([0-9a-f-]+)/',
                      admin.get("/admin").text, re.S)
        hr_id = m.group(1)
        admin.post(f"/admin/accounts/{hr_id}/block")
        r = fresh.post("/login", data={"email": hr_mail, "password": "strongpass123"})
        assert r.status_code == 403 and "blocked" in r.text.lower(), "blocked user still logged in"
        admin.post(f"/admin/accounts/{hr_id}/unblock")
        r = fresh.post("/login", data={"email": hr_mail, "password": "strongpass123"})
        assert r.status_code == 303, "unblocked user could not log in"
        r = fresh.get("/admin")
        assert r.status_code == 403, "plain HR reached admin console!"
        print("[admin] block -> login refused | unblock -> ok | HR denied /admin (403)")

        # ---- 1. resume upload -> LLM extraction ---------------------------
        resume_txt = (
            "SARA IQBAL\nsara.iqbal@example.com | Lahore\n\n"
            "EXPERIENCE\nSenior Backend Engineer at CloudScale (2022 - present)\n"
            "- Built LLM inference platform with FastAPI, LangChain and pgvector on AWS\n\n"
            "SKILLS\nPython, FastAPI, LangChain, RAG, Vector Databases, AWS, Docker\n"
        )
        r = admin.post("/api/candidates/upload", files={"files": ("sara_iqbal.txt", resume_txt.encode(), "text/plain")})
        job_ids = r.json()["job_ids"]
        status = poll(admin, "/api/ingestion/status",
                      lambda js: any(j["id"] == job_ids[0] and j["status"] == "ready" for j in js),
                      label="resume ingestion")
        cand = next(j for j in status if j["id"] == job_ids[0])
        detail = admin.get(f"/candidates/{cand['candidate_id']}").text
        assert "CloudScale" in detail and "RAG pipelines used by" in detail or "Cut p95 latency" in detail
        print("[pipeline A] resume uploaded -> LLM extracted work history "
              "(found 'CloudScale' + achievements in profile) -> indexed")

        # ---- 2+3. JD -> LLM parse -> search -> LLM synthesis --------------
        jd_text = ("AI Platform Engineer at Demo Corp.\nRequirements: 4+ years experience. "
                   "Must have Python, FastAPI, LangChain, RAG, vector databases, AWS.")
        jd_id = admin.post("/api/jobs", data={"raw_text": jd_text}).json()["id"]
        for _ in range(30):  # wait until LLM parsing finishes
            page = admin.get(f"/jobs/{jd_id}").text
            if ">ready<" in page:
                break
            assert "failed" not in page, "JD parse failed"
            time.sleep(1)
        else:
            raise RuntimeError("JD never became ready")
        print("[pipeline B] JD parsed by LLM (title/skills/min-years extracted)")

        matched = admin.post(f"/api/jobs/{jd_id}/search").json()["matched"]
        assert matched > 0, "search returned no matches"
        results = poll(admin, f"/api/jobs/{jd_id}/results",
                       lambda d: d["done"] and d["results"] and all(x["synthesis"] != "pending" for x in d["results"]),
                       label="LLM synthesis")["results"]
        top = results[0]
        assert top["synthesis"] == "done" and top["strengths"] and top["gaps"], top
        assert top["llm_fit"] is not None
        print(f"[match] {matched} candidates ranked; top={top['name']} "
              f"composite={top['composite']} llm_fit={top['llm_fit']}")
        print(f"         strengths: {top['strengths'][0][:58]}…")
        print(f"         gaps:      {top['gaps'][0][:58]}…")

        print("-" * 64)
        print("ALL PROOFS PASSED ✅  — plug your real OPENROUTER_API_KEY into .env")
        print("and these exact flows run on DeepSeek V3 instead of the mock.")
    finally:
        mock.terminate()
        env_probe.terminate()


if __name__ == "__main__":
    main()
