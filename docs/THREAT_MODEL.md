# Threat Model
Covers the current pipeline and the SPEC-001 changes. "Built" means in the working tree and tested, not yet deployed.

## Assets
GitHub App private key or token, Gemini, Tavily and YouTube keys, SMTP and database credentials, the integrity of the public learning repo, model budget, maintainer email address.

## Trust boundaries
Internet to API; API and pipeline to Postgres; pipeline to Gemini; pipeline to web sources (untrusted); pipeline to GitHub; draft PR to GitHub Actions (untrusted code, new in SPEC-001); the PR description to GitHub Actions (untrusted tests, new in SPEC-005, off by default).

## STRIDE
| Threat | Component | Scenario | Control | Status |
|---|---|---|---|---|
| Spoofing | Approval API | Leaked or guessed approval link | Hashed, single-use, action-bound tokens; POST decides | Built |
| Spoofing | Monitoring API | Anonymous reads of run data | Bearer token, denied by default | Built |
| Tampering | Author | A web page tells the model to add links or change paths | Source links only, in text and code; path rules in code | Built |
| Tampering | GitHub token | Bot edits a workflow | No Workflows permission; one strict path rule for placing and publishing | Path rule built; token to be created |
| Repudiation | Publishing | Unclear who approved | Merge recorded by GitHub; run events stored | Planned |
| Information disclosure | Logs, email, errors | Secret appears in an error | Redaction; generic API errors | Built |
| Information disclosure | Notebook runner | Generated code reads secrets | Runs in Actions with no secrets and a read-only token | Built |
| Tampering | Notebook runner | A notebook forges its own result file | Size and schema checks; must agree with the job result; a person reads the diff. A careful forgery remains possible | Built, gap accepted |
| Elevation of privilege | Claim tests | A stranger hides code in a pull request's description, where an approver does not see it | Only blocks on `reposentinel/` branches of the learning repo itself count; no secrets, read-only token, the same job as the notebook (ADR-0007) | Built, off by default |
| Tampering | Claim tests | The block injects a command, or is damaged, huge or for another commit | Read from the event file, never in a command or expression; limits on size and unpacked size, shape check, SHA-256 of the notebook | Built, off by default |
| Tampering | Claim tests | A test changes the lesson's result or files | The result is uploaded before the first test starts and is read from that upload only; fresh process and copy of the repository per test. Code that stops the runner can still fail the job, as a notebook can | Built, off by default, gap accepted |
| Denial of service | Claim tests | A test hangs, fills the machine or uses up the run's budget | Limits on time, memory, file size and processes; the process group is killed; steps cannot fail the job; one model call, skipped when tokens or time are short | Built, off by default |
| Spoofing | Claim tests | A test or lesson forges its claim results | Schema and size checks, escaped text; the results are advice and decide nothing | Built, off by default, gap accepted |
| Tampering | Readers | A merged lesson harms the people who run it | Rules against file deletion, private files, sockets, native calls and piped shell commands; a person reads the diff. The rules can be evaded | Built, gap accepted |
| Tampering | Dependencies of lessons | An invented package name is registered by an attacker | Only packages on a reviewed list (`lessons/packages.py`), and they must install during the run; new packages are listed in the PR; a repair restores `requirements.txt`. A package that exists can still be hostile | Built, gap accepted |
| Denial of service | Notebook runner | A fork PR at the same commit replaces our run | Only runs from the learning repo itself count | Built |
| Tampering | Notebook runner | A pull request replaces the runner scripts | Scripts are read from the base branch | Built |
| Information disclosure | Result download | Token sent to the storage host on redirect | The signed link is fetched without the token | Built |
| Denial of service | API | Request flood | Rate limit and body size limit | Built |
| Tampering | Readers | A lesson teaches something false, by mistake or because of a source | Quotes must be in the source; promises, comparisons and exercises are checked by code; a person reads the diff. Wrong prose can still pass | Built, gap accepted |
| Denial of service | Model budget | Runaway repair loop | At most 2 repairs and 1 revision; hard token and time limits | Built for v2 |
| Elevation of privilege | Link checker | Link points at an internal address | Address check on every redirect. DNS rebinding remains | Built, small gap accepted |
| Elevation of privilege | Dependencies | Malicious or vulnerable package | Lock file, pip-audit, Dependabot, pinned actions | Built |

## LLM-specific checklist (OWASP LLM Top 10)
- [x] Prompt injection (direct and via retrieved content): source text is tagged as data, code decides paths and links, and `test_lesson_injection.py` assumes the model obeys the attacker
- [x] Sensitive info disclosure / PII in prompts and logs
- [x] Insecure output handling (model output used in SQL, shell, HTML)
- [ ] Excessive agency (tool permissions, human approval for side effects): token to be reduced
- [x] Unbounded consumption (rate limits, token caps, cost alerts)
- [x] Supply chain (model and package provenance)
