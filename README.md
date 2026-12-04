# Traceback

**From production failure to evidence-backed root cause.**

Traceback investigates incidents in distributed applications. It detects anomalous service behaviour from metrics,
traces and logs, reconstructs the service dependency graph from traces, ranks root-cause candidates, lets a local LLM
propose competing hypotheses and choose read-only diagnostic tools, verifies every claim against stored evidence, and
either reports a cited diagnosis or abstains.

Everything runs locally and for free: open-weight models through Ollama, PostgreSQL, Prometheus, Jaeger and Loki. No
paid API is required or ever selected as a fallback.

> Traceback is a portfolio and research project. It has been evaluated on a small public benchmark subset and a
> synthetic laboratory (see [Results](#results) and [Known limitations](#known-limitations)). It is not production
> software and has no production users.

## The problem

Debugging a distributed failure means correlating metrics, logs, traces, dependency structure and recent changes by
hand. Symptoms propagate: when `payment` slows down, `checkout` and `gateway` look broken too, and the loudest service
is rarely the cause. An LLM alone, given a pile of telemetry, tends to blame whichever service is mentioned most.

## What is different

- **Statistics first, LLM second.** Median/MAD scoring, ruptures change-points and an Isolation Forest trained on a
  healthy reference window find and group anomalies. Healthy traffic spikes are not incidents.
- **Graph-aware ranking.** The service graph is rebuilt from spans (NetworkX). Candidates are scored by an interpretable
  weighted ranker (anomaly severity, temporal precedence, error propagation, log and trace evidence, contradictions,
  change events, data completeness). Per-feature contributions are persisted and shown in the UI. A learned
  (logistic-regression) ranker over the same features is available for comparison. Scores are rankings, not
  probabilities.
- **A hand-written investigation loop.** The main engine uses no LangChain or LangGraph. A bounded, checkpointed
  state machine with explicit hypothesis states, budgets (time, tool calls, model calls, tokens, retries),
  duplicate-call rejection, cancellation and resume after worker restarts.
- **Typed read-only tools.** Eleven diagnostic tools with schemas, timeouts and result-size limits. The model can ask
  for a tool; it cannot run shell commands, SQL, arbitrary URLs or read files outside a configured root.
- **Evidence verification.** Citations must resolve to stored evidence of the same incident, and the cited record must
  actually support the claim (deterministic service/timestamp/number checks plus a local semantic judge). Fabricated
  IDs are rejected; unsupported claims are marked uncertain or dropped.
- **Abstention.** When no claim is verified the system says so instead of guessing. Confidence is qualitative unless a
  calibrator fitted on held-out data backs it.
- **Telemetry is untrusted.** Log text and source code are fenced as data in prompts and never override investigation
  rules.

## Architecture

```mermaid
flowchart LR
  Lab[Instrumented lab<br/>gateway, checkout, inventory, payment] --> Otel[OpenTelemetry Collector]
  Otel --> Prom[Prometheus] & Jaeger & Loki
  Prom & Jaeger & Loki --> Ing[Ingestion + normalization]
  Rec[Recorded snapshots / RCAEval] --> Ing
  Ing --> Det[Incident detection]
  Det --> API[(PostgreSQL)]
  API <--> Worker[Investigation worker]
  Worker --> Eng[Ranker, hypotheses, tools, verification, confidence]
  Eng <--> Ollama[Ollama, native Metal]
  API <--> Web[FastAPI + React dashboard]
```

- `tracebackEngine/` is the library: ingestion, anomalies, topology, logIntelligence, investigation, diagnosticTools,
  evidence, confidence, inference, persistence, reporting. It depends only on a `TelemetrySource` protocol, so it
  analyses recorded incidents with the lab switched off.
- `apps/api` (FastAPI, SSE with resumable event IDs), `apps/worker` (PostgreSQL job queue with leases, at-least-once,
  idempotent via stable IDs and upserts), `apps/web` (React, Vite, Tailwind, shadcn/ui, Cytoscape, ECharts).
- `lab/` is the fault-injection laboratory: four HTTP services plus PostgreSQL, bounded and reversible faults, ground
  truth stored outside anything the engine can read.
- `evaluations/` holds the RCAEval adapter, baselines, scorers and experiment runner.

## Quick start

Requirements: macOS or Linux, Docker, [uv](https://docs.astral.sh/uv/), pnpm, and
[Ollama](https://ollama.com). Developed on an Apple M3 with 16 GB RAM.

```bash
make setup      # python + web dependencies, pulls qwen2.5:7b-instruct if Ollama is installed
make doctor     # checks memory, disk, Docker, Ollama, model, database
make dev        # Postgres in Docker; API :8001, worker, web :5173 on the host
```

Open http://localhost:5173. Without the lab you can still load recorded incidents:

```bash
make seed-recorded
```

No recorded bundles ship with the repository. First export a completed investigation with
`uv run python -m scripts.recordedIncidents export <investigationId>`.

### Hardware notes

A 7B model at Q4 needs about 5 GB. The model gateway refuses to load a model when free memory is below
`TRACEBACK_LLM_MIN_FREE_MEMORY_GB` (default 6). On a 16 GB machine running Docker and the lab, macOS often reports
about 2-3 GB free, so you may need `TRACEBACK_LLM_MIN_FREE_MEMORY_GB=2` or a smaller model
(`TRACEBACK_LLM_MODEL=qwen2.5:3b-instruct`). Ollama runs natively (Metal), not in a container.

## Demo

`make demo` starts the full stack (core + lab + OpenTelemetry, Prometheus, Jaeger, Loki) and explicitly enables
the isolated laboratory controls for both Compose projects. See
[docs/demo.md](docs/demo.md) for the scripted walkthrough: healthy graph, inject a fault, detect, investigate,
inspect hypotheses and evidence, reveal ground truth, reset.

Recorded mode (`make seed-recorded`) loads investigations you have exported yourself. They are labelled "recorded" in
the UI and their event logs are the originals; nothing is regenerated or faked.

## LangGraph agent and MCP server (optional)

Both need the `agent` extra (`make setup` installs it) and work on a prepared RCAEval case.

`tracebackEngine/agent/` is a smaller, separate LangGraph state machine: the signature ranker proposes suspects, the
model picks read-only tools, and a diagnosis is kept only if it cites collected evidence of an anomaly on the service
it blames. It is not used by the API or worker, and it has no published benchmark result yet. To try one case with a
local Ollama model, or score the whole test split:

```bash
uv run --extra agent python -m evaluations.experiments.agent --suite RE2-OB --limit 1
uv run --extra agent python -m evaluations.experiments.agent --suite RE2-OB --split test
```

`apps/mcp/` serves the signature ranking and the read-only diagnostic tools to any MCP client over stdio. Source code
inspection and laboratory controls are not exposed.

```bash
uv run --extra agent python -m apps.mcp.server --caseDir evaluations/datasets/raw/rcaeval-re2ob/<case id>
```

## Tests

```bash
make test               # Python unit tests (mock LLM only) + web unit tests
make test-integration   # needs Postgres: docker compose --profile dev up -d postgres
make test-e2e           # Playwright (API mocked at the network layer)
make lint typecheck
```

Real-model checks are marked `localModel` and run separately; CI never calls a model.

## Benchmarks

```bash
make benchmark-quick    # small RCAEval RE2-OB subset
make benchmark          # standard suite with baselines and ablations
```

Datasets are downloaded by `scripts/prepareRcaeval.py` from the official Hugging Face dataset (MIT) and are never
committed. Case IDs are anonymised before they reach the engine; labels are used for scoring, case
selection and fitting on development splits, and are never given to the engine at inference time.

## Results

The reproducible quick run completed on 2026-12-02 against six held-out RE2-OB cases from RCAEval, using
`ollama:qwen2.5:7b-instruct` on an Apple M3 with 16 GB RAM. The engine and baselines received anonymised telemetry;
labels were used only by the scorer.

| method | cases | top-1 | top-3 | MRR | evidence precision | abstention | selective accuracy | p50 latency |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| statistical anomaly ranking | 6 | 0.500 | 1.000 | 0.722 | n/a | n/a | n/a | 19.6 s |
| statistical graph ranking | 6 | 0.500 | 1.000 | 0.722 | n/a | n/a | n/a | 19.6 s |
| LLM only | 6 | 0.667 | 1.000 | 0.806 | n/a | n/a | n/a | 25.4 s |
| Traceback full | 6 | 0.667 | 1.000 | 0.833 | 0.588 | 0.167 | 0.800 | 132.7 s |

The full machine-readable run and bootstrap intervals are in
[`evaluations/results/quick-re2ob-seed0/`](evaluations/results/quick-re2ob-seed0/).

The standard run completed on all 36 RE2-OB test cases with the same model. Full results, intervals and ablations are in
[`evaluations/results/standard-re2ob-seed0/summary.md`](evaluations/results/standard-re2ob-seed0/summary.md).

| method | top-1 | top-3 | MRR |
|---|---:|---:|---:|
| statistical graph ranking | 0.639 | 0.917 | 0.778 |
| LLM only | 0.722 | 0.889 | 0.819 |
| Traceback full | 0.722 | 0.944 | 0.837 |
| Traceback with learned ranker | 0.778 | 0.944 | 0.870 |

The full system ties the LLM alone on top-1, and the intervals overlap widely.

The signature ranker (`ranker = "signature"`, off by default) uses no language model. It is a logistic regression over
per-metric shifts, fitted only on the RE2-OB train and validation cases:

| cases | top-1 | top-3 | MRR |
|---|---:|---:|---:|
| 36 held-out RE2-OB test cases | 0.944 | 1.000 | 0.972 |
| all 90 RE2-SS cases (a system it was not fitted on) | 0.967 | 0.989 | 0.978 |

These runs take the true fault injection time as the incident start, so a real detector would likely do worse. Details
and intervals are in [`evaluations/results/`](evaluations/results/).

## Known limitations

- The end-to-end LLM benchmark covers 36 test cases from one application (only the signature ranker was also scored
  on a second system), so it is not evidence of production-level accuracy.
- The local LLM is slow and memory-sensitive on 16 GB machines; latency depends heavily on Ollama warm-up, model,
  context and concurrent Docker services.
- RCAEval is a public benchmark with recorded telemetry, not live multi-tenant production traffic. The laboratory is
  synthetic and covers a bounded set of reversible faults.
- Confidence remains qualitative unless enough held-out training investigations exist to fit the calibrator. Missing
  telemetry, ambiguous evidence and unsupported claims can correctly lead to abstention.
- The current implementation has no authentication, multi-tenant isolation, HA deployment, retention policy or
  production hardening. Diagnostic tools are read-only by design, but operators should still review deployments and
  secrets before exposing the API.

## License and attribution

MIT. Benchmark data: [RCAEval](https://github.com/phamquiluan/RCAEval) (MIT), Pham et al., WWW 2025. Built with
FastAPI, SQLAlchemy, NetworkX, scikit-learn, ruptures, Drain3, OpenTelemetry, Prometheus, Jaeger, Loki, Cytoscape.js,
Apache ECharts and shadcn/ui under their respective licenses.
