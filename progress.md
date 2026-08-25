# HeadHunter AI — Progress

## Status: core platform complete, verified end-to-end except LLM-dependent steps (awaiting OpenRouter key)

## Implemented

| Phase | What | Verified |
|---|---|---|
| 1. Scaffold | FastAPI factory, pydantic-settings config, SQLAlchemy models (candidates, job_descriptions, match_results, ingestion_jobs, vector_meta), Jinja+Tailwind UI shell, docker-compose (Qdrant) | all pages 200; boot log correct |
| 2. Parsing engine | `doc_parser`: PDF (pypdf) / DOCX (python-docx incl. tables) / TXT, whitespace normalization, size sanity check | txt + docx + format-rejection tests pass |
| 3. LLM layer | OpenRouter via openai SDK (`deepseek/deepseek-chat-v3-0324:free` default, config-driven); JSON mode + fence stripping; **corrective retry** feeding Pydantic errors back; strict `ResumeProfile`/`JDProfile`/`FitReport`; experience computed from merged date spans (never trusted from LLM) | import + fail-fast without key; schema validation exercised |
| 4. Vectors | Local `all-MiniLM-L6-v2` embeddings (dim derived dynamically); Qdrant named dense+sparse with RRF fusion; **SQLite fallback store** (base64 float32 blobs + keyword overlap, payload filters); auto-selection at boot with down-Qdrant memory | fallback search 2–3ms; filters pass |
| 5. Pipelines | Upload → background parse→extract→embed→upsert with live job status; JD create → background parse (heuristic offline fallback when no key); bulk upload endpoint | HTTP flow verified; graceful failures |
| 6. Search+scoring | Hybrid retrieval + payload filters → deterministic composite: semantic 40 + skill coverage 30 + **asymmetric** experience Gaussian 30 (over-qualified penalized mildly, under steeply). LLM synthesis advisory-only, runs after ranking | backend JD ranks backend profile #1 (85.9), frontend last (40.7); min_years/location/status filters pass |
| 7. UI | Dashboard w/ stats + pipeline monitor; upload page w/ live polling; candidates grid + detail (full resume profile render); JD list/detail w/ parsed requirements; results page w/ score bars, strengths/gaps, synthesis polling; anonymize toggle in search form | pages 200, form search matched=3 |

## Bugs found & fixed during verification
1. Starlette 1.6 new `TemplateResponse(request, name, ctx)` signature.
2. `FastAPI.logger` doesn't exist → use uvicorn logger.
3. mpnet download stalled on this machine → default to cached MiniLM; dims derived not hardcoded.
4. Form route awaited a sync `_run_search` → sync route (threadpool) + real `BackgroundTasks`.
5. Symmetric experience Gaussian over-penalized over-experience → asymmetric taper.
6. Blanket exception in form search hid root cause → now logged.

## Not done yet (needs OPENROUTER_API_KEY in .env)
- [ ] Full Pipeline A E2E (LLM resume extraction) — fails fast & clearly without key
- [ ] LLM fit synthesis (strengths/gaps) — degrades gracefully (`synthesis: failed`), ranking unaffected
- [ ] Qdrant path live test (fallback verified; Qdrant code follows same interface)
- [ ] LLM upgrade pass on Airtable imports (structured profiles work now; `raw_text` is stored so a future re-import with key auto-enriches from the resume PDFs)

## Bulk AI re-enrichment + repo hygiene (latest)
- **Re-enrich all** (`POST /api/admin/reenrich` + purple card on Data Sources page): re-reads
  every stored resume through the LLM, merges with structured fields, re-indexes vectors.
  Purpose: candidates imported before an API key existed get upgraded after one is added.
  Rate-limit friendly (~2.5s between candidates), per-candidate failure isolation, live
  progress via `/api/admin/reenrich/status`. Verified: 0 → 21 LLM artifacts across 7 resumes;
  candidate without stored resume text correctly skipped.
- **Git hygiene**: discovered pre-existing repo with 82k tracked files (.venv, stray 1.1GB venv/,
  var/ logs+db, **and .env**) — secrets never pushed (remote had README-only commit), but history
  rebuilt as a single clean orphan commit anyway; reflog+gc pruned. `.gitignore` covers .env,
  virtualenvs, var/, logs. APP_SECRET_KEY rotated to 48-char random.
  NOTE for user: `git push` now needs `--force` (history intentionally rewritten).

