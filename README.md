<h1 align="center">🔎 Traceback</h1>

<p align="center">
  <b>Who actually broke prod? A local, evidence-backed root-cause investigator for microservices.</b><br>
  <sub>Runs on your laptop. A 7B model. Zero API keys. Says "I don't know" when it doesn't.</sub>
</p>

<p align="center">
  <a href="https://github.com/sushildalavi/traceback/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/sushildalavi/traceback/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-blue">
  <img alt="TypeScript" src="https://img.shields.io/badge/dashboard-TypeScript-3178c6">
  <img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-green">
</p>

<p align="center">
  <img src="docs/images/dashboard-investigation.png" alt="An investigation in the Traceback dashboard" width="860">
</p>

## Why this exists

Picture a call chain. The payment service gets slow. Checkout calls payment, so checkout gets slow. The frontend calls
checkout, so now the frontend is on fire, and that's the graph everyone stares at.

The loudest dashboard is almost never the culprit. It's a victim. And if you hand a language model a pile of telemetry,
it tends to blame whoever shows up most often, which is the victim again, now with confidence.

I wanted to know how far a small local model can get at this, and what it takes to trust the answer. Turns out the
interesting part isn't the model.

## TL;DR

- A **plain statistical ranker** does most of the work. Per service, it measures how far each metric moved once the
  fault started (CPU, memory, disk, sockets, latency, errors, request rate) and a logistic regression turns that into a
  ranking.
- The **language model verifies instead of guessing.** It pulls evidence on the top suspect through read-only tools. The
  diagnosis only stands if that evidence shows an anomaly on the blamed service. Otherwise Traceback abstains.
- On 36 held-out cases the ranker puts the true cause **first 94% of the time** and in the top three every time.
- It's a personal research project. It has never seen production traffic, and there is no auth, so keep it off the
  open internet.

## Does it work?

