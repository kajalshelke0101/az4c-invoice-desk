# Invoice exception desk (UC1)

Checks one supplier invoice and decides **pay**, **hold** or **escalate**. Parts A and B.

## Run (Python 3.12, no third-party packages)

    cd code
    cp .env.example .env      # add GROQ_API_KEY and GEMINI_API_KEY
    python -m app run --case ../samples/UC1-S02.json --out out/UC1-S02.json
    python -m app approve <run_id> --action approve        # or reject, or change --decision hold
    python -m app.web                                      # approval screen on http://127.0.0.1:8000
    python -m app eval --cases tests/cases                 # writes tests/score.json
    python -m unittest tests.test_offline                  # no keys needed

Point at another copy of the pack with `DATA_DIR`. Traces (every model call) are in `out/traces/<trace_id>.jsonl`.

## Design

See `docs/architecture.md`. The rule I followed: **models plan and explain; code calculates and decides.**

- The orchestrator model picks specialists from cheap signals. A policy guardrail sets the minimum team, so a
  poor plan cannot skip a required check. A clean invoice gets two agents; others get more.
- Each specialist calls its tool through the model. Its answer is compared with the tool output and retried if
  wrong. Findings, amounts and the decision always come from the tools and the AP policy order (7.1).
- The orchestrator cross-checks the reports and sends work back, twice at most.
- Vendor emails are untrusted. Only the correspondence agent reads them, and nothing it says can change a decision.
- Failures: 429/5xx are retried with backoff, then the other provider is used. If a model is still unavailable or
  wrong, the tool result is used, the run is marked `degraded` and a person must approve it. A check that could
  not run never results in payment.
- Paused runs are JSON files in `runs/`, so they survive a restart.

## Models

| Role | Default | Why |
| --- | --- | --- |
| Orchestrator | groq:openai/gpt-oss-120b | stronger planning, one short call |
| Specialists | gemini:gemini-3.5-flash-lite | cheap tool calling, separate rate limit |

Change them with `ORCHESTRATOR_MODEL` and `SPECIALIST_MODEL`.

## Limits and my interpretations

- Because code decides, the score measures the policy logic more than model quality.
- An invoice that already has a payment is treated as DUPLICATE (the policy does not say this explicitly).
- In a duplicate pair, only the later or unpaid copy is flagged.
- The expected answers in `tests/` were drafted with AI help from the policy and tables: see AI_USAGE.md.
