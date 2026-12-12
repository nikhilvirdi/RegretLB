# Experimentation and Reproducibility Guide

This guide covers benchmark execution, routing configuration, artifact schemas, and trial validity. Start with the [repository overview](../README.md) for ordinary service use and the [research report](../REPORT.md) for the historical results and evidence register.

## 1. Executing and Repeating Benchmarks

Run benchmarks through `scripts/run_experiment.py`, the entry point for `experiments/orchestrator/`. The runner uses Grafana k6 to send each scenario's HTTP workload to an isolated Docker Compose stack with the Go reverse proxy and five simulated backends.

### Basic Execution Command

From the repository root, use Python 3.13, Docker with the Compose plugin, and either local k6 or Docker-based k6. The runner's `auto` mode prefers a local executable and falls back to the Docker image. Record the resolved k6 version when comparing new trials.

This example launches a benchmark. It uses a fresh admin token and writes to a separate results directory.

```powershell
$env:REGRETLB_BACKEND_ADMIN_TOKEN = [guid]::NewGuid().ToString('N')
python -B scripts/run_experiment.py `
  --scenario scenario_1_homogeneous `
  --policy round-robin `
  --proxy-port 18080 `
  --compose-project regretlb-eval `
  --output-dir experiments/results/new-runs `
  --build
```

Use `python -B scripts/run_experiment.py --help` to inspect the CLI without running a workload.

### Command-Line Arguments

| Flag | Default | Description |
|---|---|---|
| `--scenario` | `scenario_1_homogeneous` | Scenario ID, catalog index (1–8), or direct file path to scenario JSON. |
| `--catalog` | `experiments/scenarios.json` | Path to master scenario catalog. |
| `--policy` | `round-robin` | Pluggable proxy routing policy (e.g. `first-eligible`, `round-robin`, `least-requests`, `p2c`, `p2c-peak-ewma`, or MAB policies). |
| `--repetitions` | `1` | Number of sequential repetitions. Independence depends on the chosen seed schedule. |
| `--seed` | `42` | Base integer seed for deterministic pseudorandom number generator progression. |
| `--output-dir` | `experiments/results` | Root output directory where isolated trial directories are written. |
| `--compose-project`| `regretlb-experiment` | Dedicated Docker Compose project name. Reserve it for the current runner. |
| `--proxy-port` | `8080` | Host port on which the reverse proxy will listen. |
| `--admin-ports` | `19091,19092,19093,19094,19095` | Comma-separated admin ports for `backend-a` through `backend-e`. |
| `--k6-exec` | `auto` | Execution mode for Grafana k6 (`auto`, `local`, or `docker`). |
| `--k6-compose-network` | `False` | With `--k6-exec docker`, attach k6 to the isolated trial ingress network and target the proxy by Compose service name. |
| `--vus-preallocated`| `0` | Explicit override for preallocated virtual users (0 uses scenario recommendation). |
| `--vus-max` | `0` | Explicit override for maximum virtual users (0 uses scenario recommendation). |
| `--collect-observability` | `True` | Save proxy and backend Prometheus snapshots before and after the workload. |
| `--diagnostic-sample-every` | `1` | Trace every Nth proxy request. Research acceptance requires every request. |
| `--mab-pending-penalty` | `0.05` | Finite nonnegative outstanding-request coefficient, recorded in policy configuration metadata. |
| `--bandit-trace` | `False` | Export visited arm scores and applied feedback for sampled requests. Requires positive diagnostic sampling. |
| `--build` | `False` | Rebuild Compose images before starting a trial. |
| `--http-timeout` | `5.0` | Seconds allowed for an admin request or a k6 workload request. |
| `--readiness-timeout` | `30.0` | Readiness polling timeout in seconds. |
| `--raw-metrics` | `gz` | Keep gzip-compressed or plain JSON raw metrics with `gz` or `json`. `none` retains derived exports only. |
| `--dry-run` | `False` | Validates configuration and writes artifact skeletons and index records without starting the benchmark stack or sending workload traffic. |

### Development Stack Isolation

The base [Compose stack](../deployments/compose.yaml) publishes the proxy on loopback at port 8080 by default. The [experiment overlay](../deployments/compose.experiments.yaml) also publishes loopback backend admin ports, defaulting to 19091–19095. Use a distinct trial project and free proxy and admin ports. The runner checks for port conflicts before starting the stack.

