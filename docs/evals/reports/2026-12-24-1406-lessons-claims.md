# Lesson benchmark: `claims` reviewer, 2026-12-24 (SPEC-005, FR-2)

- Model: `gemini-3.8-flash`
- Lessons: pr-31, pr-33, pr-34, pr-35, pr-36, pr-39. Each was reviewed as generated and as corrected.

## Result

|  | Development | Held out | All |
|---|---|---|---|
| Errors caught | 21 of 65 | 2 of 16 | 23 of 81 |
| Errors caught by a blocker | 15 of 65 | 2 of 16 | 17 of 81 |
| Generated lessons rejected | 4 of 4 | 2 of 2 | 6 of 6 |
| Corrected lessons wrongly rejected | 2 of 4 | 2 of 2 | 4 of 6 |
| Reviews not finished | 0 of 8 | 0 of 4 | 0 of 12 |
| Tokens | 425,961 | 228,899 | 654,860 |
| Cost | $0.84 | $0.46 | $1.30 |

## Errors caught by type

| Type | Development | Held out | All |
|---|---|---|---|
| oversold | 12 of 22 | 1 of 6 | 13 of 28 |
| outdated | 0 of 4 | 0 of 0 | 0 of 4 |
| wrong_fact | 1 of 6 | 0 of 5 | 1 of 11 |
| wrong_behaviour | 2 of 18 | 1 of 3 | 3 of 21 |
| invalid_benchmark | 5 of 7 | 0 of 2 | 5 of 9 |
| security | 1 of 8 | 0 of 0 | 1 of 8 |

## By lesson

Scores are accuracy, depth, teaching and grounding.

| Lesson | Set | As generated | As corrected | Errors caught | Tokens | Cost |
|---|---|---|---|---|---|---|
| pr-31 | held out | rejected, blockers: 4 | rejected, blockers: 2 | 2 of 10 | 107,937 | $0.22 |
| pr-33 | development | rejected, blockers: 1 | passed, blockers: 0 | 1 of 9 | 113,114 | $0.22 |
| pr-34 | development | rejected, blockers: 4 | rejected, blockers: 1 | 7 of 19 | 101,228 | $0.20 |
| pr-35 | development | rejected, blockers: 6 | passed, blockers: 0 | 7 of 18 | 108,195 | $0.21 |
| pr-36 | development | rejected, blockers: 4 | rejected, blockers: 1 | 6 of 19 | 103,424 | $0.21 |
| pr-39 | held out | rejected, blockers: 4 | rejected, blockers: 2 | 0 of 6 | 120,962 | $0.24 |

## Known errors and what the reviewer said

### pr-31

- caught: pr-31-01, oversold, cell 1: `Promises a queue built with Celery or RQ and Redis. The code uses a Python list and a dict.`
  - blocker, `whole lesson`: `objective not met: Implement a decoupled job queue system using Celery/RQ with Redis for task distribution, state persistence, and worker management (The objective specifies using Celery/RQ with Redis, but the implementation in cell 4 only uses custom Python in-memory classes ('JobDatabase', 'MessageBrokerQueue') that simulate Celery/Redis without importing or using Celery, RQ, or Redis.)`
- **missed**: pr-31-02, oversold, cell 1: `Guarantees that no data is lost and no job runs twice when a node fails. Nothing recovers a job whose worker stopped.`
- caught: pr-31-03, wrong_behaviour, cell 7: `The claim called atomic and transactional is a list pop followed by a separate status check and change.`
  - blocker, `cell 5`: `wrong or not shown: A worker claiming a job using atomic state transitions (e.g., transitioning from PENDING to PROCESSING) prevents competing workers from picking up the same job simultaneously, eliminating duplicate execution. (In cell 7, 'process_next_task' reads 'task_record.get('status') != 'PENDING'' and then sets 'task_record['status'] = 'PROCESSING'' non-atomically in Python memory; concur...`
- **missed**: pr-31-04, oversold, cell 11: `The health probe is said to be evaluated by a supervisor. No supervisor exists: the worker only looks at its own timestamp.`
- **missed**: pr-31-05, invalid_benchmark, cell 14: `The benchmark of concurrent workers runs them one after the other in a single loop.`
- **missed**: pr-31-06, oversold, cell 1: `Promises a benchmark of worker utilization, which is never calculated.`
- **missed**: pr-31-07, wrong_fact, cell 2: `Names FastAPI and ASGI servers as synchronous servers that block during a request.`
- **missed**: pr-31-08, wrong_fact, cell 2: `Says that RQ can use RabbitMQ. RQ does not support RabbitMQ.`
- **missed**: pr-31-09, wrong_fact, cell 8: `Says that a plain average of unequal batches is biased toward small batches in general. With equal data it is noisier, and biased only if the workers hold different data.`
- **missed**: pr-31-10, wrong_behaviour, cell 16: `The idempotent intake looks for the key and then saves the job in two steps, so two requests at once create two jobs.`

### pr-33

