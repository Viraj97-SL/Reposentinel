# Threat Model
Covers the current pipeline, the SPEC-001 changes, and corrections, rules and lesson plans (SPEC-006). "Built" means in the working tree and tested, not yet deployed.

## Assets
GitHub App private key or token, Gemini, Tavily and YouTube keys, SMTP and database credentials, the integrity of the public learning repo, the approved rules (they steer every later lesson), model budget, maintainer email address.

## Trust boundaries
Internet to API; API and pipeline to Postgres; pipeline to Gemini; pipeline to web sources (untrusted); pipeline to PyPI (untrusted, versions only); pipeline to GitHub; draft PR to GitHub Actions (untrusted code, new in SPEC-001); the PR description to GitHub Actions (untrusted tests, new in SPEC-005, off by default); merged pull request to stored corrections, and from there through a model to a proposed rule (untrusted until the owner approves it, SPEC-006); approved rule to the system prompts of the author and the reviewer; the owner's note, typed on the public page `/decide`, to the architect's prompt (untrusted, SPEC-006).

Data stores added by SPEC-006: `lesson_corrections` (changed cells), `lesson_rules`, `lesson_plans` (the plan and the owner's redacted note) and `decision_tokens` (hashes only). Public links added: `GET` and `POST /decide`.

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
| Tampering | Claim tests | A test changes the lesson's result or files | The result is uploaded before the first test starts and is read from that upload only; fresh process and copy of the repository per test. Code that takes over the runner can still fail the job or replace the result, as a notebook can | Built, off by default, gap accepted |
| Denial of service | Claim tests | A test hangs, fills the machine or uses up the run's budget | Limits on time, memory, file size and processes; the process group is killed; steps cannot fail the job; one model call, skipped when tokens or time are short | Built, off by default |
| Spoofing | Claim tests | A test or lesson forges its claim results | Schema and size checks, escaped text; the results are advice and decide nothing | Built, off by default, gap accepted |
| Tampering | Claim advice | A lesson tells the second reviewer that all is well, so that the reader sees no doubt | Such text is itself listed, first; the advice says that it can be wrong and decides nothing; its text is escaped | Built, gap accepted |
| Tampering | Readers | A merged lesson harms the people who run it | Rules against file deletion, private files, sockets, native calls and piped shell commands; a person reads the diff. The rules can be evaded | Built, gap accepted |
| Information disclosure | Stored model calls (`lesson_calls`, `lesson_drafts`) | A prompt, web page or error holds a secret | Redacted before storing; deleted after 90 days; not served by the API. The text stays untrusted | Built |
| Tampering | Dependencies of lessons | An invented package name is registered by an attacker | Only packages on a reviewed list (`lessons/packages.py`), and they must install during the run; new packages are listed in the PR; a repair restores `requirements.txt`. A package that exists can still be hostile | Built, gap accepted |
| Denial of service | Notebook runner | A fork PR at the same commit replaces our run | Only runs from the learning repo itself count | Built |
| Tampering | Notebook runner | A pull request replaces the runner scripts | Scripts are read from the base branch | Built |
| Information disclosure | Result download | Token sent to the storage host on redirect | The signed link is fetched without the token | Built |
| Tampering | Open pull requests | A fork's lesson text or file name carries instructions to the model | The text is never downloaded; paths are only compared in code and never join the lessons that prompts are built from | Built |
| Denial of service | Open pull requests | Forks reserve lesson paths so that the bot can write nothing | Lesson paths only, never numbers or shared files; 3 per pull request, from the 10 oldest forks; each is logged with its number. An attacker can still hold up to 30 chosen lessons until a person closes the pull requests | Built, gap accepted |
| Denial of service | API | Request flood | Rate limit and body size limit | Built |
| Tampering | Readers | A lesson teaches something false, by mistake or because of a source | Quotes must be in the source; promises, comparisons and exercises are checked by code; a person reads the diff. Wrong prose can still pass | Built, gap accepted |
| Spoofing | Official documentation | A lookalike page passes as a technology's own documentation | Hosts come from a reviewed file (`config/official_docs.yaml`) and match exactly or with `www.`; shared sites need the project's path; issues, forums and single commits do not count, because anyone can write them; models can only pick listed names. A page that Tavily fetched through a redirect is trusted under the address we asked for | Built (SPEC-005), small gap accepted |
| Tampering | PyPI version lookup (pypi.org, new outbound host) | A hostile or broken answer | Package names from the same file only; https, 20 second and 20 MB limits, no redirects; the version must match a strict pattern, or "unknown" is recorded | Built (SPEC-005) |
| Tampering | Rules | A correction carries an instruction or a link, so that a harmful rule steers every later lesson | Only pull requests of the bot's own branches, merged by an account with write access (checked through GitHub, fails closed); the drafting model sees only the tagged correction and has no tools; code refuses links, tags, hidden characters and long texts; no rule is used before the owner approves it. A harmful rule that reads well can still be approved: retire it with `POST /rules/{id}/retire` | Built, gap accepted |
| Tampering | Rules | The owner approves one text and another is used | One stored text, never edited, is shown in the email and on the page and put in the prompts; the text check is shown too | Built |
| Spoofing | Decision links | A leaked, guessed or scanned link approves a rule | Random 256-bit tokens, stored hashed, bound to one rule and one action; `GET` changes nothing; one use ends every link of that rule; they expire after 14 days. Whoever reads the owner's mailbox can approve | Built, gap accepted |
| Spoofing | Lesson plans | A leaked or scanned link rejects or narrows a plan | The same tokens as for rules: hashed, bound to one plan and action, ended by the first answer, and dead once the plan is used, replaced or 12 days old; `GET` changes nothing. Whoever reads the owner's mailbox can stop a topic for eight weeks or steer the next one | Built, gap accepted |
| Tampering | Lesson plans | The owner's note, or a note sent with a leaked link, carries instructions to the model | At most 400 characters, without invisible characters, with secrets and email addresses masked; tagged in the prompt as a wish about scope; only the architect sees it, and it must stay the planned lesson. Paths, technologies, duplicates and refused topics are checked in code afterwards, and a person merges | Built, gap accepted |
| Tampering | Lesson plans | Trend or repository text steers the plan that the owner sees | Tagged as data; the same code checks on Wednesday and again on Sunday; the plan has no hidden characters; email and page escape all text and break web addresses in it. A mail program may still link a bare domain | Built, small gap accepted |
| Information disclosure | Lesson plans | What the owner writes in the note becomes public | The page warns; the prompt says not to quote it; the public reason is the one from the plan. The title and objectives are the model's own words, so a private detail in the note could still show there | Built, gap accepted |
| Denial of service | Decision links | Many addresses ask for random links, and each request opens a database connection | 60 requests a minute for each client, as for `/approve`. There is no limit over all clients | Gap accepted |
| Denial of service | Lesson plans | A failing plan hides the key check or stops Sunday | A run row of its own, after the key check is stored; 80,000 tokens and 15 minutes; Sunday chooses a new lesson when the plan cannot be read or used, and its health says so | Built |
| Elevation of privilege | Rules | A rule tells a model to skip a safety check | Paths, links, code safety and the pass decision stay in code; the prompt says that rules never change them and that official sources win | Built |
| Information disclosure | Corrections | Names or addresses of people are stored | The merger's name is never stored or put in an error; email addresses and secrets are masked. A name that a person typed into the lesson itself is stored with that cell | Built, gap accepted |
| Denial of service | Model budget | A huge correction, or drafting that fails again and again | At most 20,000 tokens for each merged lesson over all tries, 3 tries, 5 lessons and 4 minutes for each run; a call cut off by the time limit counts in full | Built |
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
