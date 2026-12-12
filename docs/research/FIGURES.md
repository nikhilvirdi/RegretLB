# Research figure sources

Run from the repository root with Python 3.13, Matplotlib 3.10.8, and NumPy 2.5.4, the versions used to render the figures. Use the existing [analysis requirements](../../experiments/analysis/requirements.txt) in that environment. The command reads compact summaries and writes the seven SVGs.

```sh
python -B docs/research/render_figures.py --results experiments/results
```

The `--results` argument can point to an authorized results tree with the same relative layout. `--output` selects another writable figure directory outside the evidence tree. The script checks every input against its pinned SHA-256 before plotting. It uses a stable SVG hash salt and omits generation timestamps. System font rendering can differ. Figure paths in the [report](../../REPORT.md) resolve to the asset names in `figures/`. The figures use fixed opaque backgrounds and reinforce visual distinctions with markers or line styles on light and dark interfaces.

## Source files and transformations

The paths below are the plotting script's artifact identifiers, relative to the results root. The research archives are distributed separately only when authorized.

| Figure | Archive input and cohort | Transformation |
| --- | --- | --- |
| 1 · Early policy comparisons | `analysis/matched-campaigns/20261115T195918Z-3a339f77/statistics.csv`. Three matched descriptive blocks per scenario. | Select whole-trial aggregate rows for successful p95 and p99. Plot archived medians, with millisecond labels and a common logarithmic color scale. |
| 2 · Pending routing trajectory | `pending-aware-evaluation/20261120T125837Z-6121e147/analysis/trial-results.json`. Three comparison blocks per policy at 80 requests/s. | Exclude controls. Take the median of the archive's per-bin A assignment shares and peak pending counts across trials. The plot uses consecutive five-second observation bins. |
| 3 · Screening latency distribution | `learning-ablation-screening/20261121T213739Z-50d9b8d1/CDF_POINTS.csv`. Three comparison blocks per policy at 140 requests/s. | Group the stored HTTP 200 quantiles by probability and take the median across trials. The tail panel displays selected percentiles as equally spaced categories and includes the trial maximum at 100%. |
| 4 · Replication latency and goodput | `learning-ablation-replication/20261122T002751Z-84af7b52/continuation-001/analysis-view/TRIAL_METRICS.csv`. Twelve selected comparisons per policy at 140 requests/s. | Select whole-trial metrics. Use medians of per-trial latency statistics, successful requests/s and archived 200 ms goodput. Throughput uses a labeled detail axis with the nominal reference at 140. |
| 5 · Held-out paired effects | `independent-validation/20261211-holdout/PROTOCOL.json` and `STATISTICS.json` in the same archive. Twelve blocks for each of nine contrasts. | Orient the archived mean and confidence bounds in the prescribed direction. Display native units, stored practical margins and the frozen decision. The plot performs no bootstrap or hypothesis tests. |
| 6 · Held-out eligible faults | `independent-validation/20261211-holdout/CLIENT_OUTCOMES.csv` and `BACKEND_OUTCOMES.csv`. Twelve comparison trials per B policy at 80 requests/s. | Average the affected-window HTTP 200 rate and 200 ms goodput per policy. Plot mean A assignment share separately for partial and sustained failures. |
| 7 · Held-out congestion and recovery | Same client and backend outputs as figure 6, filtered to A, C and D comparison trials. Twelve trials for each policy and workload. | Average A queue depth in the transition window and B queue depth during degradation. Compute 100 minus mean scheduled 200 ms compliance for the first ten seconds after reset. |

The held-out plots exclude the separate D feasibility trial. None of the figures treat requests as independent statistical replicates. The archived CDF supports a quantile figure without reconstructing unobserved request durations. The figures omit details the archive does not provide. These include exact client-to-proxy matches for individual requests, state at each held-out decision, and work on other hosts. The report records the access limits and uses archive identifiers for evidence that has no approved public URL.