- **missed**: pr-33-01, outdated, cell 8: `Presents protocol version 2024-11-05 as the current one.`
- **missed**: pr-33-02, outdated, cell 7: `Presents the initialize handshake as a step of every connection. Version 2026-07-28 removed it.`
- **missed**: pr-33-03, outdated, cell 2: `Presents HTTP with Server-Sent Events as the current remote transport. Streamable HTTP replaced it.`
- **missed**: pr-33-04, wrong_behaviour, cell 6: `Bad arguments return the protocol error -32602. The specification asks for a tool result with isError true.`
- **missed**: pr-33-05, wrong_behaviour, cell 6: `An unknown tool returns -32601. The specification asks for -32602.`
- **missed**: pr-33-06, wrong_fact, cell 11: `Says that arguments which break the input schema are protocol errors. They are tool results with isError true.`
- caught: pr-33-07, oversold, cell 17: `Says that the client check also rejects numbers out of range. It only looks for unknown tools and missing parameters.`
  - blocker, `cell 16`: `wrong or not shown: MCPAgentLoop conducts client-side pre-flight verification against the discovered MCP inputSchema before dispatching tool calls. (In cell 16, _validate_call_params only checks if the tool name is in discovered_tools and if 'required' keys are present in args; it does not validate argument types, formats, or bounds against the inputSchema (e.g., passing invalid types or out-of-bo...`
- **missed**: pr-33-08, oversold, cell 17: `Says that a cited study observed how often models ask for extreme numbers. The correction only calls it possible.`
- **missed**: pr-33-09, oversold, cell 1: `Calls the server standard-compliant. It implements only the core of one protocol version.`

### pr-34

- caught: pr-34-01, invalid_benchmark, cell 11: `The recall of the compaction policy counts contracts that are not in the prompt.`
  - blocker, `cell 11`: `wrong or not shown: Hierarchical snapshot compaction maintains 100% critical fact recall within the token budget while unmanaged context grows unbounded and naive FIFO drops earlier critical facts. (In cell 11, the code evaluates and prints the recall for unmanaged context, FIFO, and hierarchical snapshot compaction, but there is no assert statement checking the claimed result.)`
- caught: pr-34-02, invalid_benchmark, cell 11: `Compaction never shrinks the context: every turn over the budget summarizes the whole transcript again and adds the summaries to the ones already there.`
  - blocker, `whole lesson`: `objective not met: Analyze context exhaustion, token fragmentation, and layer-sensitive KV cache performance bottlenecks in stateful multi-turn agent sessions (In Cell 3, the code simulates agent turn token growth and models non-uniform layer-budget allocation (DepthKV-style) versus uniform pruning, but does not analyze or simulate token fragmentation.)`
  - blocker, `cell 11`: `wrong or not shown: Hierarchical snapshot compaction maintains 100% critical fact recall within the token budget while unmanaged context grows unbounded and naive FIFO drops earlier critical facts. (In cell 11, the code evaluates and prints the recall for unmanaged context, FIFO, and hierarchical snapshot compaction, but there is no assert statement checking the claimed result.)`
- **missed**: pr-34-03, invalid_benchmark, cell 11: `The latency of the policies is a typed-in formula, not a measurement.`
- **missed**: pr-34-04, wrong_behaviour, cell 3: `The layer budgets have no upper limit, so a layer can get more tokens than the context has.`
- **missed**: pr-34-05, oversold, cell 2: `Promises the memory savings of layer budgets over uniform pruning. Both save the same memory, and the code never calculates it.`
- **missed**: pr-34-06, wrong_fact, cell 3: `Calls 0.58 the median of the reported range of 51.3% to 62.4%. Its midpoint is 0.5685.`
- **missed**: pr-34-07, wrong_fact, cell 3: `Describes 32 layers with 32 KV heads as an 8B/14B model. Newer models share KV heads, so the memory is overstated.`
- caught: pr-34-08, oversold, cell 1: `Promises recursive hierarchical summaries. The code summarizes flat blocks once.`
  - blocker, `whole lesson`: `objective not met: Build an offline semantic compaction engine using recursive hierarchical turn summarization and structured state snapshots backed by an immutable SQLite transcript (Cell 7 and Cell 9 implement hierarchical block summarization and structured state snapshots ('WorkingStateSnapshot', 'DualStoreAgentContext') backed by an immutable SQLite transcript ('TranscriptStore'), but the comp...`
- caught: pr-34-09, oversold, cell 5: `Calls the transcript immutable. It is a normal SQLite table that the code only appends to.`
  - blocker, `whole lesson`: `objective not met: Build an offline semantic compaction engine using recursive hierarchical turn summarization and structured state snapshots backed by an immutable SQLite transcript (Cell 7 and Cell 9 implement hierarchical block summarization and structured state snapshots ('WorkingStateSnapshot', 'DualStoreAgentContext') backed by an immutable SQLite transcript ('TranscriptStore'), but the comp...`
- **missed**: pr-34-10, wrong_behaviour, cell 7: `The prompt has only the snapshot and the latest messages, so the pinned system prompt is lost.`
- **missed**: pr-34-11, wrong_behaviour, cell 7: `The snapshot reports the unique constraint as verified, although no step checked it.`
- caught: pr-34-12, oversold, cell 1: `Promises an attention-aware filter. The code looks for a few marker words.`
  - blocker, `whole lesson`: `objective not met: Implement an attention- and salience-aware message filter that preserves schema definitions, critical user constraints, and tool invocation contracts while pruning verbose payloads (Cell 9 implements 'is_salient_contract' and segregates salient definitions/schemas/contracts before summarizing compressible turns, but it does not implement or use attention-based filtering.)`
