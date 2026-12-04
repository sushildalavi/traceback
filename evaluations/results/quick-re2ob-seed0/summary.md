# Evaluation run quick-re2ob-seed0

- suite: quick, status: completed
- model: ollama:qwen2.5:7b-instruct
- hardware: Apple M3, 16.0 GB RAM
- dataset: phamquiluan/RCAEval RE2-OB @ 8b6c06a7a15b, split test, 6 cases, seed 0
- started 2026-12-02T06:06:44.706223+00:00, finished 2026-12-02T08:44:25.269119+00:00

| method | cases | top1 | top3 | MRR | evid. prec. | abstain | sel. acc. | Brier | ECE | p50 s | p95 s | prompt tok/case |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| statisticalAnomalyRanking | 6 | 0.500 | 1.000 | 0.722 | n/a | n/a | n/a | n/a | n/a | 19.6 | 49.8 | n/a |
| statisticalGraphRanking | 6 | 0.500 | 1.000 | 0.722 | n/a | n/a | n/a | n/a | n/a | 19.6 | 49.8 | n/a |
| llmOnly | 6 | 0.667 | 1.000 | 0.806 | n/a | n/a | n/a | n/a | n/a | 25.4 | 56.3 | 493 |
| tracebackFull | 6 | 0.667 | 1.000 | 0.833 | 0.588 | 0.167 | 0.800 | n/a | n/a | 132.7 | 194.9 | 15314 |

95% bootstrap intervals (2000 resamples over cases):

- statisticalAnomalyRanking: top1 [0.167, 0.833], top3 [1.000, 1.000], mrr [0.500, 0.917]
- statisticalGraphRanking: top1 [0.167, 0.833], top3 [1.000, 1.000], mrr [0.500, 0.917]
- llmOnly: top1 [0.333, 1.000], top3 [1.000, 1.000], mrr [0.583, 1.000]
- tracebackFull: top1 [0.333, 1.000], top3 [1.000, 1.000], mrr [0.667, 1.000]

Notes:

- Methods and ablations not listed in this run were not executed. The incident window starts at the dataset's inject_time; service labels are used only by scorers.
- top1/top3/MRR rank the gold service in the method's ranking over all cases, including abstained ones; selective accuracy is top-1 accuracy over answered cases only; n/a means not applicable or not measurable.
