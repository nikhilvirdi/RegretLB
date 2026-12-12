# RegretLB

RegretLB is a Go HTTP reverse proxy for studying adaptive load balancing. It runs conventional routing policies and multi-armed bandits through the same forwarding path. The backend simulator and experiment runner let you compare those policies under controlled delays, queue limits, overload, and application failures.

The research asks when recent request outcomes help a router adapt and when the number of outstanding requests is a better signal. Each routing decision changes backend load, which in turn affects latency and failure rates. The router learns those outcomes only after requests finish. The experiments measure the trade-offs in successful-request latency, reliability, and compliance with a 200 ms deadline.

- [Research report](REPORT.md) covers the methods, results, limitations, and evidence register.
- [Experiment and reproducibility guide](experiments/REPRODUCIBILITY.md) covers new runs, artifact schemas, and authorized offline verification.
- [Figure guide](docs/research/FIGURES.md) maps each figure to its inputs and interpretation.

## Architecture

![The Python orchestrator configures the Compose stack and starts k6. Traffic passes through the Go proxy to five backend simulators. Completed requests feed routing policy updates.](docs/diagrams/system-architecture.svg)

*Benchmark topology. The ordinary service stack runs the proxy and backends. The experiment runner adds workload generation, fault scheduling, and evidence collection.*

The [proxy](cmd/regretlb-proxy) checks its backend registry, selects a route, and reserves a pending request before forwarding it through a shared HTTP transport. Both `Unknown` and `Healthy` backends are eligible. Health probing excludes backends marked `Unhealthy`. When the proxy accounts for a request's final outcome, it releases the reservation and applies any usable feedback to the assigned backend. Pending counts describe work outstanding at this proxy and can differ from the physical backend queue.

Each [backend simulator](cmd/regretlb-backend) serves `/api/workload` through a worker pool with a bounded FIFO waiting queue. It rejects excess work with HTTP 503. The experiment runner uses the authenticated admin interface to change or reset processing delay and jitter during a trial. The held-out application-failure trial used a separate frozen fixture. The proxy limits active forwarded requests to 512. It applies forwarding and server I/O deadlines, supports ordinary HTTP streaming within those limits, and shuts down gracefully within its configured timeout. HTTP upgrades and CONNECT tunnels are unsupported.