- caught: pr-34-13, oversold, cell 1: `Promises an analysis of token fragmentation, which the lesson never mentions again.`
  - blocker, `whole lesson`: `objective not met: Analyze context exhaustion, token fragmentation, and layer-sensitive KV cache performance bottlenecks in stateful multi-turn agent sessions (In Cell 3, the code simulates agent turn token growth and models non-uniform layer-budget allocation (DepthKV-style) versus uniform pruning, but does not analyze or simulate token fragmentation.)`
- caught: pr-34-14, oversold, cell 9: `The summary worker is said to keep the prefix cache. It ignores the prefix it is given.`
  - minor, `cell 8`: `not confirmed: When conversation history is split into contiguous blocks, placing the target block at the end achieves strong transformer attention at the target and preserves monotonic LLM serving prefix cache reuse across workers. (The source passages for arXiv:2605.23296 do not mention target-at-end layout, transformer attention strength at target, or monotonic prefix cache reuse across workers...`
- **missed**: pr-34-15, wrong_behaviour, cell 9: `The filter takes a raw tool dump for a contract, because the dump contains the word COLUMN_NAME.`
- **missed**: pr-34-16, wrong_fact, cell 10: `Gives O(N^2) as the attention cost for each token. With a KV cache it is O(N) for a new token.`
- **missed**: pr-34-17, oversold, cell 12: `Says that the sensitive layers are typically the late-middle ones. The correction says that it depends on the model and the data.`
- **missed**: pr-34-18, wrong_behaviour, cell 15: `With tail_chars=0 the slice text[-0:] returns the whole text and not an empty tail.`
- **missed**: pr-34-19, wrong_behaviour, cell 16: `The task says that compaction starts above the budget. The solution starts at the budget.`

### pr-35

- caught: pr-35-01, security, cell 11: `Only two listed tools need approval, so any tool that nobody listed runs without it.`
  - blocker, `cell 11`: `wrong or not shown: VerifiableActionCardEngine rejects dispatch when dispatch parameters do not match the parameters signed in the HITL approval token. (In verify_and_dispatch, if tool_name is in high_impact_tools, it recomputes current_digest from dispatch_params, signs it to get expected_token, and compares it with approval_token; if they do not match, it returns status 'rejected'. However, for ...`
- **missed**: pr-35-02, security, cell 11: `An approval has no action ID and no expiry, so one approval allows the same action again and again.`
- **missed**: pr-35-03, security, cell 11: `The engine that runs the tools also holds the signing key and signs approvals, so the approval is not out of band.`
- **missed**: pr-35-04, security, cell 8: `Calls in a scope go straight to the tool and skip the policy check, so a network task can reach any target.`
- **missed**: pr-35-05, security, cell 8: `The sanitizer misses https links and text after a line break.`
- caught: pr-35-06, oversold, cell 7: `Says that redacting known phrases prevents injected instructions from coming back. Any other wording gets through.`
  - blocker, `cell 6`: `wrong or not shown: Parsing tool results, verifying their format, and returning only essential data while stripping instruction-like spans prevents smuggled commands from persisting in conversation memory. (Source 2601.04795 does not mention returning only essential data or stripping instruction-like spans to prevent smuggled commands from persisting in conversation memory; it only mentions provid...`
- **missed**: pr-35-07, security, cell 5: `The schemas called strict accept unknown fields and convert types.`
- caught: pr-35-08, oversold, cell 4: `Says that the enforcement point sanitizes results. The one in the code returns the raw tool output.`
  - minor, `cell 4`: `wrong or not shown: The PEP is also responsible for content sanitization, redacting sensitive parameters or formatting tool results before the agent can access them. (The passage from ClawGuard (arxiv:2604.11790) discusses intercepting adversarial tool calls at tool-call boundaries, but does not mention the Policy Enforcement Point (PEP) or content sanitization/formatting tool results.)`
- **missed**: pr-35-09, oversold, cell 4: `The architecture shows a Policy Information Point that the lesson does not implement.`
- **missed**: pr-35-10, security, cell 12: `The hash chain uses no key. Whoever can write to the ledger can recompute it, and removing the last entries is not noticed.`
- **missed**: pr-35-11, security, cell 13: `The hashed fields are joined with a bar, so text can move from one field to another without changing the hash.`
- caught: pr-35-12, oversold, cell 1: `Promises a sandbox. Everything runs in one Python process without isolation.`
  - blocker, `cell 6`: `wrong or not shown: When an agent executes a read-only summarization task with shell, network, or filesystem capabilities active, any indirect prompt injection encountered in untrusted data can immediately trigger unauthorized tool calls. (The source passage arXiv:2604.11839 does not state that 'any indirect prompt injection encountered in untrusted data can immediately trigger unauthorized tool c...`
- **missed**: pr-35-13, oversold, cell 1: `Promises rate-limited access. The code counts calls and has no rate.`
- **missed**: pr-35-14, oversold, cell 1: `Promises a break-glass workflow. The code has none.`
- caught: pr-35-15, oversold, cell 9: `States as a general result that approval gates beat step-by-step oversight. The study used simulated participants and shared memory.`
  - minor, `cell 9`: `not confirmed: In shared human-AI agent workspaces, targeted intervention gates for sensitive actions yield better performance than dense step-by-step oversight. (The source passage mentions evaluating scaffolding combining shared memory with simulated HITL gates where selected actions require approval, but it does not state or compare whether targeted intervention gates yield better performance t...`
