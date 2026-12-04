# Traceback

Traceback looks for the root cause of an incident in a microservice system. It reads metrics, traces and logs, ranks the
services that could be responsible, and has a small local language model check the top suspect against collected
evidence before anything is reported. If the evidence doesn't support a diagnosis, it says so and stops.

It all runs on one machine: the model is served by Ollama, and the rest is PostgreSQL, Prometheus, Jaeger and Loki. No
hosted API is involved.

This is a personal research project. I built it to find out how far a 7B model gets on root-cause analysis, and what it
takes to make the answers trustworthy. It has not been run on production traffic.

## The problem

When a service in a call chain slows down, the services that call it slow down too. The service with the loudest
dashboard is usually a victim, not the cause. A language model given a pile of telemetry tends to blame whichever
service shows up most often, which is often the wrong one.

## What I found

I tested on [RCAEval](https://github.com/phamquiluan/RCAEval), a public benchmark of microservice incidents with known
root causes. The first design let the language model drive the investigation. It matched asking the model
directly on top-1 accuracy and took about seven times as long. Adding the model to the pipeline wasn't what helped.

What helped was a plain statistical ranker. For each service it measures how far every metric (CPU, memory, disk,
sockets, latency, errors, request rate) moved after the fault began, and a logistic regression trained on a few dozen
labelled incidents turns those shifts into a ranking. The language model's job changed from deciding to checking: it
pulls evidence about the top suspect through read-only tools and the answer is kept only if that evidence shows an
anomaly on the blamed service.

![Top-1 accuracy of each approach on 36 held-out cases](docs/images/methods.png)

Letting the model overrule the ranker (orange) was worse than either on its own. Having the ranker decide and the model
verify gets most of the ranker's accuracy and adds an explanation with cited evidence, and it abstained on 3 of the 36
cases. Of the 33 it answered, 31 were right. The agent still doesn't beat the ranker on accuracy. I tuned the agent
after seeing its first result on these same 36 cases, so its 0.86 is somewhat optimistic.

The ranker was fitted on one application (Online Boutique). I then scored it on two other systems it had never seen.

![Signature ranker on three benchmark systems](docs/images/systems.png)

It holds up on Sock Shop (RE2-SS) but not as well on Train Ticket (RE2-TT), the largest of the three with dozens of services:
top-1 falls to 0.76, though the true cause is in the top three 90% of the time. The ranker doesn't transfer evenly.

Two checks guard against the result being an artifact. First, ranking a window that ends before the fault starts, where
there is nothing to find, gives 0.03 top-1 on RE2-OB and 0.08 on RE2-SS, which is chance for a dozen services.
So the ranker isn't reading the answer from somewhere it shouldn't. Second, every method in the benchmark is told when
the fault started. A real system has to detect that, so I shifted the start time by a minute each way:

![Ranker accuracy when the start time is wrong](docs/images/robustness.png)

With the start 60 seconds late, top-1 on RE2-SS drops from 0.97 to 0.87. With it 60 seconds early, it is 0.94.

## How it works

```mermaid
flowchart LR
  T[Metrics, traces, logs] --> D[Anomaly detection]
  D --> R[Ranker]
  R --> A[Agent: gathers evidence with read-only tools]
  A --> V[Verification]
  V --> O[Diagnosis or abstention]
```

- Anomaly detection scores each metric against a healthy baseline and groups related symptoms into one incident.
- The ranker orders services by how likely each is to be the cause, with the contribution of each signal recorded.
- The agent is a LangGraph graph around the local model. It can call ten typed, read-only tools (metrics, traces,
  dependency graph, log templates, deployments, configuration). It cannot run commands or read arbitrary files.
- Verification checks that every cited piece of evidence exists, belongs to the incident and shows an anomaly on the
  blamed service. Anything else becomes an abstention.
- Log lines and source code are passed to the model as quoted data and never as instructions.

Around the engine there is a FastAPI service with live event streaming, a PostgreSQL job queue for investigations, a React
dashboard, and a small fault-injection lab (four services, instrumented with OpenTelemetry) for producing incidents
with known causes. The diagnostic tools are also exposed through a Model Context Protocol server, and there is an n8n
workflow for starting an investigation from an alert.

## The dashboard

The React dashboard shows what the system does as it does it. An incident page has the dependency graph rebuilt from
traces and the metrics around the fault window.

![Incident page](docs/images/dashboard-incident.png)

The investigation page shows the ranked candidates, the competing hypotheses, each tool call with the evidence it
produced, and the final diagnosis with its confidence. This one is from a real run of the lab's slow-payment fault. The
model made no tool calls in that run, so the diagnosis comes from the ranking alone, and the page says the mechanism is
not determined.

![Investigation page](docs/images/dashboard-investigation.png)

An evaluation page lists every benchmark run, including the checks above.

![Evaluation page](docs/images/dashboard-evaluation.png)

## Running it

You need Docker, [uv](https://docs.astral.sh/uv/), pnpm and [Ollama](https://ollama.com). I developed it on an M3
MacBook Air with 16 GB of memory.

```bash
make setup      # dependencies, and pulls qwen2.5:7b-instruct
make doctor     # checks memory, disk, Docker, Ollama and the database
make dev        # database in Docker; API, worker and web app on the host
make demo       # adds the fault lab and the telemetry stack
```

Open http://localhost:5173 for `make dev`, or http://localhost:3000 for `make demo`. In the demo, run a fault from the
Laboratory page, scan for incidents, start an investigation and watch it work. The real cause is shown only after the
investigation ends.

A 7B model needs about 5 GB. On a 16 GB machine running Docker as well, macOS may report less free memory than the
model gateway requires. Lower it with `TRACEBACK_LLM_MIN_FREE_MEMORY_GB=2`, or use a smaller model.

To reproduce the benchmark numbers:

```bash
uv run python -m scripts.prepareRcaeval --suite RE2-OB --seed 0
uv run python -m evaluations.experiments.rankers --suite RE2-OB --split test --metricsOnly
uv run --extra agent python -m evaluations.experiments.agent --suite RE2-OB --split test
```

Tests: `make test`, `make test-integration` (needs PostgreSQL) and `make lint typecheck`.

## Limitations

- The benchmark faults are injected, and most of them (CPU, memory, disk, network) leave a clear trace in metrics. Bad
  deployments and code bugs are messier, and I haven't tested those.
- The end-to-end comparison uses 36 cases from one application. The ranker alone was also scored on two other systems.
- Every benchmark case comes with the fault start time. I checked a one-minute error; larger errors are untested.
- I compared against BARO's scoring step, which I reimplemented from its description on the same metric windows, not
  the authors' code and without their preprocessing. It reached top-1 of 0.22 on Online Boutique, 0.03 on Sock Shop and 0.30 on Train Ticket (against
  0.94, 0.97 and 0.76 for the signature ranker), so treat it as a rough baseline and not as a measure of the published method.
- The signature ranker doesn't carry over to the lab. On 12 runs of the lab's six faults it put the true cause first 6
  times, against 7 for the heuristic ranker the API and dashboard use, and found it in the top three 10 times against
  12. The ranker learned from the benchmark's metric names and fault types, and the lab's services are different. The
  dashboard therefore still uses the heuristic ranker. Setting `TRACEBACK_ENGINE_RANKER=signature` switches the worker
  over.
- The agent reaches the newer ranker through the command line and MCP only.
- The MCP server serves one recorded case at a time. I tested it with a client over stdio, not with a desktop MCP
  client. The n8n workflow has run once end to end against the lab (alert, detection, investigation, report). On that
  run the older engine abstained.
- There is no authentication, multi-tenancy or hardening. Don't expose it to a network.

## License

MIT. Benchmark data comes from RCAEval (Pham et al., WWW 2025, MIT).
