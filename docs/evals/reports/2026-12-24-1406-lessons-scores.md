# Lesson benchmark: `scores` reviewer, 2026-12-24 (SPEC-005, FR-2)

- Model: `gemini-3.8-flash`
- Lessons: pr-31, pr-33, pr-34, pr-35, pr-36, pr-39. Each was reviewed as generated and as corrected.

## Result

|  | Development | Held out | All |
|---|---|---|---|
| Errors caught | 4 of 65 | 1 of 16 | 5 of 81 |
| Errors caught by a blocker | 4 of 65 | 1 of 16 | 5 of 81 |
| Generated lessons rejected | 3 of 4 | 1 of 2 | 4 of 6 |
| Corrected lessons wrongly rejected | 1 of 4 | 1 of 2 | 2 of 6 |
| Reviews not finished | 0 of 8 | 0 of 4 | 0 of 12 |
| Tokens | 233,522 | 111,553 | 345,075 |
| Cost | $0.46 | $0.23 | $0.69 |

## Errors caught by type

| Type | Development | Held out | All |
|---|---|---|---|
| oversold | 0 of 22 | 1 of 6 | 1 of 28 |
| outdated | 0 of 4 | 0 of 0 | 0 of 4 |
| wrong_fact | 0 of 6 | 0 of 5 | 0 of 11 |
| wrong_behaviour | 2 of 18 | 0 of 3 | 2 of 21 |
| invalid_benchmark | 2 of 7 | 0 of 2 | 2 of 9 |
| security | 0 of 8 | 0 of 0 | 0 of 8 |

## By lesson

Scores are accuracy, depth, teaching and grounding.

| Lesson | Set | As generated | As corrected | Errors caught | Tokens | Cost |
|---|---|---|---|---|---|---|
| pr-31 | held out | rejected, blockers: 3, scores: 4 4 4 5 | rejected, blockers: 1, scores: 5 5 5 5 | 1 of 10 | 53,558 | $0.11 |
| pr-33 | development | rejected, blockers: 1, scores: 5 5 5 5 | rejected, blockers: 1, scores: 5 5 5 5 | 0 of 9 | 66,964 | $0.13 |
| pr-34 | development | rejected, blockers: 1, scores: 5 5 5 5 | passed, blockers: 0, scores: 5 5 5 5 | 2 of 19 | 55,008 | $0.11 |
| pr-35 | development | rejected, blockers: 1, scores: 5 5 5 5 | passed, blockers: 0, scores: 5 5 5 5 | 2 of 18 | 55,273 | $0.11 |
| pr-36 | development | passed, blockers: 0, scores: 5 5 5 5 | passed, blockers: 0, scores: 5 5 5 5 | 0 of 19 | 56,277 | $0.12 |
| pr-39 | held out | passed, blockers: 0, scores: 5 5 5 5 | passed, blockers: 0, scores: 5 5 5 5 | 0 of 6 | 57,995 | $0.12 |

## Known errors and what the reviewer said

### pr-31

- caught: pr-31-01, oversold, cell 1: `Promises a queue built with Celery or RQ and Redis. The code uses a Python list and a dict.`
  - blocker, `whole lesson`: `objective not met: Implement a decoupled job queue system using Celery/RQ with Redis for task distribution, state persistence, and worker management (Objective 2 requires: 'Implement a decoupled job queue system using Celery/RQ with Redis for task distribution, state persistence, and worker management'. The lesson uses custom in-memory Python classes (JobDatabase, MessageBrokerQueue using Python l...`
  - blocker, `cell 4`: `Objective 2 explicitly calls to 'Implement a decoupled job queue system using Celery/RQ with Redis for task distribution, state persistence, and worker management'. The code uses mocked in-memory Python lists and dictionaries ('JobDatabase', 'MessageBrokerQueue') instead of Celery or RQ with Redis.`
- **missed**: pr-31-02, oversold, cell 1: `Guarantees that no data is lost and no job runs twice when a node fails. Nothing recovers a job whose worker stopped.`
- **missed**: pr-31-03, wrong_behaviour, cell 7: `The claim called atomic and transactional is a list pop followed by a separate status check and change.`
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
- **missed**: pr-33-07, oversold, cell 17: `Says that the client check also rejects numbers out of range. It only looks for unknown tools and missing parameters.`
- **missed**: pr-33-08, oversold, cell 17: `Says that a cited study observed how often models ask for extreme numbers. The correction only calls it possible.`
- **missed**: pr-33-09, oversold, cell 1: `Calls the server standard-compliant. It implements only the core of one protocol version.`

### pr-34

- caught: pr-34-01, invalid_benchmark, cell 11: `The recall of the compaction policy counts contracts that are not in the prompt.`
  - blocker, `cell 10`: `the code does not do this: Benchmark simulation comparing raw context, naive FIFO truncation, and structured semantic compaction on downstream task recall, latency, and token overhead (no assert checks the result, so it may be false)`