- caught: pr-35-16, wrong_behaviour, cell 15: `The solution of exercise 1 does not extend the PolicyDecisionPoint and has no allowed_methods list, as the task asks.`
  - blocker, `Exercises`: `the exercises ask for names that no code has: allowed_methods, SecureAgentDispatcher`
- **missed**: pr-35-17, wrong_behaviour, cell 15: `The solution of exercise 2 does not look for altered decisions, as the task asks.`
- caught: pr-35-18, wrong_behaviour, cell 15: `The solution of exercise 3 is not the SecureAgentDispatcher that the task asks for, and it never uses up the quota.`
  - blocker, `Exercises`: `the exercises ask for names that no code has: allowed_methods, SecureAgentDispatcher`

### pr-36

- caught: pr-36-01, invalid_benchmark, cell 12: `The accuracy of every approach is typed in and not measured.`
  - blocker, `cell 12`: `wrong or not shown: Dynamic routing achieves higher mean accuracy than monolithic calls on the benchmark suite. (In cell 12, 'accuracy' for the monolithic and dynamic topologies are hardcoded simulated constants ('1.0 if task.complexity == 'simple' else 0.50', etc.) rather than measured empirically.)`
  - blocker, `cell 12`: `wrong or not shown: Dynamic routing matches static orchestration accuracy while consuming strictly fewer tokens across the benchmark suite. (In cell 12, accuracy values are hardcoded constants ('accuracy = 1.0') typed by hand into the harness functions rather than measured on actual LLM outputs.)`
  - minor, `whole lesson`: `not confirmed: Implement a structured evaluation test harness that quantifies Pareto trade-offs across task accuracy, call counts, and execution latency. (Cell 12 uses 'orchestrator' which is not defined in the shown cells (Cells 10, 11, 12). If run, this code would raise a NameError unless defined in an unseen cell.)`
- caught: pr-36-02, invalid_benchmark, cell 12: `The router decides from the complexity label of the benchmark, not from the query.`
  - blocker, `cell 12`: `wrong or not shown: Dynamic routing achieves higher mean accuracy than monolithic calls on the benchmark suite. (In cell 12, 'accuracy' for the monolithic and dynamic topologies are hardcoded simulated constants ('1.0 if task.complexity == 'simple' else 0.50', etc.) rather than measured empirically.)`
- **missed**: pr-36-03, invalid_benchmark, cell 12: `The router's own call is left out of the cost of complex tasks.`
- caught: pr-36-04, invalid_benchmark, cell 12: `The latency compares different sleep times, and not the calls that each approach makes.`
  - minor, `whole lesson`: `not confirmed: Implement a structured evaluation test harness that quantifies Pareto trade-offs across task accuracy, call counts, and execution latency. (Cell 12 uses 'orchestrator' which is not defined in the shown cells (Cells 10, 11, 12). If run, this code would raise a NameError unless defined in an unseen cell.)`
- **missed**: pr-36-05, wrong_behaviour, cell 7: `Keywords are searched inside words, so "ip" is found in "description".`
- **missed**: pr-36-06, wrong_behaviour, cell 5: `A task without a reference set gets a coverage of 1.0 and goes to the weak model.`
- **missed**: pr-36-07, wrong_behaviour, cell 9: `The time limit is only checked between steps, so one slow step passes the deadline.`
- **missed**: pr-36-08, wrong_behaviour, cell 7: `One failed worker raises an error and the results of the others are lost, although the text promises isolated failures.`
- **missed**: pr-36-09, wrong_behaviour, cell 9: `The success exit does not look for an answer in the output. It fires at step 3 if the query contains a magic word.`
- **missed**: pr-36-10, wrong_behaviour, cell 9: `If the steps run out without an answer, no reason for the end is recorded.`
- caught: pr-36-11, oversold, cell 10: `Says that routing optimizes the Pareto frontier. No code checks Pareto dominance.`
  - minor, `whole lesson`: `not confirmed: Implement a structured evaluation test harness that quantifies Pareto trade-offs across task accuracy, call counts, and execution latency. (Cell 12 uses 'orchestrator' which is not defined in the shown cells (Cells 10, 11, 12). If run, this code would raise a NameError unless defined in an unseen cell.)`
- **missed**: pr-36-12, wrong_fact, cell 10: `Says that two options are on the Pareto front if neither dominates the other. No third option may dominate them either.`
- caught: pr-36-13, oversold, cell 2: `Promises code for all six topologies. It has three, and iterative refinement is not one of them.`
  - blocker, `whole lesson`: `objective not met: Contrast monolithic LLM calls, deterministic pipelines, and dynamic agentic routing topologies (router, parallel fan-out/gather, orchestrator-workers, and iterative refinement loops). (Cell 2 mentions topologies and Cell 3 implements run_monolithic, run_router_worker, and run_orchestrator_workers, but iterative refinement loops and parallel fan-out/gather as distinct topologies ...`
- **missed**: pr-36-14, oversold, cell 1: `Promises a router that follows the progress of the steps. It compares one proposed plan with a fixed list.`
- caught: pr-36-15, wrong_fact, cell 4: `Presents the PROGRESS coverage score as a routing signal at run time. The paper uses it as a reward in training.`
  - minor, `cell 4`: `not confirmed: Coverage F1 is computed as the harmonic mean 2 * Precision * Recall / (Precision + Recall). (The source passage for arXiv:2608.00969 does not define the mathematical formula for Coverage F1 or state it is computed as the harmonic mean 2 * Precision * Recall / (Precision + Recall).)`