After each trial, the runner tries to clean up its own project with `docker compose -p <project> down -v --remove-orphans`. If cleanup fails, it records the failure and stops further repetitions.

### Constant-rate degradation and recovery

Use scenario `8` or `scenario_8_degradation_recovery` for 160 seconds at a constant open-loop rate of 80 requests/s. Backend A starts at 20 ms, switches to 300 ms at 40 s, and resets at 100 s. Jitter remains 5 ms for A, and the fleet uses the stable heterogeneous profile. This scenario has a separate results directory from the earlier 100-second recovery experiment.

For the matched comparisons, use `--k6-exec docker --k6-compose-network --vus-preallocated 400 --vus-max 400 --collect-observability --diagnostic-sample-every 1`. Run one policy at a time in isolated Compose projects with the same seed within each block, then change the seed and rotate the order for the next block. `events.json` records the wall-clock trigger and acknowledgement of each admin mutation and the workload observed by a separate readback. The actual server-side change falls between the trigger and acknowledgement, subject to clock alignment.

Run `python -B -m experiments.degradation_recovery <trial-directory>` to audit a trial produced with these controls and emit its interval summaries and five-second event-aligned observations as JSON. Routing and in-flight data use direct proxy selection timestamps. Client latency and reliability use k6 dispatch estimates from the request CSV.

## 2. Seed and Configuration Semantics

### Deterministic Seed Progression

Experiments evaluate both stationary and non-stationary conditions using uniform random jitter on backend processing delays. The runner derives seeds from the requested base seed.

1. **Trial seed derivation.**
   For trial index $i \in \{1, 2, \dots, N\}$ with base seed $S$:
   $$\text{seed}_{\text{trial}} = S + i - 1$$
2. **Backend seed derivation.**
   Each backend instance (`backend-a` through `backend-e`) receives a distinct deterministic seed within its trial:
   $$\text{seed}_{\text{backend-}k} = \text{seed}_{\text{trial}} + k \quad \text{where } k \in \{1, 2, 3, 4, 5\}$$
   The Compose overlay maps `REGRETLB_BACKEND_<A-E>_DELAY_SEED` to `REGRETLB_BACKEND_DELAY_SEED` inside each backend container.
3. **PRNG independence.**
   Each backend delay model uses its own `math/rand.NewSource`. Consecutive generic trials can reuse numeric seed values on other backends. Plan disjoint sets of six seed values for independent matched blocks. Matched seeds give the same per-backend draw stream, and routing and concurrency determine which request consumes each draw. P2C uses a separate PCG sampler.

### Supported Routing Policies and Parameter Settings

The orchestrator recognizes eleven routing policies implemented in the Go reverse proxy:

1. **`first-eligible`** is a static benchmark that picks the first eligible backend.
2. **`round-robin`** cycles through the current eligible list in a deterministic order.
3. **`least-requests`** routes to the backend with the fewest in-flight requests.
4. **`p2c`** (Power of Two Choices) samples two candidate backends at random and picks the one with fewer in-flight requests.
   - `--p2c-seed <int>`: PRNG seed for candidate sampling (`REGRETLB_PROXY_P2C_SEED`). The proxy defaults to `1`, and scenario runs can derive it from the trial seed.
5. **`p2c-peak-ewma`**: Power of Two Choices picking two candidates by Peak EWMA latency multiplied by `(pending + 1)`.
   - `--p2c-seed <int>`: PRNG seed for candidate sampling, with the same defaults as `p2c`.
   - `--peak-ewma-decay <duration>`: Aging window for Peak EWMA latency estimates (`REGRETLB_PROXY_PEAK_EWMA_DECAY`, default: `10s`).
   - `--peak-ewma-initial-rtt <duration>`: Cold-start penalty RTT for unobserved backends (`REGRETLB_PROXY_PEAK_EWMA_INITIAL_RTT`, default: `10ms`).
6. **`ucb1`** is a stationary multi-armed bandit that uses a cumulative mean of usable rewards and an upper confidence bound bonus.
   - `--mab-latency-scale <duration>` sets the scale for the reciprocal latency reward $r_t = 1 / (1 + \text{duration} / \text{latencyScale})$ (`REGRETLB_PROXY_MAB_LATENCY_SCALE`, default `100ms`).