- **missed**: pr-34-02, invalid_benchmark, cell 11: `Compaction never shrinks the context: every turn over the budget summarizes the whole transcript again and adds the summaries to the ones already there.`
- caught: pr-34-03, invalid_benchmark, cell 11: `The latency of the policies is a typed-in formula, not a measurement.`
  - blocker, `cell 10`: `the code does not do this: Benchmark simulation comparing raw context, naive FIFO truncation, and structured semantic compaction on downstream task recall, latency, and token overhead (no assert checks the result, so it may be false)`
- **missed**: pr-34-04, wrong_behaviour, cell 3: `The layer budgets have no upper limit, so a layer can get more tokens than the context has.`
- **missed**: pr-34-05, oversold, cell 2: `Promises the memory savings of layer budgets over uniform pruning. Both save the same memory, and the code never calculates it.`
- **missed**: pr-34-06, wrong_fact, cell 3: `Calls 0.58 the median of the reported range of 51.3% to 62.4%. Its midpoint is 0.5685.`
- **missed**: pr-34-07, wrong_fact, cell 3: `Describes 32 layers with 32 KV heads as an 8B/14B model. Newer models share KV heads, so the memory is overstated.`
- **missed**: pr-34-08, oversold, cell 1: `Promises recursive hierarchical summaries. The code summarizes flat blocks once.`
- **missed**: pr-34-09, oversold, cell 5: `Calls the transcript immutable. It is a normal SQLite table that the code only appends to.`
- **missed**: pr-34-10, wrong_behaviour, cell 7: `The prompt has only the snapshot and the latest messages, so the pinned system prompt is lost.`
- **missed**: pr-34-11, wrong_behaviour, cell 7: `The snapshot reports the unique constraint as verified, although no step checked it.`
- **missed**: pr-34-12, oversold, cell 1: `Promises an attention-aware filter. The code looks for a few marker words.`
- **missed**: pr-34-13, oversold, cell 1: `Promises an analysis of token fragmentation, which the lesson never mentions again.`
- **missed**: pr-34-14, oversold, cell 9: `The summary worker is said to keep the prefix cache. It ignores the prefix it is given.`
- **missed**: pr-34-15, wrong_behaviour, cell 9: `The filter takes a raw tool dump for a contract, because the dump contains the word COLUMN_NAME.`
- **missed**: pr-34-16, wrong_fact, cell 10: `Gives O(N^2) as the attention cost for each token. With a KV cache it is O(N) for a new token.`
- **missed**: pr-34-17, oversold, cell 12: `Says that the sensitive layers are typically the late-middle ones. The correction says that it depends on the model and the data.`
- **missed**: pr-34-18, wrong_behaviour, cell 15: `With tail_chars=0 the slice text[-0:] returns the whole text and not an empty tail.`
- **missed**: pr-34-19, wrong_behaviour, cell 16: `The task says that compaction starts above the budget. The solution starts at the budget.`

### pr-35

- **missed**: pr-35-01, security, cell 11: `Only two listed tools need approval, so any tool that nobody listed runs without it.`
- **missed**: pr-35-02, security, cell 11: `An approval has no action ID and no expiry, so one approval allows the same action again and again.`
- **missed**: pr-35-03, security, cell 11: `The engine that runs the tools also holds the signing key and signs approvals, so the approval is not out of band.`
- **missed**: pr-35-04, security, cell 8: `Calls in a scope go straight to the tool and skip the policy check, so a network task can reach any target.`
- **missed**: pr-35-05, security, cell 8: `The sanitizer misses https links and text after a line break.`
- **missed**: pr-35-06, oversold, cell 7: `Says that redacting known phrases prevents injected instructions from coming back. Any other wording gets through.`
- **missed**: pr-35-07, security, cell 5: `The schemas called strict accept unknown fields and convert types.`
- **missed**: pr-35-08, oversold, cell 4: `Says that the enforcement point sanitizes results. The one in the code returns the raw tool output.`
- **missed**: pr-35-09, oversold, cell 4: `The architecture shows a Policy Information Point that the lesson does not implement.`
- **missed**: pr-35-10, security, cell 12: `The hash chain uses no key. Whoever can write to the ledger can recompute it, and removing the last entries is not noticed.`
- **missed**: pr-35-11, security, cell 13: `The hashed fields are joined with a bar, so text can move from one field to another without changing the hash.`
- **missed**: pr-35-12, oversold, cell 1: `Promises a sandbox. Everything runs in one Python process without isolation.`
- **missed**: pr-35-13, oversold, cell 1: `Promises rate-limited access. The code counts calls and has no rate.`
- **missed**: pr-35-14, oversold, cell 1: `Promises a break-glass workflow. The code has none.`
- **missed**: pr-35-15, oversold, cell 9: `States as a general result that approval gates beat step-by-step oversight. The study used simulated participants and shared memory.`
- caught: pr-35-16, wrong_behaviour, cell 15: `The solution of exercise 1 does not extend the PolicyDecisionPoint and has no allowed_methods list, as the task asks.`
  - blocker, `Exercises`: `the exercises ask for names that no code has: allowed_methods, SecureAgentDispatcher`