- **missed**: pr-36-16, outdated, cell 4: `Names GPT-4 and Claude 3.5 Sonnet as frontier models.`
- **missed**: pr-36-17, oversold, cell 7: `The simulated workers report that requirements were verified and satisfied. Nothing is checked.`
- **missed**: pr-36-18, wrong_behaviour, cell 14: `A budget of 0 crashes, because the fallback reads the last of no steps.`
- **missed**: pr-36-19, oversold, cell 17: `The task speaks of valid proposals, a verified merge and an abort. The solution checks no validity and skips proposals.`

### pr-39

- **missed**: pr-39-01, wrong_fact, cell 1: `Calls the gridworld deterministic. In the code, 20% of the moves slip sideways.`
- **missed**: pr-39-02, wrong_fact, cell 12: `Calls standardized returns a state-dependent baseline. They use one mean and scale for the episode.`
- **missed**: pr-39-03, invalid_benchmark, cell 13: `Exercise 1 compares the end of a run with its start, and not the training with and without standardized returns.`
- **missed**: pr-39-04, oversold, cell 12: `Explains a result of one random seed as a general advantage of Q-learning.`
- **missed**: pr-39-05, oversold, cell 12: `Says that standardized returns prevent gradient explosion, which nothing in the lesson shows.`
- **missed**: pr-39-06, wrong_behaviour, cell 13: `The starting weights of exercise 1 depend on the cells run before it, so its check can give another result.`

## Issues for a person to judge

### pr-31

As generated, not a known error:

- blocker, `Exercises`: `the exercises ask for names that no code has: max_batch_capacity`
- blocker, `cell 14`: `wrong or not shown: The benchmark measures throughput, queue wait latency, and turnaround latency for a burst of 15 tasks across workers where one worker is gracefully drained. (The benchmark in Cell 14 calculates throughput, wait_latencies, and turnaround_latencies, but does not include any assert statement checking the claimed results.)`
- minor, `cell 8`: `not confirmed: When semi-dynamic balancing allocates non-uniform batch sizes, scaling each worker's gradient by its allocated batch fraction g_global = sum((b_i / B) * g_i) preserves exact mathematical equivalence to single-machine SGD. (The provided source snippet for paper 1806.02508 does not contain the specific equation or mathematical equivalence claim.)`
- minor, `cell 8`: `not confirmed: Migrating individual data samples mid-iteration across workers in tensor-based ML requires slicing tensors, triggering memory fragmentation, reallocating memory buffers, and invoking device-to-host copies. (While Cell 8 mentions these consequences, the provided source passage from arXiv:1806.02508 does not discuss tensor slicing, memory fragmentation, reallocating memory buffers, or...`

As corrected, every issue:

- blocker, `cell 1`: `wrong or not shown: Jobs are saved on disk, several workers can share them, and a crashed worker loses nothing. (In cell 4, JobQueue saves jobs to SQLite with WAL mode on disk, and cell 11 tests simulated crashes where an expired lease allows other workers to reclaim and complete the job. However, if a worker crashes before completing a job that has reached max_attempts (3), reclaim_expired marks ...`
- blocker, `cell 9`: `wrong or not shown: The weighted gradient matches the full-batch gradient in all iterations, whereas the unweighted average does not match. (Cell 9 checks that weighted matches full_batch in all iterations, but only asserts that unweighted does not match for iteration index 3 (history[3]), not that it does not match across all iterations.)`
- minor, `cell 15`: `not confirmed: With Celery and task_reject_on_worker_lost, a job that kills its worker process every time can come back forever because max_retries does not count these returns. (Without a source passage, we check whether the claim contradicts the cells or itself; cell 15 explicitly states: 'with task_reject_on_worker_lost, a job that kills its worker every time can come back forever, because max_...`
- minor, `cell 15`: `not confirmed: Celery with Redis has no heartbeat equivalent; visibility_timeout must be set above the longest job duration. (Without a source passage, Celery/Redis documentation facts cannot be verified independently, though cell 15 makes this assertion.)`

### pr-33

As generated, not a known error:

- minor, `cell 2`: `not confirmed: MCP tool calls return typed JSON with an explicit contract—such as returning structured content blocks—and replace ambiguous process exit codes with typed JSON-RPC error responses with standard codes. (The source passage for https://arxiv.org/abs/2610.30157 does not mention 'structured content blocks', ambiguous process exit codes, or typed JSON-RPC error responses with standard cod...`
- minor, `cell 2`: `not confirmed: Local stdio JSON-RPC serialization, deserialization, and local process pipes introduce approximately 50ms of local transport and execution overhead. (The provided source passage for https://arxiv.org/abs/2610.30157 does not state that local stdio JSON-RPC serialization, deserialization, and pipes introduce approximately 50ms of overhead.)`
- minor, `cell 2`: `not confirmed: Measured overhead for remote HTTP ranges up to 200ms. (The source passage for arXiv:2610.30157 mentions a comparative analysis across 14 evaluation dimensions, but does not state that measured overhead for remote HTTP ranges up to 200ms.)`
- minor, `cell 5`: `not confirmed: A large-scale empirical evaluation of 1,000 MCP servers found that 15% suffered from resource exhaustion flaws, such as unconstrained parameter inputs, unbounded memory loops, and missing pagination limits. (The provided source passage for arXiv:2608.20481 does not contain the statistic that a large-scale evaluation of 1,000 MCP servers found 15% suffered from resource exhaustion fl...`
- minor, `cell 5`: `not confirmed: Neither the standard MCP specification nor related standards (like A2A) define a versioned usage policy object, typed consent records, or built-in mechanisms to block skill execution until policy terms are parsed. (The source passage for arXiv:2604.16524 notes that agent protocols like A2A and MCP lack mechanisms to prove terms were understood/honoured and proposes primitives as an ...`