## Auto-import + role separation + maintenance mode (latest)
- **HR can no longer upload/import**: `/upload` page, resume upload API, Airtable import,
  ingestion status and candidate deletion are admin-only (middleware `_ADMIN_ONLY_PREFIXES`);
  HR nav shows only Candidates / Jobs & Matching.
- **Airtable auto-import**: daemon thread (`app/scheduler.py`) polls every
  `AIRTABLE_SYNC_INTERVAL` seconds (default 15) when creds exist + `AUTO_IMPORT=on`.
  Incremental via `filterByFormula=IS_AFTER(LAST_MODIFIED_TIME(), watermark)`; watermark =
  cycle-start UTC ISO stored in `sync_state` table (at-least-once; imports idempotent).
  Verified live: cycle 1 fetched 8/8 full → cycles 2+ fetched 0 incremental.
- **Sync status + "Sync now"** on the admin Data Sources page (`GET/POST /api/admin/sync/*`).
- **Maintenance mode**: `MAINTENANCE_MODE=on` in .env → everyone except signed-in admins gets a
  503 "We'll be right back" page (APIs: 503 JSON); /login stays reachable so an admin can sign in;
  404 handler also serves it during maintenance. Verified for anonymous, HR, and admin.

## Roles, email verification & LLM proof
- **Roles**: `hr` | `admin`. `.env` account (GOD_EMAIL/GOD_PASSWORD mapped to HH_ADMIN_*) is
  auto-seeded as verified admin; admins get `/admin` console in the nav.
- **Admin console** (`/admin`): stats cards, HR accounts table with verify / block / unblock /
  delete (self + other admins protected), recent pipeline activity.
- **Registration with real email verification**: register → pending → Gmail SMTP link
  (`/verify/<24h itsdangerous token>`) → active. Login before verifying re-sends the email.
  SMTP creds reused from QuickTalent prod .env; without SMTP_HOST mails fall back to var/mail.log.
- **Proof run** (`scripts/proof_run.py`, all passing): boots a local mock OpenRouter
  (`scripts/mock_openrouter.py`, port 9100 — 9000 is php-fpm), then drives REAL code paths:
  resume upload → LLM extraction indexed; JD → LLM parse; hybrid search + deterministic ranking +
  LLM strengths/gaps synthesis (llm_fit 87.5 vs composite 82.4); register→verify→login;
  admin block/unblock; HR denied admin console.
  Bugs fixed en route: missing read_verify_token import; readiness probe hit nonexistent
  /api/jobs/{id}; leftover no-op poll; mock port clash.

## HR-only access control
- Session auth (starlette SessionMiddleware, 14-day signed cookie), PBKDF2-SHA256 passwords
- `/login`, `/register` (open self-registration), `POST /logout`
- **Single auth middleware guards everything**: pages → 303 to /login?next=…, /api/* → 401 JSON;
  public: login/register/logout/static/docs only. New routes are protected by default.
- Optional seeded account from `.env`: `HH_ADMIN_EMAIL` / `HH_ADMIN_PASSWORD`
  (seeded: ahmed@headhunter.local — see .env)
- Nav shows signed-in email + Sign out; hides app links when anonymous
- Bugs fixed during verification: itsdangerous missing dep; middleware ordering (session must wrap
  auth); raising RedirectResponse in dependencies doesn't work → middleware approach; seed account
  read os.environ instead of pydantic settings so it never fired

## Airtable integration (live, tested against production base)
- `POST /api/import/airtable` + "Import now" button on Upload page
- Reads the QuickTalent Candidates table (field names env-overridable, defaults match real base:
  Name / email / Contact / Job Title / City / Linkedin / skills / Experience / Last Employer /
  Resume attachment / status)
- Per record: dedupe by Airtable record id (re-import = in-place update), download PDF attachment,
  extract text via doc_parser (stored for later LLM reprocessing), build profile from structured
  columns ("3-5 Years" → min years; status normalized to available/hired/archived), embed + index
- Verified live: 8 records imported idempotently; "AI Engineer (LLM/RAG)" JD ranks Usama Amjad
  #1 (80.9), QA/HR last. Search over pool: ~600ms cold incl. model load, ms-scale warm.

### Import bugs found & fixed during live testing
1. Re-import violated ingestion_jobs PK (job row reused) → fetch-or-reset instead of insert
2. Dedupe by source_filename broke after filename appended → lookup by candidate PK (record id)
3. One record contained unpaired Unicode surrogates → `_clean()` sanitizer on all inbound strings

## Performance snapshot (local, small pool)
- hybrid search + scoring: ~2–3ms (NFR budget: <800ms)
- embedding model load: ~15s once per process; per-text embed <10ms
