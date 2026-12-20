# Backend automated tests

Run from the backend directory with a configured development environment:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe scripts/export_openapi.py --check
```

Tests use disposable in-memory or temporary file-backed SQLite databases. They override the API database dependency and never apply migrations to the school database. Test processes use randomly generated JWT keys; no real login credentials are required. The startup-refusal tests deliberately use an empty temporary environment file to ensure a local `.env` cannot hide a missing or default secret.

| Requirement | Test evidence |
| --- | --- |
| Grading boundaries and comments | `test_grading.py` covers every band boundary, fractional rounding, invalid/nonfinite scores. `test_business_rules.py` checks subject comments in exported CSV and PDF results. |
| Totals, rankings and ties | Known nine-subject totals and averages; competition ties `1,1,3`; edits that break ties; class-wide re-ranking and stable record IDs. |
| Academic year and term separation | One learner in multiple years, terms and classes; marks, fees and learner reports must return only the selected context. |
| Login, expiry and permissions | `test_security.py` checks login, pending approval, expiry, required JWT claims, rotation/reuse, immediate revocation, account disabling and every business route's role dependency. |
| Marks create/edit/duplicates/validation | `test_api.py` and `test_business_rules.py`: upserts preserve identity, duplicates cannot add rows, mixed valid/invalid batches roll back, every subject rejects missing/blank/null/boolean/out-of-range values, valid zeros remain real marks. |
| Fees, opening balances and categories | Known balances across all five categories, decimals and overpayment credit; editing charges preserves payments. Migration tests preserve existing ledger entries, create opening balances once and never invent historical dates. |
| Reports and PDF contents | pypdf extracts actual learner/period/score/fee/comment/summary text. Other periods/learners are excluded. Marks text positions must lie inside the page. Multi-page fee statements retain headers and the final receipt. Missing marks remain unavailable; genuine zeros are included in averages. |
| Migrations | `test_database.py` and `test_migration_safety.py`: historical and already-versioned databases, repeat upgrades, anonymization, backup/restore, schema drift, stale-evidence refusal and rollback when identities are ambiguous. |
| Invalid requests/status codes | Explicit 401/403/404/422 cases, malformed JSON, unknown learner/payment targets, invalid period/category/date, unauthorized roles and no writes after failed validation. |
| Concurrency and repeated requests | Six independent SQLite connections: repeated requests create one payment/receipt or mark, distinct payments preserve every balance update, concurrent marks retain rankings, tied submissions share rank, and concurrent edits keep one mark identity. |
| Security operations | Rate limiting under parallel requests, aggregate monitoring, private error logs, CORS preflight policy, liveness/readiness and encrypted restore tests continue to run in the same suite. |

Behavior fixed while building these tests: boolean JSON values no longer become numeric marks; equal totals share competition rank; the marks PDF uses a page-fitting landscape layout with scores and comments in the same cells. No school records were modified to implement these changes.

The sibling frontend's `TESTING.md` documents mocked component tests and Playwright workflows. Playwright owns a fresh `tests/serve_browser_fixture.py` process and a production frontend build. Fixture ports/origins can be selected with `BROWSER_FIXTURE_PORT` and `BROWSER_FIXTURE_ORIGINS`; its database and independent encryption keys are generated per process. The default port 8765 remains available for the separate HTTP/React integration suite.

Backend CI runs the whole unittest discovery suite and checks the generated OpenAPI contract. Keep the backend fixture changes available on GitHub before publishing the corresponding frontend browser-CI change, because the frontend job checks out both repositories.

Latest local verification: all 67 backend tests and the OpenAPI contract check passed. This includes grade-filtered marks before pagination, period isolation, preservation of zero scores, and finance exports without academic columns. Tests use synthetic databases. The earlier school-database comparison and restore evidence are documented separately in PHASE2.md and PHASE3.md.