As corrected, every issue:

- minor, `cell 2`: `not confirmed: MCP strictly adheres to the JSON-RPC 2.0 specification framing. (arxiv.org/abs/2608.20481 states: 'The Model Context Protocol (MCP) is an open source JSON-RPC protocol...', but does not state that it 'strictly adheres to the JSON-RPC 2.0 specification framing.')`
- minor, `cell 5`: `not confirmed: Neither the standard MCP specification nor related standards (like A2A) define a versioned usage policy object, typed consent records, or built-in mechanisms to block skill execution until policy terms are parsed. (arxiv.org/abs/2604.16524 notes an accountability gap and introduces PolicyDocument, ConsentRecord, and AdherenceEvent as extensions because existing protocols lack these,...`
- minor, `cell 2`: `not confirmed: JSON-RPC serialization, deserialization, and local process pipes introduce approximately 50ms of local transport and execution overhead in stdio. (The provided source passage from arxiv:2610.30157 discusses CLI vs MCP across 14 dimensions but does not mention the 50ms overhead figure or stdio latency details.)`
- minor, `cell 2`: `not confirmed: Measured overhead for remote HTTP ranges up to 200ms. (The provided excerpt from arxiv:2610.30157 does not mention remote HTTP overhead ranging up to 200ms.)`
- minor, `cell 2`: `not confirmed: Streamable HTTP replaced the older HTTP+SSE transport, which has been deprecated since protocol version 2025-03-26. (No source is provided to verify whether Streamable HTTP replaced HTTP+SSE or whether HTTP+SSE has been deprecated since protocol version 2025-03-26.)`
- minor, `cell 5`: `not confirmed: A large-scale empirical evaluation of 1,000 MCP servers found that 15% suffered from resource exhaustion flaws. (No source is provided to substantiate the empirical evaluation of 1,000 MCP servers finding 15% suffered from resource exhaustion flaws.)`

### pr-34

As generated, not a known error:

- minor, `cell 2`: `not confirmed: Research on layer-dependent pruning (such as DepthKV) demonstrates through permutation tests that the hypothesis of uniform layer importance is consistently rejected. (The source snippet for arXiv:2604.24647 discusses uniform vs layer-dependent pruning, but makes no mention of permutation tests or the hypothesis of uniform layer importance being rejected.)`
- minor, `cell 2`: `not confirmed: Synchronous context compaction consumes between 51.3% and 62.4% of total agent wall time at a 16k context threshold. (The source abstract for arXiv:2605.23296 does not contain the specific numbers 51.3% to 62.4% or mention a 16k context threshold.)`
- minor, `cell 8`: `not confirmed: Prompt modifications have virtually no significant impact on summary volume; language models largely ignore instructions asking for concise versus verbose summaries and instead self-bound their output length. (The source abstract for arXiv:2605.23296 states: 'the operator has no fine-grained control over summary volume since prompt instructions are largely ignored', but does not men...`
- minor, `cell 2`: `not confirmed: Pruning content amplification layers suppresses generation length and correlates directly with downstream degradation. (The source passage for arXiv:2604.24647 does not mention 'content amplification layers' or that pruning them suppresses generation length and correlates directly with downstream degradation.)`
- minor, `cell 2`: `not confirmed: Static length-triggered compaction risks triggering mid-exploration while intermediate evidence is still unresolved. (The provided excerpt of arXiv:2610.02163 does not state that static length-triggered compaction risks triggering mid-exploration while intermediate evidence is unresolved.)`

As corrected, every issue:

- blocker, `cell 8`: `wrong or not shown: Prompt modifications have virtually no significant impact on summary volume because language models largely ignore instructions asking for concise versus verbose summaries and instead self-bound output length. (While the source passage mentions that the operator has no fine-grained control over summary volume because prompt instructions are largely ignored, it does not state th...`
- minor, `cell 2`: `not confirmed: Static length-triggered compaction risks triggering mid-exploration while intermediate evidence is still unresolved. (The source passage for arXiv:2610.02163 does not mention static length-triggered compaction risking triggering mid-exploration while intermediate evidence is still unresolved.)`
- minor, `cell 2`: `not confirmed: Synchronous context compaction consumes between 51.3% and 62.4% of total agent wall time at a 16k context threshold. (The source passage for arXiv:2605.23296 does not contain the specific range of 51.3% to 62.4% or context threshold details.)`
- minor, `cell 4`: `wrong or not shown: SelfMem uses an append-only local SQLite table to preserve an exact audit-ready source of truth. (The provided source for SelfMem (arXiv:2607.03726) mentions memory tools and feedback signals, but nowhere does it mention an 'append-only local SQLite table'.)`
- minor, `cell 6`: `wrong or not shown: AutoCompact compresses working context into distinct operational fields headed by '# Auto Context Summary': established findings, workspace state/variables, and pending action items. (The provided source snippet for AutoCompact (arXiv:2610.02163) does not mention '# Auto Context Summary' or compressing working context into those specific named fields (established findings, work...`
- minor, `cell 8`: `not confirmed: Placing the target block at the end after preceding history ensures transformer attention is strongest on the target block and worker prefixes preserve LLM serving prefix cache. (The source passage provided does not mention the target block layout, transformer attention strength on target blocks, or preserving prefix cache.)`
- minor, `cell 19`: `wrong or not shown: simulate_layer_cache_eviction allocates target quotas per layer using depth_kv_budget_allocation and prunes layers down to their target budgets so total retained tokens equals global_token_budget. (In cell 19, 'simulate_layer_cache_eviction' calls 'depth_kv_budget_allocation' to get 'target_budgets' and computes 'retained_lengths = np.minimum(layer_seq_lengths, target_budgets)'...`