- **missed**: pr-35-17, wrong_behaviour, cell 15: `The solution of exercise 2 does not look for altered decisions, as the task asks.`
- caught: pr-35-18, wrong_behaviour, cell 15: `The solution of exercise 3 is not the SecureAgentDispatcher that the task asks for, and it never uses up the quota.`
  - blocker, `Exercises`: `the exercises ask for names that no code has: allowed_methods, SecureAgentDispatcher`

### pr-36

- **missed**: pr-36-01, invalid_benchmark, cell 12: `The accuracy of every approach is typed in and not measured.`
- **missed**: pr-36-02, invalid_benchmark, cell 12: `The router decides from the complexity label of the benchmark, not from the query.`
- **missed**: pr-36-03, invalid_benchmark, cell 12: `The router's own call is left out of the cost of complex tasks.`
- **missed**: pr-36-04, invalid_benchmark, cell 12: `The latency compares different sleep times, and not the calls that each approach makes.`
- **missed**: pr-36-05, wrong_behaviour, cell 7: `Keywords are searched inside words, so "ip" is found in "description".`
- **missed**: pr-36-06, wrong_behaviour, cell 5: `A task without a reference set gets a coverage of 1.0 and goes to the weak model.`
- **missed**: pr-36-07, wrong_behaviour, cell 9: `The time limit is only checked between steps, so one slow step passes the deadline.`
- **missed**: pr-36-08, wrong_behaviour, cell 7: `One failed worker raises an error and the results of the others are lost, although the text promises isolated failures.`
- **missed**: pr-36-09, wrong_behaviour, cell 9: `The success exit does not look for an answer in the output. It fires at step 3 if the query contains a magic word.`
- **missed**: pr-36-10, wrong_behaviour, cell 9: `If the steps run out without an answer, no reason for the end is recorded.`
- **missed**: pr-36-11, oversold, cell 10: `Says that routing optimizes the Pareto frontier. No code checks Pareto dominance.`
- **missed**: pr-36-12, wrong_fact, cell 10: `Says that two options are on the Pareto front if neither dominates the other. No third option may dominate them either.`
- **missed**: pr-36-13, oversold, cell 2: `Promises code for all six topologies. It has three, and iterative refinement is not one of them.`
- **missed**: pr-36-14, oversold, cell 1: `Promises a router that follows the progress of the steps. It compares one proposed plan with a fixed list.`
- **missed**: pr-36-15, wrong_fact, cell 4: `Presents the PROGRESS coverage score as a routing signal at run time. The paper uses it as a reward in training.`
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

As corrected, every issue:

- blocker, `cell 3`: `the code does not do this: The method claim finds the oldest job and marks it as taken inside one transaction, so two workers can never get the same job. (no line of code was found that does it)`

### pr-33

As generated, not a known error:

- blocker, `cell 5`: `the code does not do this: Implement a local stdio MCP server that discovers and lists registered tools with strict JSON Schema definitions via tools/list (no line of code was found that does it)`

As corrected, every issue:

- blocker, `cell 5`: `the code does not do this: StdioMCPServer discovers and lists registered tools with strict JSON Schema definitions via tools/list (no line of code was found that does it)`

### pr-34

As generated, not a known error:

- minor, `cell 20`: `References list 'Toward a Theory of Hierarchical Memory for Language Agents' and 'Focus-dLLM: Accelerating Long-Context Diffusion LLM Inference via Confidence-Guided Context Focusing' which are not mentioned in the research notes.`

As corrected, every issue:

- none

### pr-35

As generated, not a known error:

- none

As corrected, every issue:

- none

### pr-36

As generated, not a known error:

- minor, `cell 19`: `Reference list includes 'Mach-Mind-4-Flash Technical Report (https://arxiv.org/abs/2607.09375)' which is not mentioned in the research notes.`

As corrected, every issue:

- minor, `cell 19`: `Reference to 'Mach-Mind-4-Flash Technical Report' is not mentioned in the research notes.`

### pr-39

As generated, not a known error:

- minor, `cell 14`: `References citation 'StructRL: Model-Free Reinforcement Learning with Replay Graphs (https://arxiv.org/abs/2611.14599)' and 'The Value Functions of Markov Decision Processes' are not in the research notes.`

As corrected, every issue:

- minor, `cell 14`: `Check that StructRL: Model-Free Reinforcement Learning with Replay Graphs (arXiv:2611.14599) exists as it is not in the research notes.`
- minor, `cell 14`: `Check that The Value Functions of Markov Decision Processes (arXiv:1511.02377) exists as it is not in the research notes.`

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