7. **`sliding-window-ucb`** uses one FIFO window for valid rewards across all arms. Feedback enters in application order, so delayed requests can enter after requests assigned later. When the window fills, the oldest entry expires from its arm even if that arm receives no new traffic.
   - `--mab-latency-scale <duration>` sets the reciprocal reward scale (`REGRETLB_PROXY_MAB_LATENCY_SCALE`, default `100ms`).
   - `--mab-sw-window <int>` sets the number of valid completions retained globally (`REGRETLB_PROXY_MAB_SW_WINDOW`, default `1000`).
8. **`discounted-ucb`**: Non-stationary MAB using geometric discounting of past observations:
   - `--mab-latency-scale <duration>` sets the reciprocal reward scale (`REGRETLB_PROXY_MAB_LATENCY_SCALE`, default `100ms`).
   - `--mab-discount-factor <float>`: Discount factor $\gamma$ strictly between 0 and 1 (`REGRETLB_PROXY_MAB_DISCOUNT_FACTOR`, default: `0.99`).
9. **`sliding-window-ucb-pending`** uses the same global completion window and reward as Sliding-Window UCB. For an observed eligible backend, it maximizes

   $$S_i=\widehat\mu_i+\sqrt{2\ln(\max(1,N))/n_i}-\lambda p_i.$$

   Here $N$ includes retained observations from temporarily ineligible backends. The pre-reservation proxy in-flight count $p_i$ includes assigned requests awaiting terminal accounting, including those whose feedback will be excluded. `REGRETLB_PROXY_MAB_PENDING_PENALTY` and `--mab-pending-penalty` set $\lambda$, default `0.05`. They accept finite nonnegative values, including zero. Default window size is 1,000 and latency scale is 100 ms. The exploration coefficient remains two. The [research report](../REPORT.md#empirical-results) summarizes the evaluated coefficient and workload conditions.

   Cold arms retain the existing selection precedence. First choose an eligible unobserved backend with no outstanding work. Otherwise maximize the adjusted score among observed arms, or choose minimum outstanding work if every eligible arm is unobserved. Configuration order resolves ties. Valid feedback enters the shared ring in application order, including delayed completions from unhealthy backends. Every terminal outcome releases its original reservation. Setting the penalty to zero reproduces Sliding-Window UCB.

   Local outstanding work includes service, queueing, network transfer, and terminal-accounting delay. Traffic from other proxies and cancellation propagation can separate it from physical backend queue occupancy. The score supplies no admission cap or stability guarantee. Large coefficients can make current load dominate learning.

10. **`full-scan-peak-ewma`** uses the same RTT estimate and `(pending + 1)` factor, scanning all eligible backends.
11. **`sliding-window-mean-pending`** uses the pending-aware reward window and cold-arm precedence with observed-arm score `mean_reward - lambda * pending`.

Bandit feedback gives completed upstream 2xx responses a reciprocal latency reward. Eligible upstream 5xx responses, transport failures, and upstream timeouts receive zero reward. Cancellations and local forwarding deadlines are excluded.

### Policy Equivalence and Fairness

Match arrival schedules, events, transport configuration, instrumentation, and per-backend capacity across policies within each experimental condition. Worker and queue capacity may differ across conditions. The runner verifies the live limits through authenticated admin readback. Use `--build` to refresh images that lack capacity readback. A newly created stack starts with fresh queues and routing state.

Proxy readiness means an eligible backend exists. `Unknown` backends are eligible while probes establish backend health. Record health convergence separately if a warm-start protocol requires it. The current proxy supports ordinary HTTP streaming within its forwarding and I/O deadlines and accepts up to 512 active forwarded requests. It rejects protocol upgrades and CONNECT tunnels.

## 3. Result Schemas and Metric Definitions

Every trial creates an isolated directory:
`experiments/results/<scenario-id>/<policy>/run-XXX/`

A complete run normally includes the following artifacts. Invalid, partial, and dry runs may lack workload files. Instrumented trials add the diagnostics described below.

1. `metadata.json` records the environment, tool versions, seeds, Git SHA, timing parameters, and policy configuration.
2. `scenario.json` contains the full scenario specification for the trial.
3. `compose.override.yaml` stores the trial's policy and instrumentation overrides. The runner passes service settings and the admin token through the Compose environment.
4. `events.json` records the administrative event plan and how the events were executed.
5. `k6-summary.json` contains the structured summary from the workload script's k6 `handleSummary` function.
6. `k6-output.log` captures raw stdout and stderr from the k6 workload generator.
7. `requests.csv` contains timestamped observations for individual requests.
8. `metrics.json` contains the summary statistics calculated for the trial.
9. `raw-metrics.json.gz` is the raw k6 diagnostic export. The runner compresses it with gzip by default, saves it as `raw-metrics.json` with `--raw-metrics json`, or omits it with `--raw-metrics none`.

### `requests.csv` Column Specification

`requests.csv` contains 17 columns:

| Index | Column | Type | Description |
|---|---|---|---|
| 0 | `request_index` | Integer | Monotonic zero-based request observation index. |
| 1 | `timestamp_iso` | String | ISO 8601 UTC timestamp of request completion from k6 metric point. |
| 2 | `elapsed_seconds` | Float | Elapsed wall-clock seconds from workload start to request completion. |
| 3 | `duration_ms` | Float | k6 request duration in milliseconds, including sending, waiting, and receiving. |
| 4 | `status_code` | Integer | HTTP response status code (0 for transport/network error). |
| 5 | `outcome` | String | Classification: `success`, `overload_503`, `http_error`, or `transport_error`. |
| 6 | `is_success` | Boolean | `True` only for HTTP 200 responses. |
| 7 | `is_overload` | Boolean | `True` for HTTP 503 responses. |
| 8 | `is_transport_error`| Boolean | `True` when the k6 response status is 0. |
| 9 | `backend_id` | String | Serving backend identifier (`backend-a` through `backend-e`) when directly observable from response body; empty string `""` on errors or when unobservable. |
| 10 | `overload_origin` | String | For HTTP 503: `backend` (queue full), `proxy` (routing unavailable or at the forwarding limit), or `unknown`. Empty string for non-503. |
| 11 | `phase` | String | Workload timeline phase: `warmup`, `measurement`, or `cooldown`. |
| 12 | `interval` | String | Dynamic event timeline interval based on request dispatch time (e.g. `baseline`, `degradation:backend-b`, `recovery:backend-b`, `steady_state`). |
| 13 | `spans_boundary` | Boolean | `True` if request dispatch interval differs from request completion interval. |
| 14 | `scenario_id` | String | Benchmark scenario identifier. |
| 15 | `routing_policy` | String | Proxy routing policy evaluated during the trial. |
| 16 | `trial_index` | Integer | 1-based sequential trial repetition number. |

### HTTP 503 Overload Origin Classification

The workload classifies HTTP 503 responses by their response body.

- **Backend overload (`backend`).** The backend worker pool was busy and its FIFO queue was full. The backend returned HTTP 503 with the JSON payload `{"error":"backend overloaded"}`.
- **Proxy routing unavailable (`proxy`).** The reverse proxy could not route the request. Examples include an empty eligible backend set, a policy that returns no candidate, or a reached forwarding limit. The proxy returned HTTP 503 with the plain text `request routing is unavailable\n`.
- **Unknown (`unknown`).** The HTTP 503 response body lacked enough information to identify the source. An empty response or an intermediary gateway error can leave the source unknown.

Both `requests.csv` (`overload_origin`) and `metrics.json` (`outcomes.overload_503_breakdown`) report this breakdown.

### Latency Distribution Separation

Use `latency_ms.successful_requests` for HTTP 200 latency and `latency_ms.all_requests` for the distribution that includes failures and fast rejections. Client k6 duration measures sending, waiting, and receiving. Connection acquisition, DNS, and connection setup fall outside that measure. Proxy success metrics instead cover completed upstream 2xx responses.

Scheduled 200 ms compliance divides HTTP 200 responses at or below 200 ms by nominal arrivals. Deadline goodput divides those completions by the scheduled interval in seconds. Estimated dispatch times and nominal phase boundaries can place slightly more arrivals in a phase than its nominal count. Keep that denominator when interpreting the result.

### Operational metrics and diagnostic events

`REGRETLB_METRICS_ADDR` configures a dedicated Prometheus plaintext listener on each proxy or backend process. An unset or empty value disables it. For a local process, bind it to `127.0.0.1:9464` and scrape `GET /metrics`. The listener has no authentication and belongs on loopback or a private monitoring network. In Compose trials the runner publishes a separate ephemeral loopback port for each process.

| Metric | Semantics |
|---|---|
| `regretlb_proxy_requests_total{status}` | Completed application requests by classified HTTP status. Status `0` represents no observed final upstream status for canceled or interrupted requests. If headers arrived before an interruption, the label can reflect the upstream status. Use a counter rate for request throughput. |
| `regretlb_proxy_request_outcomes_total{outcome}` | Completed application requests by outcome. `transport_failure` classifies proxy-generated `502`. `upstream_timeout` and `forwarding_deadline` distinguish upstream timeout and local forwarding deadline outcomes even when both produce `504`. `unavailable` marks proxy-generated `503`, while an upstream `503` carries `upstream_response`. |
| `regretlb_proxy_request_duration_seconds`, `regretlb_proxy_successful_request_duration_seconds` | Fixed-bucket histograms for all terminal requests and completed upstream `2xx` responses. Duration spans assignment through forwarding-handler termination, or local routing for a local error. Buckets are cumulative and range from 1 ms to 30 s, with an overflow bucket. |
| `regretlb_proxy_routed_requests_total{backend}` | Assignments per configured backend, including assignments that later fail. |
| `regretlb_proxy_backend_in_flight{backend}` | Currently outstanding assignments per backend. |
| `regretlb_proxy_backend_health{backend,state}` | A value of 1 for the current `unknown`, `healthy` or `unhealthy` state and 0 for the other states. |
| `regretlb_backend_workers_active`, `regretlb_backend_workers_capacity` | Occupied worker slots and configured processing capacity. |
| `regretlb_backend_queue_occupancy`, `regretlb_backend_queue_capacity` | Waiting tasks and configured waiting capacity. |
| `regretlb_backend_rejections_total{reason}` | Work rejected because the queue was full or the pool had stopped accepting work. |
| `regretlb_diagnostic_dropped_events_total` | Events dropped by the local diagnostic queue or log writer, when events are enabled. |

Metrics exclude health and administrative traffic. Labels are bounded by configured backend IDs, HTTP status codes and fixed outcome categories. Counters reset on process restart. Each histogram snapshot is internally consistent. Values from different metric families or processes may represent slightly different instants.

`REGRETLB_DIAGNOSTIC_SAMPLE_EVERY` enables JSON diagnostic events on stdout. It defaults to `0`. On the proxy, a positive integer selects every Nth application request in routing-attempt order. On a backend, a positive value enables recording for requests sampled by the proxy. The proxy reserves `X-Regretlb-Diagnostic-Id`, strips client-supplied values and adds its own ID for sampled upstream requests. Keep direct backend access within the trusted service network. The ID never becomes a metric label. Diagnostic records omit request URLs, bodies and credentials.

Each record has a UTC wall-clock timestamp, a service identity, a schema version (currently `1`), and event fields. Join records by `event.request_id`. The sequence suffix gives proxy selection order within a process. Proxy `backend_selected` events contain the selected backend and an in-flight snapshot taken before reserving that request. `request_completed` events report status, outcome and duration in nanoseconds. Local routing errors have a completion record only. Backend `queue_admitted`, `queue_rejected` and `work_completed` events record queue and worker occupancy, outcome and available waiting or processing times. A proxy failure before backend admission can leave a proxy-only trace. Use per-process order and monotonic durations for short timing comparisons, since cross-process timestamps rely on clock alignment and output may arrive out of order. These events expose queue and routing behavior without exposing per-arm bandit scores.

The runner defaults to `--collect-observability --diagnostic-sample-every 1`. For operational sampling, a value such as `100` reduces event volume and makes the run ineligible for research acceptance. Use `--build` to rebuild images after instrumentation changes. With observability enabled, a complete trial retains `observability-before-<service>.prom` and `observability-after-<service>.prom`. With sampling enabled it also retains `diagnostic-events.jsonl`. The `observability` section in `metadata.json` records schema version, sampling, collection timestamps, export counts, reported drops and errors. `complete` requires both snapshots from every service and, when sampling, matching event counts and a clean shutdown summary from each service. A run can pass the workload checks while missing the diagnostics required for research acceptance.

For a MAB mechanism study, add `--bandit-trace` to a trial with positive diagnostic sampling. The corresponding proxy option is `REGRETLB_PROXY_BANDIT_TRACE=true` and defaults to off. Sampled selections record the decision branch and the effective counts, means, and scores of arms visited by the selector. An unobserved arm has no usable mean or score. The cold-arm branch can return before visiting later arms. The selection's in-flight snapshot precedes reservation. A correlated `bandit_feedback` record follows reward application or exclusion. Its monotonic age is measured from assignment through the feedback callback. Selection and feedback share a per-process order assigned under the routing lock.

For `sliding-window-ucb-pending`, each visited arm retains its original UCB `score` and adds `pending.count`, `pending.penalty`, and `pending.adjusted_score`. Adjusted scores can be negative. The decision records the ordered eligible IDs, and feedback records the original `upstream_status` separately from the proxy's HTTP status. This preserves attribution for transport errors and backend overload responses. All new fields are additive to diagnostic schema 1.

When multiplying by an extreme finite coefficient exceeds the float64 range, the diagnostic penalty reaches the maximum finite float64 and sets `pending.saturated=true`. The selector compares the difference in UCB scores against the coefficient times the difference in pending counts. That comparison preserves the ranking when absolute scores overflow or lose small differences at equal load. Replay checks the finite representation and verifies the ranking from the original components.

Use `python -B -m experiments.analysis.mab_diagnostics <trial-directory>` on a complete every-request degradation/recovery trace with supported settings. The pending-aware and Mean-Only paths reconstruct rewards, retained means and selection independently. Legacy replay checks score components under standard settings and ranks recorded scores. Report that replay scope in any analysis. The detail option adds an event and visited scores for each sampled assignment.

The same command supports the pending policy on that fixture and reads its recorded coefficient, window, and latency scale from `metadata.json`. Its independent replay reconstructs window insertion and eviction, original UCB components, pre-reservation loads, penalties, adjusted scores, cold branches, and tie-breaking. Exact replay requires every-request sampling, zero drops, complete feedback, and matching operational counters. The programmatic `check_bandit` verifier also accepts explicit window size, latency scale, coefficient, and configured backend IDs for controlled integration traces.

Monitoring uses bounded counters and fixed histogram buckets. Each process has a 1,024-event queue when diagnostics are enabled. Request paths enqueue without waiting for output. The queue drops events under pressure, and shutdown allows up to one second to drain it. Sampling every request can increase allocations, output volume and scheduling pressure, so keep sampling settings consistent in comparisons. The orchestrator snapshots show endpoint state before and after a trial. Queue peaks between snapshots are visible only in sampled events or with separate periodic scraping.

#### Observability smoke measurements

`BenchmarkProxyTelemetry` on Windows/amd64 used a synthetic upstream and wrote diagnostic JSON to `io.Discard`. Five repetitions at `-cpu 2` measured:

| Mode | Median time per request | Range | Allocations per request |
|---|---:|---:|---:|
| Disabled | 20.24 µs | 7.67–22.61 µs | 21 |
| Metrics only | 23.13 µs | 20.78–25.51 µs | 21 |
| Metrics and every-request events | 34.72 µs | 33.88–39.28 µs | 35 |

Absolute timings varied across repeats. The microbenchmark measures proxy handler cost under synthetic load. Storage and log collection costs depend on deployment.

The 90-second Least Requests Docker pair in `scenario_2_heterogeneous` used seed `51021` and issued 6,203 requests per trial. Successful request p99 was 216.31 ms with every-request diagnostics (`least-requests/run-004`) and 215.28 ms with observability disabled (`least-requests/run-005`). The disabled trial had 51 client-side transport errors. This single pair is insufficient for an end-to-end overhead estimate.

The enabled Least Requests trial and the Sliding-Window UCB smoke trial (`sliding-window-ucb/run-004`) each saved all 12 snapshots with zero reported drops. Proxy request and routing counters matched the workload and event records. The traces correlated each successful proxy selection and completion with backend admission and completion. The maximum recorded queue occupancy was 0 for Least Requests and 26 for Sliding-Window UCB in these specific trials.

## 4. Trial Validity Criteria

For completed runs, `workload_valid` combines the data checks with errors encountered during collection. `research_valid` also requires timing and evidence reconciliation. The legacy `valid` field mirrors `research_valid` for executed trials. A successful dry run can have `valid: true` and `research_valid: false`.

1. **Workload checks.** The [data validator](orchestrator/data.py) checks required artifacts, zero k6 dropped iterations, matching request counts and distributions, finite latency values, and verified scheduled events.
2. **Timing checks.** The [integrity verifier](orchestrator/integrity.py) requires a k6 start marker aligned within 10 ms. Admin triggers must be within 100 ms of schedule and receive acknowledgement within 100 ms of the trigger. Authenticated readback verifies the applied configuration.
3. **Evidence reconciliation.** The verifier checks request wall and monotonic timing, reconciles raw observations, CSV, k6 summary, and operational counters, and compares offered counts to nominal arrivals within three requests per executor. It requires both snapshots for all six processes and lossless every-request diagnostics. Legitimate unsuccessful responses remain in the record.

The runner logs failures and saves the artifacts it was able to collect. Sampled traces, disabled metrics, and omitted raw exports are useful for some operational checks and do not qualify for research acceptance. Historical manifests retain their original protocols and dispositions.

## 5. Sources of Nondeterminism and Measurement Uncertainty

### Deterministic Components
- **Workload Schedule:** Open-loop arrival rates, stage durations, and target RPS are constant-arrival schedules generated deterministically by k6.
- **Backend Delays and Jitter:** When seeded via `REGRETLB_BACKEND_DELAY_SEED`, delay generation uses deterministic uniform pseudorandom sampling.
- **Administrative Event Schedules:** Trigger offsets are specified relative to workload start.

### Nondeterministic Components
- **Goroutine and OS Thread Scheduling:** Go runtime preemption and OS kernel thread scheduling introduce variance in request processing order and reverse proxy lock acquisition.
- **Network and timer behavior:** Connection reuse, host timer behavior, and Docker networking can vary across runs and platforms.

### Workload-Start Synchronization Uncertainty

The first k6 iteration of `stage_0` or `ramping_workload` emits a `[REGRETLB_WORKLOAD_START]` marker with a wall-clock timestamp. The runner records the marker against its wall and monotonic clocks and saves synchronization diagnostics under `timing_summary.synchronization` in `metadata.json`. A missing or misaligned marker prevents scheduled admin changes and fails research timing verification. The k6 launch time remains available as a fallback for diagnostic timestamps.

### Request Timestamp Semantics and Boundary Spanning

k6 metrics points record the timestamp at **request completion** ($t_{\text{completion}}$). The orchestrator estimates the request dispatch time with this formula.

$$t_{\text{dispatch}} = t_{\text{completion}} - \frac{\text{duration\_ms}}{1000.0}$$

- **Interval Alignment:** Requests are assigned to experimental intervals using **estimated client dispatch time**. Request-level proxy diagnostics provide the routing decision timestamp.
- **Boundary-Spanning Requests:** Requests whose estimated dispatch and completion fall into different intervals span a boundary. These are explicitly tagged with `spans_boundary = True` in `requests.csv` and counted under `timing_semantics.total_boundary_spanning_requests` in `metrics.json`.

## 6. Experiment History and Offline Analysis

The orchestrator keeps the experiment catalog in the configured results root. The default is `experiments/results/`.

### Unique Per-Trial Directories
For each sequential trial, the runner allocates a fresh directory under the results root.
`experiments/results/<scenario-id>/<policy>/run-XXX/`
Use a results root dedicated to new runs. Preserve archived trial directories and their indexes as evidence.

### Automated Experiment Index (`index.json` & `INDEX.md`)
The orchestrator keeps two index files in `experiments/results/`.

1. `index.json` is the machine-readable catalog of all trials. It records timestamps, scenario IDs, routing policies, validity status, total requests, success rates, latency statistics, and relative directory paths.
2. `INDEX.md` is a Markdown table with relative links to trial directories.

Set `--output-dir` to a writable results copy. The command rebuilds that copy's index.

```powershell
python -B scripts/run_experiment.py --rebuild-index --output-dir experiments/results/new-runs
```

### Research Journal (`JOURNAL.md`)
The journal records new experiment notes and hypotheses under the chosen results root.
- Pass `--hypothesis "..."` to record scientific expectations into trial metadata and the journal.
- Pass `--note "..."` to attach observations or anomaly notes to the journal entry.

### Recreate the matched campaign analysis

Run from the repository root with Python 3.13 and the [pinned plotting requirements](analysis/requirements.txt). Set `--results-root` to a writable authorized working copy that contains the original relative input paths. The command writes reports and updates the analysis index under that root.

#### PowerShell (Windows)

```powershell
$resultsRoot = Read-Host 'Path to the writable authorized results copy'
$analysisEnv = Join-Path $env:TEMP 'regretlb-analysis-py313'
py -3.13 -m venv $analysisEnv
& (Join-Path $analysisEnv 'Scripts/python.exe') -m pip install -r experiments/analysis/requirements.txt
& (Join-Path $analysisEnv 'Scripts/python.exe') -B -m experiments.analysis --results-root $resultsRoot
```

#### Bash

```bash
read -r -p 'Path to the writable authorized results copy: ' results_root
analysis_env=$(mktemp -d)
python3.13 -m venv "$analysis_env"
"$analysis_env/bin/python" -m pip install -r experiments/analysis/requirements.txt
"$analysis_env/bin/python" -B -m experiments.analysis --results-root "$results_root"
```

Each analysis run gets its own directory under `analysis/matched-campaigns/` within the selected results root. The index at `analysis/INDEX.md` links to the Markdown reports. Each report includes trial and aggregate CSVs, JSON comparisons, provenance with file hashes, and SVG and PNG versions of every figure. The original experiment index, journal, and trial artifacts are read-only inputs.

The pipeline validates the pilot and recovery manifest selections, reconciles per-trial
records and archive summaries, and reports matched differences from Round Robin by seed.
It keeps the scenarios separate and treats each trial as one replicate. Reported
minima and maxima show the observed variation across the three repetitions. Fields for
95% median confidence intervals are empty when the sample size cannot support them.
Whole-trial success includes status-0 timeouts. Timed windows omit zero-duration failures
whose dispatch times cannot be recovered. The report identifies proxy selection, client
dispatch estimates, and backend event timing separately.

## 7. Raw Measurement Archiving and Backup Procedures

### Raw Metrics Preservation and Gzip Compression

k6 emits request-level diagnostic points (`regretlb_request_observation`). Choose how the runner keeps them.

- `--raw-metrics gz` (default) compresses `raw-metrics.json` into `raw-metrics.json.gz` with standard gzip. The file keeps the original timestamps, durations, and tags.
- `--raw-metrics json` keeps the full uncompressed `raw-metrics.json` file.
- `--raw-metrics none` discards raw points after the runner derives the CSV and metrics. Trials run with this setting are ineligible for research acceptance.

### Keeping Results Excluded from Git

The root [ignore rules](../.gitignore) exclude `experiments/results/`. Preserve the original relative paths, file bytes, and checksum manifests in controlled archival storage. Verify copied evidence before relying on it.

### Authorized offline evidence

The [evidence register](../REPORT.md#evidence-register) identifies the historical campaigns, including E9 at `independent-validation/20261211-holdout/`. The held-out study reconciled 2,176,081 requests from 108 comparative trials and one feasibility trial with 12 matched blocks per workload. The measurements used source revision `8d15986827f85e73ecdf2967b6c716a9067c2dbb`. The preservation audit recorded workspace HEAD `cc850fda9847f7f9cd0878cb9e1afa0c2ab138c8`. The maintained runner includes later remediation outside the measured source identity.

From the root of the authorized portable package, use Python to check the sealed files.

```sh
python -I -B verify_files.py
```

The package explains how to reconstruct results offline in a separate writable location. Use the checksums to verify the identity of the packaged inputs. Independent fixture-image rebuilding remains unverified. Public access to the package, raw records, or pinned binaries remains pending rights, privacy, and notice clearance. Supplementary archives named in the report or the [figure guide](../docs/research/FIGURES.md) require separate authorized access. Historical performance was measured on one Windows host connected to AC power.