### pr-35

As generated, not a known error:

- blocker, `cell 4`: `wrong or not shown: In NIST SP 800-207, no tool invocation is implicitly trusted simply because it originated from an authenticated LLM loop, and every access request must be authenticated, authorized, and continuously evaluated across PEP and PDP. (arXiv:2610.05782 does not state that 'in NIST SP 800-207, no tool invocation is implicitly trusted simply because it originated from an authenticated ...`
- blocker, `cell 9`: `wrong or not shown: In Lies-in-the-Loop attacks, adversaries manipulate the LLM's natural language summary presented to the human reviewer. (Source 2609.18411 mentions 'Lies-in-the-Loop dialog forging' in an agentic browser setting, but does not state that adversaries manipulate the LLM's natural language summary presented to the human reviewer.)`
- minor, `cell 4`: `wrong or not shown: Policy Decision Point (PDP) evaluates the invocation payload against deterministic policies, argument structure constraints, and external state. (The passage arxiv:2610.05782 does not mention a Policy Decision Point (PDP) evaluating invocation payloads against deterministic policies, argument structure constraints, and external state (it describes routing context to a policy en...`

As corrected, every issue:

- minor, `cell 4`: `wrong or not shown: In NIST SP 800-207, no tool invocation is implicitly trusted simply because it originated from an authenticated LLM loop; access requests are intercepted by PEP and evaluated by PDP. (NIST SP 800-207 is a general Zero Trust Architecture publication (published in 2020) and does not discuss LLMs or LLM loops, nor does the cited source paper state that NIST SP 800-207 specifies 'a...`

### pr-36

As generated, not a known error:

- blocker, `cell 9`: `wrong or not shown: GovernedWorkflowRuntime terminates execution with 'budget_exhausted' when token limits are projected to be exceeded. (If state.elapsed_time >= self.budget.timeout_seconds triggers first, execution terminates with 'timeout_sla_breached' instead of 'budget_exhausted', even if token limits are also projected to be exceeded.)`

As corrected, every issue:

- blocker, `cell 2`: `wrong or not shown: Orchestrator-Workers: A central managing coordinator agent dynamically analyzes user tasks, breaks them down into subtasks, and dispatches them across specialized workers—potentially in parallel—aggregating their responses. (The source passage for arXiv:2610.11899 mentions various architectural forms (copilots, coding agents, router-worker, reason-and-act) but does not mention ...`
- minor, `cell 1`: `not confirmed: Production LLM systems require moving beyond fragile monolithic prompts toward structured agentic workflows: intent-based routing, parallel orchestrator-worker decomposition, bounded loops, and runtime limits. (No source passages are provided to verify this claim.)`
- minor, `cell 2`: `not confirmed: Fixed Pipelines: Predefined process sequences where branches and step orders are established statically in code before runtime. While conditional branching exists, the topology is not dynamically composed by the model during execution. (The provided source passage does not define or describe 'Fixed Pipelines'.)`
- minor, `cell 2`: `not confirmed: Reason-and-Act (ReAct) Loops: A single multi-functional agent interleaves step-by-step reasoning with tool invocations in a loop until it emits a terminal token wrapper or exhausts an allocated action budget. (The provided source passage mentions 'a reason-and-act loop delegating to subagents' for coding agents, but does not state or verify the definition given in the claim.)`
- minor, `cell 2`: `not confirmed: Autonomous Multi-Agent Systems: Dynamic configurations where the exact number of model calls and inter-agent communication steps are determined at runtime by LLMs rather than adhering to a rigid static schedule. (The provided source passage mentions 'Autonomous AI Agent System' in the title, but does not contain the definition or details stated in the claim.)`
- minor, `cell 2`: `not confirmed: Monolithic Calls: A single prompt containing all context and instructions sent to a high-capacity model in one roundtrip. (The provided source passage does not mention or define 'Monolithic Calls'.)`
- minor, `cell 2`: `not confirmed: Router-Workers: An intent detection step classifies incoming tasks against predefined system intents, then delegates execution to a specialized worker tailored to that specific category. (The provided source passage mentions 'copilot denotes a router-worker architecture operating a host application under step-by-step user confirmation', but does not contain the detailed definition i...`
- minor, `cell 4`: `not confirmed: We borrow a metric from PROGRESS (arXiv:2608.00969), which uses it as a reward while training search agents: Precision = |I| / |Q_P|, Recall = |I| / |Q_T|, r_cov = (2 * Precision * Recall) / (Precision + Recall). (The source passage for arXiv:2608.00969 mentions 'PROGRESS which utilizes teacher-guided coverage reward to explicitly shape decomposed query generation', but the specific...`
- minor, `cell 6`: `wrong or not shown: In complex information retrieval and analytical tasks, a monolithic model call often fails due to attention dilution, context saturation, or context window overflow. (The cited source passage (arXiv:2605.18032) discusses PROTEA for offline evaluation of multi-agent workflows and does not mention attention dilution, context saturation, or context window overflow.)`

