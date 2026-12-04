# Demo script

About ten minutes. Everything is local. Requires `make demo` (or `TRACEBACK_ENABLE_LAB_CONTROLS=true make dev` plus the
lab) and Ollama with the model pulled. On a 16 GB machine export `TRACEBACK_LLM_MIN_FREE_MEMORY_GB=2` before starting.

1. **Start.** `make demo`, open http://localhost:3000. The Overview page shows the four lab services with live rates,
   error rates and p95 from Prometheus, and which telemetry sources are available.
2. **Healthy graph.** Open an existing incident, or skip ahead; the topology panel shows the dependency graph
   reconstructed from traces (gateway to checkout to inventory and payment, checkout and inventory to PostgreSQL).
3. **Inject a failure.** Laboratory page, pick `downstreamLatency`, Run. A run drives synthetic traffic through a
   healthy baseline, the fault, then recovery. The scenario description names the slow
   service; the investigation engine never sees it.
4. **Observe.** Overview shows p95 and error rate climbing on several services.
5. **Detect.** After the fault window, Incidents, "Scan live telemetry". Downstream symptoms are grouped into one
   incident.
6. **Investigate.** Open the incident, Start investigation. The workspace streams events over SSE; refresh the page
   mid-run and the history is replayed from the persisted log.
7. **Competing hypotheses.** The model proposes up to four competing hypotheses about ranked candidates; scores
   change as tools return evidence.
   Expand a ranked candidate to see the per-feature contributions behind its score.
8. **Tool execution.** The Actions tab lists each diagnostic call with its arguments, justification, result summary
   and the evidence records it produced. Duplicate calls are rejected.
9. **Supporting and contradicting evidence.** Click any citation chip: the evidence record opens with its source
   reference and provenance. The Evidence explorer shows metric charts and trace waterfalls.
10. **Diagnosis or abstention.** The diagnosis lists claims, each verified or marked uncertain, with a qualitative
    confidence level. If evidence is insufficient it abstains and says why.
11. **Ground truth.** "Reveal injected fault" compares the answer to the hidden scenario label, available only after
    the investigation finishes.
12. **Benchmarks.** Evaluation page: measured results with denominators, baselines and ablations.
13. **Reset.** Laboratory, "Cancel run and reset" (or `make reset-demo`). `make down` stops everything.

No Docker or no GPU memory to spare? `make seed-recorded` and browse incidents you exported earlier (see the
README); start `make dev` first.