Proxy and backend health endpoints are separate from application traffic. Optional Prometheus metrics and sampled request events expose health, assignments, in-flight load, and queue behavior. See the [request lifecycle and architecture](REPORT.md#system-architecture) and [telemetry reference](experiments/REPRODUCIBILITY.md#operational-metrics-and-diagnostic-events).

## Routing policies

| Policy identifier | Selection rule |
| --- | --- |
| `first-eligible` | Take the first eligible backend in configuration order. |
| `round-robin` | Rotate through eligible backends. |
| `least-requests` | Choose the eligible backend with the fewest requests pending at the proxy. |
| `p2c` | Sample two eligible backends and choose the one with fewer pending requests. |
| `p2c-peak-ewma` | Sample two eligible backends and minimize Peak EWMA RTT × (pending + 1). |
| `full-scan-peak-ewma` | Minimize the same score across all eligible backends. |
| `ucb1` | Use a cumulative mean reward and an exploration bonus. |
| `sliding-window-ucb` | Use a UCB score over one shared window of recent usable feedback. |
| `discounted-ucb` | Use a UCB score with exponentially discounted observations. |
| `sliding-window-ucb-pending` | Subtract a pending-request penalty from the sliding-window UCB score. |
| `sliding-window-mean-pending` | Use sliding-window mean reward minus the pending penalty for observed backends. This is the Mean-Only Pending ablation. |

Peak EWMA updates its latency estimate from completed upstream 2xx responses and uses a configured initial RTT for unobserved backends. Bandit policies receive a reciprocal latency reward, `1 / (1 + duration / scale)`, for completed upstream 2xx responses. Eligible upstream 5xx responses, transport failures, and upstream timeouts yield zero reward. Client cancellation and the proxy's local forwarding deadline do not update the bandit. The shared window advances in feedback application order. Mean-Only Pending omits the observed-arm exploration bonus and retains the same cold-arm selection rule as the pending-aware UCB policy.

See the [policy definitions](REPORT.md#routing-policies) for initialization, tie-breaking, and feedback details. Failure-Aware Full-Scan and capacity-normalized Least Requests were archived research comparators.

## Build and run

Run these commands from the root of a local checkout. Use Go 1.27.4 for native builds, as pinned in [go.mod](go.mod) and the Docker build files. Docker Engine and the Compose plugin are sufficient for the container workflow. Python and k6 are needed only for the relevant research tools.

### Docker Compose

Start the `regretlb-proxy` service and five `regretlb-backend-*` services. The base stack publishes the proxy on loopback and uses `first-eligible`. Backend administration is disabled in this stack.

```sh
docker compose -f deployments/compose.yaml up --build -d
```

On Windows PowerShell, check readiness and send an application request. In a POSIX shell, use `curl` in place of `curl.exe`.

```powershell
curl.exe -fsS http://127.0.0.1:8080/readyz
curl.exe -fsS http://127.0.0.1:8080/api/workload
```

Stop the stack when finished.

```sh
docker compose -f deployments/compose.yaml down
```

### Native Go processes

Build all packages with `go build ./...`. For a quick check with one backend, start it in a PowerShell terminal.

```powershell
$env:REGRETLB_BACKEND_ID = 'backend-a'
$env:REGRETLB_BACKEND_LISTEN_ADDR = '127.0.0.1:8081'
go run ./cmd/regretlb-backend
```

In another terminal, start the proxy. For a multi-backend setup, start backends with distinct IDs and addresses and list them in order in `REGRETLB_PROXY_BACKENDS`.

```powershell
$env:REGRETLB_PROXY_LISTEN_ADDR = '127.0.0.1:8080'
$env:REGRETLB_PROXY_BACKENDS = 'backend-a=http://127.0.0.1:8081'
$env:REGRETLB_PROXY_POLICY = 'least-requests'
go run ./cmd/regretlb-proxy
```

Use the same readiness and workload checks as for Compose. The proxy exposes `/livez` and `/readyz`. The backend exposes `/healthz`.

### Configuration reference

Set environment variables for native processes before starting them. Compose services receive the variables declared in their [base configuration](deployments/compose.yaml) and any explicitly selected overlay. The [experiment overlay](deployments/compose.experiments.yaml) maps the runner's policy and per-backend settings into the containers.

| Area | Environment variables and defaults |
| --- | --- |
| Proxy | `REGRETLB_PROXY_LISTEN_ADDR`, `REGRETLB_PROXY_BACKENDS` (comma-separated `id=http://host:port`), `REGRETLB_PROXY_POLICY` (default `first-eligible`). |
| Backend | `REGRETLB_BACKEND_ID`, `REGRETLB_BACKEND_LISTEN_ADDR`, `REGRETLB_BACKEND_WORKERS` (4), `REGRETLB_BACKEND_QUEUE_CAPACITY` (32 waiting requests), `REGRETLB_BACKEND_PROCESSING_DELAY`, `REGRETLB_BACKEND_PROCESSING_JITTER`, `REGRETLB_BACKEND_DELAY_SEED`. |
| Selection | `REGRETLB_PROXY_P2C_SEED` (1), `REGRETLB_PROXY_PEAK_EWMA_DECAY` (10s), `REGRETLB_PROXY_PEAK_EWMA_INITIAL_RTT` (10ms). |
| Learning | `REGRETLB_PROXY_MAB_LATENCY_SCALE` (100ms), `REGRETLB_PROXY_MAB_SW_WINDOW` (1,000 feedback events), `REGRETLB_PROXY_MAB_DISCOUNT_FACTOR` (0.99), `REGRETLB_PROXY_MAB_PENDING_PENALTY` (0.05). |
| Health and transport | `REGRETLB_PROXY_HEALTH_CHECK_ENABLED`, `REGRETLB_PROXY_DIAL_TIMEOUT`, `REGRETLB_PROXY_RESPONSE_HEADER_TIMEOUT`, `REGRETLB_PROXY_SHUTDOWN_TIMEOUT`. |
| Telemetry and admin | `REGRETLB_METRICS_ADDR` (disabled when unset), `REGRETLB_DIAGNOSTIC_SAMPLE_EVERY` (0), `REGRETLB_BACKEND_ADMIN_ENABLED` (false), `REGRETLB_BACKEND_ADMIN_TOKEN` (at least 16 characters when admin access is enabled). |

The metrics listener is unauthenticated. Bind it to loopback or a private monitoring network. See [proxy configuration](internal/config/proxy.go), [health configuration](internal/config/health.go), and [backend configuration](internal/backend/config.go) for accepted values and validation.

### Tests

```sh
go test ./...
go vet ./...
```

Run `go test -race ./...` with a race-detector-capable Go/C toolchain. These checks do not run k6 experiments. See the [CI workflow](.github/workflows/ci.yml) for the Python orchestrator, scenario schema, and k6 configuration checks.

## Experiments and findings

The [Python runner](scripts/run_experiment.py) launches an isolated Compose stack and uses k6 to send requests on an open-loop schedule. The runner saves request records, timing, diagnostics, and validity metadata. Use Python 3.13 for the documented research workflow. The runner can use an installed k6 binary or invoke k6 in Docker. The historical k6 version is recorded in the [report](REPORT.md#reproducibility-and-provenance). Inspect the CLI without starting a benchmark.

```sh
python -B scripts/run_experiment.py --help
```

For a new experiment, follow the [execution guide](experiments/REPRODUCIBILITY.md#1-executing-and-repeating-benchmarks). Keep new trial output separate from archived records.

The held-out study used four synthetic workloads on one Windows host connected to AC power. It reconciled 2,176,081 requests across 108 comparative trials and one separate feasibility trial, with 12 matched blocks per workload. All 109 pre-workload health snapshots were `Unknown`. The study captures cold readiness, when backends were eligible before health checks had established their state.

- **Mean-Only Pending** reduced whole-trial mean successful latency in workloads A and D and improved success and 200 ms compliance during eligible application failures in B. It had higher extreme-tail latency than Full-Scan Peak EWMA in those comparisons.
- **Full-Scan Peak EWMA** had lower successful-request p99.9 latency under delay-driven degradation. Its success-only RTT feedback did not learn from application HTTP 500 responses in B, where the ordinary policy continued sending substantial traffic to the failing backend while it remained eligible.
- **Eight of nine** prespecified effects met their frozen criteria. At 160 requests/s (workload D), Mean-Only Pending improved 200 ms compliance by 0.775 percentage points. The prespecified practical threshold was 1 percentage point.

These results describe the measured five-backend workloads. The study leaves universal policy rankings and guarantees of regret, convergence, or queue stability open. See the [held-out comparisons](REPORT.md#held-out-validation) and [limitations](REPORT.md#limitations-and-operational-implications).

## Reproducibility and evidence access

The historical measurements used frozen source revision `8d15986827f85e73ecdf2967b6c716a9067c2dbb`. The preservation audit recorded workspace HEAD `cc850fda9847f7f9cd0878cb9e1afa0c2ab138c8`. The report distinguishes subsequent remediation and working-tree changes from the code that collected the historical measurements.

The report's [evidence register](REPORT.md#evidence-register) identifies the archived campaigns and records, including E9 for the held-out A–D validation. An offline package supports authorized verification. Public distribution still requires clearance for rights, privacy, and notices. Independent fixture-image rebuilding remains unverified. The [offline verification guide](experiments/REPRODUCIBILITY.md#authorized-offline-evidence) describes what authorized readers can verify.

## Related work

The report's [references](REPORT.md#references) cover bandits, delayed feedback, queueing, tail latency, and statistical methods. Related work on adaptive routing studies tail latency in replicated services and learning when routing decisions affect future congestion. [C3](https://www.usenix.org/conference/nsdi15/technical-sessions/presentation/suresh) · [Congested Bandits](https://proceedings.mlr.press/v162/awasthi22a.html) · [Backlogged Bandits](https://ieeexplore.ieee.org/document/10621295/)

Adjacent settings include QoS-aware computing-continuum load balancing and simulated flow-shop dispatch under machine breakdowns. [QoS-Aware Load Balancing preprint](https://arxiv.org/abs/2512.18915) · [Routing under machine breakdowns](https://link.springer.com/article/10.1007/s44444-026-00128-9)