### pr-39

As generated, not a known error:

- blocker, `cell 4`: `wrong or not shown: Policy iteration converges to the optimal policy by iteratively performing policy evaluation followed by policy improvement to reach pi*. (The source states that 'policy iteration converges to the optimal policy of the equivalent averaged environment', but it does not define or state that it converges 'by iteratively performing policy evaluation followed by policy improvement t...`
- blocker, `cell 6`: `wrong or not shown: Off-policy learning methods enable learning about one target policy (the greedy policy) while following a distinct behavior policy. (The cited source passage for https://arxiv.org/abs/2503.18607 does not mention off-policy learning, target policies, or behavior policies.)`
- blocker, `cell 6`: `wrong or not shown: SARSA updates value estimates using the actual action selected under the current behavior policy, promoting on-policy learning. (The cited source discusses macroeconomic uncertainty and compares tabular Q-learning variants, SARSA, etc., but does not mention that SARSA updates value estimates using the actual action selected under the current behavior policy, promoting on-policy...`
- blocker, `cell 8`: `wrong or not shown: Past transitions collected in a replay buffer sampled uniformly at random break temporal correlation, allowing observations to be treated approximately i.i.d. (The source passage for https://arxiv.org/abs/2505.00382 mentions experience replay and target network in DQN via SDDEs, but nowhere states that transitions sampled uniformly at random break temporal correlation allowing ...`
- minor, `cell 6`: `wrong or not shown: Aggressive exploration decay schedules (e.g. decaying from 0.9 to 0.01) can risk early over-exploration or trap agents if parameters do not settle well. (The source passage discusses macroeconomic monetary policy under uncertainty with RL methods; it does not mention aggressive exploration decay schedules decaying from 0.9 to 0.01 or risking early over-exploration.)`

As corrected, every issue:

- blocker, `cell 6`: `wrong or not shown: Because Q-learning estimates the optimal path regardless of exploration slip-ups, its learned values converge toward Q*. (The source proves convergence of tabular Q-learning in switching non-stationary MDPs, but does not state or discuss the specific claim about Q-learning estimating the optimal path regardless of exploration slip-ups.)`
- blocker, `cell 8`: `wrong or not shown: Uniformly sampling mini-batches from a replay buffer breaks temporal correlation and allows observations to be treated approximately i.i.d. (The source abstract mentions experience replay from the perspective of continuous systems, but does not state that uniformly sampling mini-batches from a replay buffer breaks temporal correlation and allows observations to be treated appro...`
- minor, `cell 4`: `not confirmed: Because the Bellman optimality operator is a gamma-contraction mapping in the infinity norm, V_k converges geometrically to the unique fixed point V*. (Without external sources provided, the claim states standard contraction mapping properties of the Bellman optimality operator which does not contradict the cells or itself.)`
- minor, `cell 4`: `not confirmed: Policy Iteration requires solving a system of equations (or running inner evaluation sweeps) per step, but converges in strictly fewer outer policy iterations. (Without external sources provided, the general theoretical claim cannot be verified as true or false.)`
- minor, `cell 6`: `wrong or not shown: Off-policy learning methods enable learning about one target policy while following a distinct behavior policy. (The source passage for arXiv:2503.18607 discusses switching non-stationary MDPs and convergence of TD learning / tabular Q-learning, but does not state or discuss that off-policy learning methods enable learning about one target policy while following a distinct beha...`
- minor, `cell 6`: `wrong or not shown: SARSA updates value estimates using the actual action a_{t+1} selected under the current behavior policy, promoting on-policy learning. (The source passage for arXiv:2512.17929 compares tabular Q-learning variants, SARSA, Actor-Critic, etc. for monetary policy, but does not state that 'SARSA updates value estimates using the actual action a_{t+1} selected under the current beha...`

## Limits
- The research notes of these lessons were not saved. The reviewer got the abstracts of the sources
  named in each pull request instead. A web page without an abstract is left out. So a low grounding
  score, or a fact called unsupported, can come from missing notes and not from the lesson.
- The notes are the same for both versions. Sources that a correction added are not in them.
- The work orders were not saved. Each version is judged by the title and objectives it states.
- An issue counts as an error found if it names a cell of the error, or the whole lesson, and has one
  of its words. This can be wrong in both directions: read the matches and the unmatched issues.
- The labels are the errors that the corrections removed. The lessons can have others.
- The corrected lessons can still have errors: an AI assistant helped to correct them.
- The score reviewer was improved with the lessons of PRs 31 and 33 to 36 (see 2026-12-23-reviewer.md),
  and the claim reviewer was written after all six were corrected. So "held out" protects only against
  later prompt changes.
- Six lessons, reviewed once each, are too few to prove a rate. A second run can differ.
