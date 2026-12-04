# Evaluation run standard-re2ob-seed0

- suite: standard, status: completed
- model: ollama:qwen2.5:7b-instruct (min free memory guard 2.0 GB)
- hardware: Apple M3, 16.0 GB RAM
- dataset: phamquiluan/RCAEval RE2-OB @ 8b6c06a7a15b, test split n=36, ablation subset n=12, calibration train cases planned 36, seed 0
- started 2026-12-02T08:48:07.039560+00:00, finished 2026-12-02T17:18:03.323458+00:00

| method | cases | top1 | top3 | MRR | evid. prec. | abstain | sel. acc. | Brier | ECE | p50 s | p95 s | prompt tok/case |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| statisticalAnomalyRanking | 36 | 0.556 | 0.889 | 0.719 | n/a | n/a | n/a | n/a | n/a | 21.3 | 64.3 | n/a |
| statisticalGraphRanking | 36 | 0.639 | 0.917 | 0.778 | n/a | n/a | n/a | n/a | n/a | 21.3 | 64.3 | n/a |
| llmOnly | 36 | 0.722 | 0.889 | 0.819 | n/a | n/a | n/a | n/a | n/a | 26.9 | 75.2 | 518 |
| tracebackFull | 36 | 0.722 | 0.944 | 0.837 | 0.629 | 0.056 | 0.765 | 0.181 | 0.173 | 196.6 | 258.0 | 15424 |
| learnedRanking | 36 | 0.778 | 0.944 | 0.857 | n/a | n/a | n/a | n/a | n/a | 21.3 | 64.3 | n/a |
| tracebackLearned | 36 | 0.778 | 0.944 | 0.870 | 0.679 | 0.028 | 0.771 | n/a | n/a | 190.0 | 276.4 | 15321 |
| ablationNoGraph | 12 | 0.667 | 0.917 | 0.781 | 0.667 | 0.083 | 0.636 | n/a | n/a | 168.9 | 206.6 | 14699 |
| ablationNoIterativeInvestigation | 12 | 0.667 | 0.917 | 0.801 | 0.611 | 0.000 | 0.667 | n/a | n/a | 135.6 | 187.8 | 5584 |
| ablationNoLogTemplates | 12 | 0.833 | 0.917 | 0.883 | 0.639 | 0.000 | 0.833 | n/a | n/a | 135.6 | 250.4 | 10717 |
| ablationNoEvidenceVerification | 12 | 0.667 | 0.917 | 0.801 | 1.000 | 0.000 | 0.667 | n/a | n/a | 112.6 | 219.3 | 12541 |
| ablationNoAbstention | 12 | 0.667 | 0.917 | 0.801 | 0.658 | 0.000 | 0.667 | n/a | n/a | 108.2 | 216.8 | 12993 |
| tracebackFullOnAblationSubset | 12 | 0.667 | 0.917 | 0.801 | 0.629 | n/a | n/a | 0.121 | 0.249 | 177.1 | 219.2 | 12952 |

95% bootstrap intervals (2000 resamples over cases):

- statisticalAnomalyRanking: top1 [0.389, 0.722], top3 [0.778, 0.972], mrr [0.610, 0.819]
- statisticalGraphRanking: top1 [0.472, 0.778], top3 [0.833, 1.000], mrr [0.677, 0.873]
- llmOnly: top1 [0.556, 0.861], top3 [0.778, 0.972], mrr [0.718, 0.910]
- tracebackFull: top1 [0.583, 0.861], top3 [0.861, 1.000], mrr [0.752, 0.920]
- learnedRanking: top1 [0.639, 0.889], top3 [0.861, 1.000], mrr [0.763, 0.938]
- tracebackLearned: top1 [0.639, 0.917], top3 [0.861, 1.000], mrr [0.789, 0.944]
- ablationNoGraph: top1 [0.417, 0.917], top3 [0.750, 1.000], mrr [0.592, 0.944]
- ablationNoIterativeInvestigation: top1 [0.417, 0.917], top3 [0.750, 1.000], mrr [0.611, 0.958]
- ablationNoLogTemplates: top1 [0.583, 1.000], top3 [0.750, 1.000], mrr [0.697, 1.000]
- ablationNoEvidenceVerification: top1 [0.417, 0.917], top3 [0.750, 1.000], mrr [0.611, 0.958]
- ablationNoAbstention: top1 [0.417, 0.917], top3 [0.750, 1.000], mrr [0.611, 0.958]
- tracebackFullOnAblationSubset: top1 [0.417, 0.917], top3 [0.750, 1.000], mrr [0.611, 0.958]

Notes:

- ablationNoSemanticContext: not run (requires the 'embeddings' extra (sentence-transformers); not installed)
- Methods and ablations not listed in this run were not executed. The incident window starts at the dataset's inject_time; service labels are used only by scorers.
- Ablations ran on a fixed subset of 12 of the 36 test cases (spread across fault types, seeded); 'tracebackFullOnAblationSubset' is the full system on the same cases.
- learned ranker fitted on the TRAIN split only (36 usable of 36 train cases); saved to evaluations/results/standard-re2ob-seed0/learnedRanker.json
- calibrator fitted on 36 train-split investigations only: CalibrationReport(trainSize=22, validationSize=7, testSize=7, regularization=10.0, validationBrier=0.10666710159310584, testBrier=0.10903161469870637, testEce=0.17741528074078752)
- top1/top3/MRR rank the gold service in the method's ranking over all cases, including abstained ones; selective accuracy is top-1 accuracy over answered cases only; n/a means not applicable or not measurable.
