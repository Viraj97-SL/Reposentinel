# Threat Model
Covers the current pipeline and the SPEC-001 changes. "Built" means in the working tree and tested, not yet deployed.

## Assets
GitHub token, Gemini, Tavily and YouTube keys, SMTP and database credentials, the integrity of the public learning repo, model budget, maintainer email address.

## Trust boundaries
Internet to API; API and pipeline to Postgres; pipeline to Gemini; pipeline to web sources (untrusted); pipeline to GitHub; draft PR to GitHub Actions (untrusted code, new in SPEC-001).

## STRIDE
| Threat | Component | Scenario | Control | Status |
|---|---|---|---|---|
| Spoofing | Approval API | Leaked or guessed approval link | Hashed, single-use, action-bound tokens; POST decides | Built |
| Spoofing | Monitoring API | Anonymous reads of run data | Bearer token, denied by default | Built |
| Tampering | Author | A web page tells the model to add links or change paths | Source links only; path rules in code | Built for Markdown; notebooks planned |
| Tampering | GitHub token | Bot edits a workflow | No Workflows permission; hidden paths blocked | Path rule built; token to be created |
| Repudiation | Publishing | Unclear who approved | Merge recorded by GitHub; run events stored | Planned |
| Information disclosure | Logs, email, errors | Secret appears in an error | Redaction; generic API errors | Built |
| Information disclosure | Notebook runner | Generated code reads secrets | Runs in Actions with no secrets and a read-only token | Planned |
| Denial of service | API | Request flood | Rate limit and body size limit | Built |
| Denial of service | Model budget | Runaway repair loop | Repair limits; hard token limit | Planned |
| Elevation of privilege | Link checker | Link points at an internal address | Address check on every redirect. DNS rebinding remains | Built, small gap accepted |
| Elevation of privilege | Dependencies | Malicious or vulnerable package | Lock file, pip-audit, Dependabot, pinned actions | Built |

## LLM-specific checklist (OWASP LLM Top 10)
- [ ] Prompt injection (direct and via retrieved content): built for Markdown, notebooks planned
- [x] Sensitive info disclosure / PII in prompts and logs
- [ ] Insecure output handling (model output used in SQL, shell, HTML): notebook code planned
- [ ] Excessive agency (tool permissions, human approval for side effects): token to be reduced
- [ ] Unbounded consumption (rate limits, token caps, cost alerts): hard limit planned
- [x] Supply chain (model and package provenance)