I tested on [RCAEval](https://github.com/phamquiluan/RCAEval), a public benchmark of microservice incidents with known
causes. Held-out results for the signature ranker, no language model involved:

| System | Cases | Top-1 | Top-3 |
|---|---|---|---|
| Online Boutique (fitted here, test split) | 36 | **0.944** | 1.000 |
| Sock Shop (never seen) | 90 | **0.967** | 0.989 |
| Train Ticket (never seen, dozens of services) | 90 | **0.756** | 0.900 |

![Signature ranker on three benchmark systems](docs/images/systems.png)

My first design let the model drive the whole investigation. It tied with just asking the model directly and took about
seven times as long. Adding an LLM to the pipeline was not the thing that helped. The ranker was.

So the model got a new job. Letting it overrule the ranker was worse than either on its own. Letting the ranker decide
and the model check gets most of the ranker's accuracy, and adds an explanation with cited evidence. It abstained on 3
of the 36 cases and was right on 31 of the 33 it answered. It still doesn't beat the ranker on raw accuracy, and I tuned
the agent after seeing its first score on those same cases, so treat its 0.86 as a little optimistic.

![Top-1 accuracy of each approach on 36 held-out cases](docs/images/methods.png)

### Did I fool myself?

I tried hard to. Two checks:

1. **Placebo window.** Rank a window that ends *before* the fault, where there's nothing to find. Top-1 is 0.03 on
   Online Boutique and 0.08 on Sock Shop. That's chance. The ranker isn't peeking at anything it shouldn't.
2. **Wrong start time.** Every benchmark case tells you when the fault began; real life doesn't. Shifting the start by a
   minute each way:

![Ranker accuracy when the start time is wrong](docs/images/robustness.png)

A minute late costs Sock Shop about ten points (0.97 to 0.87). A minute early barely matters (0.94).

### Versus BARO

I also wrote a quick version of [BARO](https://github.com/phamquiluan/RCAEval)'s scoring step as a baseline. It's my
reimplementation from the paper's description, not the authors' code, so read it as a rough yardstick and not a verdict
on the real thing. It lands at 0.22, 0.03 and 0.30 top-1 on the three systems above, against 0.94, 0.97 and 0.76 for the
signature ranker.

### And on the lab?

Benchmarks are one thing, my own fault-injection lab is another. The ranker learned on benchmark metric names and fault
types, and it doesn't transfer to the lab's services: over 12 runs it found the true cause first 6 times, against 7 for
the simpler heuristic ranker. So the dashboard still runs the heuristic by default. Want to try the new one anyway? Set
`TRACEBACK_ENGINE_RANKER=signature`.

## How it works

```mermaid
flowchart LR
  T[Metrics, traces, logs] --> D[Anomaly detection]
  D --> R[Ranker]
  R --> A[Agent: gathers evidence with read-only tools]
  A --> V[Verification]
  V --> O[Diagnosis or abstention]
```

- **Anomaly detection** scores each metric against a healthy baseline and groups related symptoms into one incident.
- **The ranker** orders services by how likely each is to be the cause, and records what each signal contributed.
- **The agent** is a LangGraph graph around the local model. It gets ten typed, read-only tools: metrics, traces, the
  dependency graph, log templates, deployments, config. It can't run commands or read arbitrary files.
- **Verification** checks that every piece of cited evidence exists, belongs to this incident, and shows an anomaly on
  the blamed service. Anything else becomes an abstention.
- Log lines and source code reach the model as quoted data, never as instructions.

Around that sits a FastAPI service with live event streaming, a PostgreSQL job queue, a React dashboard, and a small
fault-injection lab (four services, instrumented with OpenTelemetry) that produces incidents with known causes. The
tools are also exposed over the Model Context Protocol, and there's an n8n workflow that starts an investigation from an
alert. Both work end to end on my machine; I've run the n8n flow once against the lab and tested MCP with a stdio
client, not a desktop app.

## The dashboard

An incident page rebuilds the dependency graph from traces and shows the metrics around the fault window.

![Incident page](docs/images/dashboard-incident.png)

The investigation page is where the story unfolds: ranked candidates, competing hypotheses, every tool call with the
evidence it produced, and the final diagnosis with a confidence. This one is a real run of the lab's slow-payment fault.
The model made no tool calls in that run, so the diagnosis rests on the ranking alone, and the page says plainly that the
mechanism isn't determined. I like that it admits it.

![Investigation page](docs/images/dashboard-investigation.png)

There's also an evaluation page that lists every benchmark run, checks included.

![Evaluation page](docs/images/dashboard-evaluation.png)

## Run it

You need Docker, [uv](https://docs.astral.sh/uv/), pnpm and [Ollama](https://ollama.com). I built it on an M3 MacBook
Air with 16 GB, so it isn't picky.

```bash
make setup      # dependencies, and pulls qwen2.5:7b-instruct
make doctor     # checks memory, disk, Docker, Ollama and the database
make dev        # database in Docker; API, worker and web app on the host
make demo       # adds the fault lab and the telemetry stack
```

Open http://localhost:5173 for `make dev`, or http://localhost:3000 for `make demo`. In the demo, trigger a fault on the
Laboratory page, scan for incidents, start an investigation and watch it think. The real cause stays hidden until the
investigation ends, no peeking.

A 7B model wants about 5 GB. With Docker also running on a 16 GB machine, macOS may report less free memory than the
model gateway insists on. Lower the bar with `TRACEBACK_LLM_MIN_FREE_MEMORY_GB=2`, or use a smaller model.

<details>
<summary>Reproduce the benchmark numbers</summary>

```bash
uv run python -m scripts.prepareRcaeval --suite RE2-OB --seed 0
uv run python -m evaluations.experiments.rankers --suite RE2-OB --split test --metricsOnly
uv run --extra agent python -m evaluations.experiments.agent --suite RE2-OB --split test
```

</details>

Tests: `make test`, `make test-integration` (needs PostgreSQL), and `make lint typecheck`.

## License

MIT. Benchmark data comes from RCAEval (Pham et al., WWW 2025, MIT).
