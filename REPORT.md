# Adaptive HTTP routing with RegretLB

## Abstract

An adaptive HTTP router changes the system it measures. Sending more requests to a backend can build a queue, delay the feedback needed to detect that queue, and change later service rewards. We evaluated conventional and bandit-based routing in a Go reverse proxy backed by five controlled HTTP simulators. Exploratory comparisons, trace-based diagnostics, and a separate 140-request/s replication informed the selection of two fixed policies. The final held-out study contained 108 comparative trials in four workloads, with 12 matched seed blocks per workload, plus one feasibility trial. Its archive reconciled 2,176,081 requests. Eight of nine prespecified contrasts met their frozen decision criteria. Mean-Only Pending reduced typical successful latency and handled application failures on a still-eligible backend more effectively. Full-Scan Peak EWMA reduced successful p99.9 by about 296 to 473 ms in the tested delay contrasts. At 160 requests/s, Mean-Only's 0.775 percentage-point gain in scheduled 200 ms compliance fell below the one-point practical margin. The results favor different policies depending on the tested workload's failure mode and latency objective. Evidence comes from synthetic services on one Windows host operating on AC power. [Evidence register](#evidence-register)

## Research questions and background

When backend service times differ, even assignment counts can produce uneven work. A fast backend can absorb a larger arrival share before accumulating a queue. When that backend suddenly slows, its old performance estimate may persist precisely while its outstanding work grows. A request-count signal observes assignments immediately. A completion-based latency or reward signal incorporates the new condition only after those requests finish. Exploration can discover changes or previously untested backends, but it consumes capacity and changes the feedback that subsequent decisions receive.

The investigation asked three questions. First, which combinations of historical reward, recent observations, and outstanding work avoid sustained congestion during degradation and recovery? Second, can typical latency and deadline completion improve even when rare successful requests become much slower? Third, how do the resulting policy trade-offs change when a backend returns application failures while staying routable, when worker capacity is heterogeneous, and when offered load rises?

Classic UCB uses a reward estimate and an uncertainty bonus to trade exploitation against exploration. Sliding-window and discounted UCB adapt memory to changing reward distributions, and delayed-feedback research distinguishes selection time from observation time. In this router, the traffic policy itself changes queues and rewards, completed actions can arrive in a different order from their selection, and eligible arms can change. The textbook bandit and queueing models motivate the comparisons. Their regret, convergence, and stability guarantees do not transfer to this closed feedback loop. Power of Two Choices (P2C) is a randomized comparator. Extreme-tail objectives are relevant even when the mean improves, as demonstrated in broader distributed-systems research. This study compares the policies using traceable measurements of workload, routing, and uncertainty. [Auer et al. (2002)](https://link.springer.com/article/10.1023/A:1013689704352) [Garivier and Moulines (2011)](https://dblp.org/rec/conf/alt/GarivierM11.html) [Joulani et al. (2013)](https://proceedings.mlr.press/v28/joulani13.html) [Mitzenmacher (2001)](https://doi.org/10.1109/71.963420) [Dean and Barroso (2013)](https://research.google/pubs/the-tail-at-scale/)

## System architecture

The Go reverse proxy loads configured backends and keeps health state in a registry. Probes run separately from application requests and use configured success and failure streaks to update health. The policy receives the eligible subset, which includes `Unknown` and `Healthy`. `Unhealthy` is excluded. A health change does not revoke an assignment already made. In the held-out archive, all 109 pre-workload proxy snapshots reported every backend as `Unknown`. The snapshots show cold eligibility. Every backend could receive traffic before health checks had established its state. Fault injection in the eligible-failure fixture leaves the health endpoint separate from the controlled HTTP 500 responses. [Registry](internal/proxy/registry.go) [Health checks](internal/proxy/health.go)

```mermaid
flowchart LR
    Runner["Python experiment orchestrator"] -->|Isolated services and trial settings| Compose["Docker Compose"]
    Runner -->|Open-loop schedule and start synchronization| K6["k6 HTTP client"]
    K6 -->|Application requests| Proxy["Go reverse proxy"]
    Proxy -->|Eligible set| Policy["Routing policy and pending counts"]
    Policy -->|Selected backend| Proxy
    Proxy -->|Forwarded HTTP| Pool["Five backend services"]
    Proxy -.->|Independent health probes| Pool
    Runner -.->|Admin configuration and timed events| Pool
    Pool -->|Responses| Proxy
    Proxy -->|Responses| K6
    K6 -->|Raw metrics and summary| Store["Trial archive"]
    Proxy -->|Counters and diagnostic events| Store
    Pool -->|Admission, waiting, and service events| Store
    Runner -->|Configuration and event records| Store
    Store -->|Validated observations and matched blocks| Analysis["Offline statistics and figures"]
```

Before forwarding a request, the proxy increments the pending count for the selected backend. The count tracks outstanding requests assigned by this proxy, including work in transit or waiting for a response. It differs from the simulated backend's queue depth and from the number of busy workers. The proxy releases its reservation on completion or abnormal exit. For observing policies, selection and reservation share synchronization with release and policy feedback, so another selection does not see a completed request removed while its feedback update is still pending. The proxy releases the assignment lock before network I/O. Conventional and adaptive policies share the same forwarding path and transport. When no backend is eligible, the proxy records an unavailable routing outcome. Backend queue rejection is a separate outcome. [Proxy handler](internal/proxy/handler.go) [Request accounting](internal/proxy/requests.go) [Transport](internal/proxy/upstream.go)

```mermaid
flowchart LR
    Request["Application request"] --> Eligible["Snapshot eligible backends"]
    Eligible --> Choice{"Policy selects backend?"}
    Choice -->|No| Unavailable["Proxy unavailable outcome"]
    Choice -->|Yes| Reserve["Reserve one pending request"]
    Reserve --> Forward["Forward using shared HTTP transport"]
    Forward --> Finish["Classify terminal outcome"]
    Finish --> Release["Release pending reservation"]
    Release --> Feedback{"Usable feedback for this policy?"}
    Feedback -->|Yes| Update["Update reward or latency state"]
    Feedback -->|No| Retain["Retain current policy state"]
    Update -.->|State for later choices| Choice
    Retain -.->|State for later choices| Choice
```

The simulator gives each backend a bounded worker pool and a FIFO waiting queue. An arrival can take an idle worker, wait for a slot, or receive HTTP 503 if both limits are exhausted. For service with configured fixed delay $d_i$ and jitter bound $j_i$, the simulator draws a nonnegative discrete uniform jitter up to $j_i$ and waits for $d_i$ plus that draw. A per-backend pseudorandom stream controls jitter. OS scheduling, queue handoffs, and transfer time can make observed durations larger than the configured sample. Administrative updates change the delay used for future service draws and leave timers already in progress in place. In the fault fixture, eligible HTTP 500 responses are injected after ordinary processing using a separate seeded stream. [Delay model](internal/backend/delay.go) [Worker pool](internal/backend/workers.go) [Admin settings](internal/backend/admin.go)

For a roughly steady window at offered rate $a$, suppose backend $i$ takes a fraction $\pi_i$ of assignments and has $c_i$ workers. Its offered service demand per worker is approximately $a\pi_i\,\mathbb{E}[S_i]/c_i$ for mean service time $\mathbb{E}[S_i]$ in seconds. This relation explains why equal assignment shares can load heterogeneous backends unevenly. During a delay step, the assignment share, service time and carried backlog can all change. A steady-window demand estimate cannot describe the resulting queue trajectory by itself. [Harchol-Balter (2013)](https://www.cambridge.org/core/books/abs/performance-modeling-and-design-of-computer-systems/contents/7914F714D00DE8678C790E703E306191)

The orchestrator launches isolated Compose services, applies scenario settings, synchronizes to the k6 workload-start marker, schedules administrative changes, and writes artifacts with outcome and validity records. k6 sends arrivals on the input schedule independently of earlier request completions, subject to available virtual users. The exported record includes raw metrics, response statuses and timings, and a per-request CSV. The measured client duration is k6 request duration, which includes sending, waiting and receiving and excludes connection acquisition and setup. Proxy forwarding measures a different scope, including upstream and downstream transfer where applicable. Telemetry records before/after counters and request events. Exact diagnostic identifiers join proxy and backend events. Client records carry backend response attribution when available, while event-relative dispatch uses completion minus the recorded client duration. These clocks and join keys support different questions. [k6 workload](experiments/k6/workload.js) [Orchestrator](experiments/orchestrator/runner.py) [Data export](experiments/orchestrator/data.py) [Recovery analysis](experiments/degradation_recovery.py)

## Routing policies

Let $p_i$ be proxy-local pending requests for eligible backend $i$, $n_i$ its effective completed-reward count, $S_i$ its corresponding weighted reward sum, and $N$ the total count in that estimator. Only backend-attributable terminal observations feed the reward policies. For a valid upstream 2xx completion with proxy forwarding duration $d$, the reward is

$$
r(d)=\frac{1}{1+d/s}, \qquad s>0.
$$

A valid upstream 5xx, attributable transport failure, or upstream timeout receives zero. Redirects, client-status errors without a backend attribution rule, and canceled or interrupted requests without usable terminal results do not update the reward. Their pending reservations still release. A reciprocal reward emphasizes improvements among shorter requests and compresses differences among long successes. Its average is a different objective from mean latency, a percentile, or a threshold count. The frozen scale was $s=100$ ms. [Reward implementation](internal/proxy/reward.go)

For observed arms, the base UCB score is

$$
U_i=\frac{S_i}{n_i}+\sqrt{\frac{2\log N}{n_i}}.
$$

The count is the number of usable feedback applications, or the effective count for Discounted UCB. Pending requests are tracked separately and never counted as completed rewards. In the shared selection rule, a cold eligible arm with zero pending takes priority in configured order. When all cold arms already have requests in flight, the best observed arm is chosen if one exists. If every eligible arm is cold, the policy chooses a cold arm with the smallest pending count. Strict score comparisons retain the earlier candidate on a tie. For a windowed policy a previously observed arm becomes cold again when its last sample expires. [UCB1 and cold-arm selection](internal/proxy/ucb1.go) [Bandit wrapper](internal/proxy/bandit.go)

| Policy | Selection and observation rule |
| --- | --- |
| First Eligible | Take the first eligible backend in configuration order. Collect no learning state. |
| Round Robin | Advance a cursor through the current eligible list. A membership change can change the next selected backend. |
| Least Requests | Scan the eligible list for the smallest $p_i$. No latency state. |
| P2C | Sample two distinct eligible backends with the seeded policy RNG and choose the lower $p_i$. A tie retains the first of the sampled pair. |
| P2C + Peak EWMA | Use the same two-candidate sampling and minimize the Peak EWMA cost. Feed the estimate with successful upstream 2xx completions. |
| Full-Scan Peak EWMA | Minimize the same cost across all eligible backends. Ties retain configuration order. |
| UCB1 | Maximize $U_i$ with cumulative, valid completed rewards. Temporarily ineligible arms still contribute to the total count. |
| Sliding-Window UCB | Maximize $U_i$ within a single global ring of the most recent $W$ valid feedback applications. On insertion, evict the oldest sample and update the affected arm's sum and count. |
| Discounted UCB | Maximize the effective-count UCB score with $\log\max(1,N)$. Each valid feedback advances a logical clock and discounts all old weights by $\gamma$; the new reward has weight one. Very small effective counts are treated as cold. |
| Pending-Aware SW-UCB | Maximize $U_i-\lambda p_i$ over observed arms using the same global reward window and cold-arm rules. Outstanding work can lower the next score before it completes. |
| Mean-Only Pending | Maximize $S_i/n_i-\lambda p_i$ over observed arms with the same reward window and cold-arm rules. It drops the observed-arm UCB bonus and retains exploration of cold or forgotten arms. |

The Peak EWMA estimator raises its stored value immediately for a higher successful sample. A smaller sample $x$ updates the prior estimate $L$ after $\Delta t$ as $L' = e^{-\Delta t/\tau}L+(1-e^{-\Delta t/\tau})x$. The first valid success initializes the estimate, and stale callbacks do not overwrite a newer estimate. An unseen backend uses the initial RTT. After one decay constant of idle time with zero pending, its selection estimate ages toward 1 ns so quiet backends can compete again. The selection cost is that estimate multiplied by $p_i+1$. Successful proxy-forwarding RTT here includes any queueing between dispatch and completion. Application HTTP 500 does not enter the latency-only estimator. Frozen Full-Scan used $\tau=10$ s and an initial RTT of 10 ms. Frozen Mean-Only used $W=1{,}000$ valid completions and $\lambda=0.05$ reward-score units per pending request. [Policy factory](internal/proxy/policy.go) [Sliding window](internal/proxy/sliding_window_ucb.go) [Discounting](internal/proxy/discounted_ucb.go) [Pending score](internal/proxy/sliding_window_ucb_pending.go) [Mean-Only](internal/proxy/sliding_window_mean_pending.go) [Peak EWMA](internal/proxy/peak_ewma.go)

Two derived controls were evaluated in archived fixtures. The eligible-failure fixture adds a smoothed failure indicator $f_i \leftarrow f_i+(x-f_i)/8$, where $x=1$ for attributable failures and $0$ for success, and multiplies Full-Scan's cost by $1+4f_i$. Its latency estimate still uses successful samples. The heterogeneous-capacity screen also used a conventional Least Requests control that minimizes $(p_i+1)/c_i$, where $c_i$ is the configured worker count. That control has explicit capacity information, while the incumbent policies use proxy-visible outcomes and pending work. Only Failure-Aware Full-Scan joined the held-out study, and only in condition B. (Evidence E8–E9.)

With $E$ eligible backends among $K$ configured arms, the scored full-scan policies perform $O(E)$ selection work. P2C compares two sampled candidates once eligibility is assembled. The global reward window consumes $O(W+K)$ state and updates rolling totals with constant work for insertion and eviction. Discounted UCB maintains per-arm state and ages it lazily against the valid-completion clock. These are algorithmic costs. The benchmark used five backends and did not characterize scaling or lock contention at large fleet sizes. [Window state](internal/proxy/sliding_window_ucb.go) [Full-scan selection](internal/proxy/full_scan_peak_ewma.go)

## Experimental methodology

### Workload, feedback, and integrity controls

The early stable and sudden-degradation pilot used 90-second workloads with a 40/80/40 requests/s schedule. Its traced recovery follow-up used constant 80 requests/s over 160 seconds, a reset, and different degradation jitter and ingress. The later 140 requests/s ablation and replication used a standard 160-second delay workload. They include the cold-start interval in whole-trial outcomes. Across campaigns, a recorded offered rate describes the workload generator and differs from delivered successful throughput. (Evidence E1, E4, E6–E7.)

In the frozen A–D validation, each backend had 32 waiting slots. The baseline fixed delay and jitter bound, in ms, were A 20/5, B 40/10, C 80/20, D 120/30, and E 180/40. Each backend normally had four active workers. The heterogeneous fixture reduced only B to three workers.

| Condition | Offered requests/s | Backend change during the 160 s workload | Accepted comparisons | Reconciled requests |
| --- | ---: | --- | ---: | ---: |
| A · Standard degradation | 140 | A delay rises from 20 to 300 ms at 40 s and resets at 100 s | 24 | 537,618 |
| B · Eligible failures | 80 | A fault probability rises to 25% at 40 s, then 100% at 70 s, and returns to zero at 100 s. Service timing and probe behavior are retained. | 36 | 460,826 |
| C · Heterogeneous capacity | 140 | Same A delay schedule as A, with three B workers | 24 | 537,619 |
| D · Higher utilization | 160 | Same A delay schedule as A. One separate Least Requests feasibility trial preceded the comparisons. | 24 | 640,018 including feasibility |

The experiment ran on one Windows host under AC power with archived power and sleep guards, cached image identities, clock qualification, CPU and paging screens, disk and Docker headroom, readiness checks, and administrative readback. The archive records Go 1.27.4 and a cached k6 2.4.0 image using a five-second client timeout. The held-out protocol required zero dropped k6 iterations and diagnostic events, peak virtual users below 360 of 400, nominal request totals within three, request-clock alignment within 10 ms, administrative timing error and acknowledgement within 100 ms, and resource-monitoring gaps of at most 30 s. Standard diagnostics sampled every request. Detailed bandit score and feedback tracing stayed off because its effect on routing trajectories remained uncertain. The holdout retained policy-induced failures as valid outcomes and specified when to stop or preserve infrastructure-invalid attempts. No held-out result was invalidated, replaced, or superseded. Earlier cohorts retained rejected and superseded observations separately. (Evidence E3 and E7–E9.)

### Measurement and inference

For a window with duration $T$ and nominal arrival rate $a$, define $G_D$ as the number of HTTP 200 responses with client duration at or below deadline $D$. Report deadline goodput $G_D/T$ in requests/s and scheduled deadline compliance $100G_D/(aT)$ in percent. Failures, dropped or missing arrivals, and successful responses above the deadline add no goodput. Fault-window HTTP 200 rate uses executed requests plus dropped arrivals. Successful latency uses only HTTP 200 durations and linearly interpolated empirical quantiles. Small discrepancies around scheduled windows can affect the nominal denominator. An assigned response can complete after a window ends, and inferred dispatch makes close boundary assignments uncertain. The archive preserves whole trials, scheduled phases, and supplementary acknowledgement-aligned calculations separately. (Evidence E9.)

A seed block groups all compared policies at a fixed workload. Policies share a base seed in a block, and backend jitter streams use base plus one through five. Routing and concurrency affect which request consumes which draw, so it is shared initial randomness rather than paired request service times. The holdout used disjoint recorded seeds across blocks, reserves, the feasibility trial, and the historical streams that were checked. Counterbalanced policy order distributes position and immediate order effects. The matched block is the inferential unit. Requests on the same run share the router, estimator state, and queues, so millions of requests do not constitute millions of independent replications. A historical comparison with three seed blocks supports descriptive patterns and observed ranges, while the independent replication and holdout support their specified paired tests. (Evidence E1, E7 and E9.)

For the held-out contrasts, define the signed benefit $d_b$ in the preregistered direction for block $b$. The exact one-sided binomial sign test counts how many blocks satisfy $d_b>m$, where $m$ is the practical margin. Ties at the margin count against confirmation. Holm adjustment covers all nine prespecified tests at familywise $\alpha=0.05$. Separately, the archived analysis resamples each set of 12 complete paired differences 100,000 times, with prespecified NumPy PCG64 seeds, to estimate nominal 95% percentile intervals for the mean effect. Confirmation requires both an adjusted $p\leq0.05$ and the entire interval strictly beyond the practical margin. The sign test targets the frequency of crossing the margin, while the bootstrap interval estimates the mean. Holm controls the test family. The individual bootstrap intervals have nominal marginal coverage. (Evidence E9.) [Holm (1979)](https://www.jstor.org/stable/4615733) [Efron and Tibshirani (1993)](https://catalogue.library.cern/literature/fc0ns-p8v38)

## Empirical results

### Conventional and bandit baselines

The matched historical analysis selected 72 comparison trials, with eight policies and three matched blocks in each of three scenarios. Smoke tests and operational controls remain outside those cohorts. The traced recovery cohort retained the successful revalidation of one previously rejected Sliding-Window UCB audit for the same trial. The exploratory stable system could reward concentration on the fastest backend. First Eligible had a median successful p99 of 32.2 ms and a 98.55% HTTP 200 rate, versus 222.4 ms and 99.97% for Round Robin. Once A degraded, the same static choice yielded a median p99 of 2,991.7 ms and only 52.39% HTTP 200. In the sudden-degradation cohort, Least Requests and P2C + Peak EWMA had median successful p99s of 343.3 and 342.5 ms. UCB1, Sliding-Window UCB, and Discounted UCB had longer p99s of 2,774.3, 2,266.0, and 1,746.4 ms. Their responses to a delay step depended on both the count of completions and the queue built while their estimates were stale. (Evidence E1.)

At constant 80 requests/s in the traced recovery workload, median successful p99 was about 305 ms for Least Requests and 304 ms for P2C + Peak EWMA. The corresponding medians were 2,495 ms for UCB1, 1,703 ms for Sliding-Window UCB, and 1,564 ms for Discounted UCB. The trace supported a broad tail difference, although a recovery-wide percentile cannot identify when the queue formed. Successful latency can also look favorable when failed requests are excluded. Throughput and HTTP status rates must be read beside the percentile summaries. (Evidence E1.)

![Heatmaps of successful p95 and p99 by early policy and workload](docs/research/figures/early-policy-comparisons.svg)

*Figure 1. Whole-trial HTTP 200 percentiles, shown as the median of three trial-level quantiles per policy and scenario. Cell labels give milliseconds. Color uses a common log scale across both panels. The 90 s pilot conditions and the 160 s recovery condition have separate cohorts. See E1.*

### Delayed feedback, pending work, and recovery

The diagnostic mechanism study measured the gap between a degradation event and the first applied reward for a new A assignment. At 80 requests/s, the three original bandits sent 18–25 jobs to A before that reward arrived, about 0.31–0.44 s after the administrative timestamp midpoint. Median degraded-phase p95 feedback age was 1.57 s for UCB1, 1.21 s for Sliding-Window UCB, and 1.07 s for Discounted UCB. Median p95 time from forwarding completion to reward application was about 8–10 μs. Most measured delay therefore preceded the learning callback. The diagnostics associate delayed observations with accumulated work, without isolating either as a separate cause. (Evidence E2.)

Halving the offered rate to 40 requests/s decreased Sliding-Window UCB's median successful p99 from 1,706 to 710 ms and eliminated queue-full rejections in that diagnostic contrast. Its completion-count memory forgot more slowly in wall time at the lower rate. Twenty seconds after the step, about 64% of A's effective observation weight came from earlier assignments at 40 requests/s versus none at 80. Slower forgetting and better latency can coexist because a lighter arrival rate reduces queueing pressure. Traffic share and latency also recovered differently. Original Sliding-Window UCB could regain its recovery share target while queue wait still dominated its successful forwarding tail. (Evidence E2.)

The direct 80 requests/s pending-aware comparison used three blocks and four policies. Median whole-trial p99 fell from 1,686.687 ms under the original Sliding-Window UCB to 304.726 ms with the pending penalty. The median matched p99 ratio was 0.1806. The parent returned 29, 31, and 20 backend-origin HTTP 503s across its blocks. The candidate returned none and handled a median of 80.006 successful requests/s. Its p99 was similar to Least Requests at 305.381 ms and P2C + Peak EWMA at 304.531 ms. Candidate mean latency was 64.802 ms, versus 73.848 and 79.544 ms for those comparators. Measured against its own baseline, the candidate took 20 seconds to recover. Least Requests took 10 seconds in each block. The candidate missed the five-second lag criterion. Each policy had its own baseline threshold. The same candidate had lower absolute recovery-phase p95 than Least Requests. The parent recovery-lag contrast was censored. These outcomes support reducing problematic outstanding work under this condition and leave overall advantage over load-aware controls unresolved. (Evidence E4.)

![Binned Backend A assignment share and pending count before, during, and after degradation](docs/research/figures/pending-routing-trajectory.svg)

*Figure 2. The 80 requests/s pending-aware study. Each five-second bin is the median of three comparison trials for a policy. Assignment share uses proxy selections, and peak pending is the count observed at selection for A. The shaded interval is the nominal delay step. It marks the scheduled window, while the underlying phase analyses retain trigger and acknowledgement timing. See E4.*

The trace-based decision-replay follow-up stopped after original Sliding-Window UCB failed the tracing p95 gate. Four accepted controls and a standby-interrupted attempt remain archived. Its nine planned comparative trials were never executed. The accompanying overhead investigation preserved an interrupted initial screen, a continuation, and a timing rejection with its retry. The results did not identify a stable additive tracing penalty or validate detailed traces as harmless for original Sliding-Window UCB. Detailed traced controls can expose how an individual run chose an arm. The main every-request archive supports assignment and queue measurements with detailed score tracing disabled. In a separately traced control, the pending-aware selection differed from same-state Least Requests in 44.17% of decisions. That is a selection disagreement under the observed state, rather than a performance estimate for running Least Requests on another trajectory. (Evidence E3–E4.)

### From tail convergence to the 140 requests/s ablation

The tail-convergence investigation reused the 80 requests/s archive. In all nine efficient trials from Least Requests, P2C + Peak EWMA, and Pending-Aware SW-UCB, the order statistics around whole-trial successful p99 came from degraded A. More than one percent of the successful workload came from the relevant slow A service population, with about 303 ms observed processing time. That combination can put different policies' p99s in the same slow cluster even when their mean, routing shares, and rarer tails differ. That convergence was specific to the mix of requests in this workload. Pending-Aware SW-UCB also produced startup queue tails on slow backend E. In its three ranked client tail sets, 28 of 387 requests were normal-phase E responses. The independently attributed E proxy-tail requests showed substantial backend waiting. Original Sliding-Window UCB remained in a much larger queue-dominated regime. (Evidence E5.)

The exploratory 140 requests/s ablation contrasted Least Requests, Full-Scan Peak EWMA, Pending-Aware SW-UCB, and Mean-Only Pending in three matched blocks with a separate feasibility trial. Across the 12 comparison runs, all 268,810 requests returned HTTP 200. Mean-Only had lower typical successful latency than Full-Scan, but its median successful p99.9 was 602.657 ms against 306.433 ms. The queue investigation placed Mean-Only's largest values on A immediately after the delay step. Around the proxy p99.9 boundary, exact matched events included roughly one 300 ms service interval waiting and one 300 ms service interval in processing. The client and proxy top-tail sets agreed on backend and phase but do not expose identical request IDs. (Evidence E6.)

![Archived successful latency quantile points for four policies in the 140 requests/s screen](docs/research/figures/screening-latency-distribution.svg)

*Figure 3. Descriptive quantile functions for the exploratory 140 requests/s ablation. Each point is the median of three archived within-trial HTTP 200 quantiles at the indicated probability. The tail panel spaces selected percentiles evenly as categories and includes the median of trial maxima at 100%. Points use the archived quantile grid with no interpolated observations. See E6.*

Pending-Aware SW-UCB's startup E backlog and Mean-Only's degradation-onset A backlog were distinct failure modes. The hypothesis that the exploratory bonus helped simply by reducing exposure to degraded A did not fit the data. Pending-Aware SW-UCB sent about 5.57–5.58% of degraded assignments to A, compared with about 1.13% for Mean-Only, while building a shallower peak A queue. The duration and concentration of assignments around the change mattered more than a phase-total share could reveal. Conversely, B ran near saturation for sustained periods under Mean-Only without generating its extreme A tail or showing runaway queue growth. The main comparisons did not retain detailed per-decision learned scores. These patterns identify observable queue mechanisms and leave the causal contribution of the bonus, the penalty and delayed learning unresolved. (Evidence E6.)

### Independent standard-load replication

The independent 140 requests/s study selected 48 observations across 12 matched blocks from 54 archived attempts. Infrastructure gates excluded three attempts. An amendment superseded three otherwise valid attempts. The final cohort retained nine observations from the restart, 38 from the continuation, and one final replacement. The analysis covers the entire workload from startup. All observations in the accepted cohort returned HTTP 200. (Evidence E7.)

| Policy | Mean (ms) | p50 (ms) | p95 (ms) | p99 (ms) | p99.9 (ms) | Successful requests/s | Scheduled 200 ms compliance (%) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Mean-Only Pending | 50.433 | 27.313 | 101.748 | 191.408 | 601.464 | 140.006 | 99.150 |
| Full-Scan Peak EWMA | 53.973 | 45.554 | 135.235 | 213.331 | 306.261 | 140.006 | 98.417 |
| Pending-Aware SW-UCB | 66.655 | 45.902 | 201.065 | 305.018 | 482.155 | 140.006 | 94.846 |
| Least Requests | 74.498 | 47.569 | 210.919 | 305.283 | 306.945 | 140.003 | 93.304 |

Cells are medians across 12 trials per policy. Latencies include successful requests only. The experiment's two co-primary contrasts used exact two-sided sign tests of zero-direction differences, Holm correction across the two tests, and nominal 95% paired mean percentile intervals from 100,000 complete-block resamples. The average Mean-Only minus Full-Scan successful mean difference was **−3.508 ms** (95% interval −3.573 to −3.440). The corresponding p99.9 difference was **+295.443 ms** (294.450 to 296.503). Each adjusted $p$ was 0.00098. All 12 pairs agreed in the corresponding direction and exceeded the respective 2 ms and 50 ms practical references. The later holdout used a different, one-sided test against the practical margins. (Evidence E7.)

![Replication latency summaries and deadline goodput versus successful throughput](docs/research/figures/replication-latency-and-goodput.svg)

*Figure 4. Independent 140 requests/s replication. Left, medians of per-trial mean and quantile statistics. Right, median 200 ms goodput and total successful throughput on a labeled detail axis, in requests/s. The dotted line is the nominal offered rate. Every mark summarizes 12 trials per policy. The connector joins the two throughput summaries. See E7.*

### Failure, capacity, and load screens

The three additional development screens used four matched blocks each. They supplied effect-size estimates and operating conditions for the holdout. We used the results to assess the direction of effects. Some findings ran against simple workload-independent hypotheses. (Evidence E8.)

| Screen | Observed candidate trade-off |
| --- | --- |
| Eligible A failures at 80 requests/s | Mean-Only averaged 91.62% fault-window HTTP 200 versus 77.37% for Failure-Aware Full-Scan and 52.56% for ordinary Full-Scan. Pending-Aware SW-UCB reached 93.92%, while Mean-Only led scheduled 200 ms goodput at 73.26 requests/s versus 72.43 for the pending UCB control. |
| Three B workers at 140 requests/s | Mean-Only gained 1.51 percentage points of degraded scheduled 200 ms compliance compared with Full-Scan, with a larger successful p99.9 in every development block. The capacity-normalized conventional control reduced B waiting and lost about 0.64 points of compliance versus Least Requests. |
| Standard capacity at 160 requests/s | Mean-Only gained 1.30 good responses/s within 200 ms over the whole workload, equivalent to about 0.81 scheduled percentage points. Its whole-trial successful mean was 4.00 ms lower and p99.9 was 309.10 ms higher. Its successful mean during degradation was 7.09 ms higher. The direction changed with the window. |

An initial eligible-failure mount attempt produced no measured workload. The archive preserves the failed attempt and the accepted replacement under its reconciliation. The capacity archive preserves the wrong-image trial and interrupted collection before the completed four blocks. The approved steady higher-load screen included a separate feasibility run. The optional burst condition was not launched because the frozen queue-recovery trigger was unmet. The battery protocol remained outside the accepted AC comparison. Higher load deepened B queues as expected, while Mean-Only's useful-throughput loss predicted by a stronger congestion hypothesis was absent. These screens motivated the held-out design and were kept outside its inferential family. (Evidence E8.)

### Held-out validation

Mean-Only Pending and Full-Scan Peak EWMA were frozen before the independent A–D study. Failure-Aware Full-Scan set the confirmatory comparator for the two B hypotheses. The B experiment also kept ordinary Full-Scan as a reference for reliability. The archived acceptance records reconcile 108 comparisons and one Least Requests feasibility trial. Together they account for 2,176,081 requests across the four workloads. Every non-200 held-out response was a scheduled application HTTP 500 in B. There were no held-out client status-0 or HTTP 504 returns. The archived addendum aligns the classification of 504 with the transport/timeout category. The observed contrasts were identical under both classifications. Its local custody chronology does not establish an independent external timestamp. (Evidence E9.)

| Prespecified contrast | Direction of benefit | Mean benefit | Nominal 95% interval | Margin | Holm $p$ | Decision |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| A · Whole-trial successful mean | Mean-Only lower | 3.500 ms | 3.414–3.600 | 2 ms | 0.00220 | Met |
| A · Whole-trial successful p99.9 | Full-Scan lower | 295.621 ms | 294.783–296.395 | 50 ms | 0.00220 | Met |
| B · Fault-window HTTP 200 | Mean-Only higher vs failure-aware control | 14.401 pp | 14.217–14.613 | 1 pp | 0.00220 | Met |
| B · Fault-window 200 ms compliance | Mean-Only higher vs failure-aware control | 14.420 pp | 14.233–14.639 | 1 pp | 0.00220 | Met |
| C · Degraded 200 ms compliance | Mean-Only higher | 1.442 pp | 1.393–1.486 | 1 pp | 0.00220 | Met |
| C · Degraded successful p99.9 | Full-Scan lower | 473.245 ms | 448.393–500.810 | 50 ms | 0.00220 | Met |
| D · Whole-trial successful mean | Mean-Only lower | 3.008 ms | 2.586–3.411 | 2 ms | 0.00635 | Met |
| D · Whole-trial 200 ms compliance | Mean-Only higher | 0.775 pp | 0.758–0.791 | 1 pp | 1.00000 | Missed margin |
| D · Whole-trial successful p99.9 | Full-Scan lower | 310.782 ms | 308.746–312.606 | 50 ms | 0.00220 | Met |

The table gives estimates and interval endpoints in the prespecified direction of benefit. Each row uses 12 paired blocks. The raw signed order, exact values, block differences, nominal bootstrap interval and Holm decisions remain in the frozen statistics. `pp` means percentage points. (Evidence E9.)

![Nine held-out paired effects with practical thresholds and nominal confidence intervals](docs/research/figures/heldout-paired-effects.svg)

*Figure 5. Paired mean effects and nominal 95% percentile bootstrap intervals. Positive values favor the prespecified direction in the table. Dashed lines mark the practical margins within each panel's native unit. Filled circles indicate confirmation. The open diamond marks D deadline compliance, with its full interval below the practical margin. The magnitudes use 12 complete matched blocks for each contrast. See E9.*

During eligible faults, Mean-Only averaged 91.830% HTTP 200. Failure-Aware Full-Scan attained 77.429%, and unmodified Full-Scan 52.750%. Their fault-window 200 ms goodputs were 73.425, 61.889, and 42.168 requests/s respectively. The corresponding successful throughputs, irrespective of deadline, were 73.464, 61.943, and 42.200 requests/s. Mean-Only met the frozen 90% HTTP 200 floor in all 12 B blocks. Both Full-Scan variants missed it in all 12. All three passed the B recovery and transport/timeout guardrails. Ordinary Full-Scan assigned a mean 75.71% of requests to A during the 100% failure interval, versus 31.32% for Failure-Aware Full-Scan and 2.67% for Mean-Only. This is evidence about eligible application failures. It gives no estimate for a backend that the health registry has already excluded. (Evidence E9.)

![Fault-window HTTP success, deadline goodput, and Backend A assignment across fault phases](docs/research/figures/heldout-eligible-faults.svg)

*Figure 6. Means over 12 B trials per policy at nominal 80 requests/s. Fault-window HTTP 200 covers [40,100) s, with the 90% operational floor marked. Deadline goodput counts HTTP 200 durations at or below 200 ms per scheduled second. Backend A assignment share uses proxy selections in the 25% and 100% failure intervals, shown by open and filled symbols. See E9.*

### Congestion and operational recovery

Across the three held-out delay workloads, all successful observations above 600 ms were attributed to A in the first ten seconds of degradation. Counts for Mean-Only versus Full-Scan were 330 versus 34 in A, 672 versus 57 in C, and 570 versus 54 in D. These are descriptive totals across comparison trials within each condition. Client backend attribution uses response tags. The queue analysis instead joins exact proxy–backend diagnostic IDs and reconstructs service and waiting intervals. The alignment supports an A onset mechanism without identifying the exact application-level predecessor, the causal state of a learning bonus, or identity between individual client and proxy tails. (Evidence E9.)

In C, both incumbents sent about 47% of affected-window assignments to B and used above 99.8% of its processing capacity. Mean-Only averaged 2.39 waiting requests at B versus 1.75 under Full-Scan. In D the corresponding B means were 1.96 and 1.05. B's sustained high utilization coincided with persistent local waiting. A's short onset congestion coincided with the most extreme successful durations in the delay workloads. (Evidence E9.)

Mean-Only had higher scheduled 200 ms compliance during the first ten seconds after reset in all three held-out delay conditions, averaging 99.29%, 99.24% and 99.32% in A, C and D. The Full-Scan averages were 98.05%, 98.11% and 98.34%. Mean-Only nevertheless left a longer maximum carried-queue clearance interval in C, 3.145 s versus 0.224 s. Queue clearance measures persistence of waiting work in the reconstructed service timeline. Useful recovery measures requests meeting the client-side deadline. Improving one need not improve the other. (Evidence E9.)

![Backend queue occupancy and the ten-second recovery compliance shortfall](docs/research/figures/heldout-congestion-recovery.svg)

*Figure 7. Trial means by held-out delay workload, with 12 comparison trials per policy and condition. Panels show reconstructed time-weighted waiting depth at A in the transition window and at B over degradation, followed by 100% minus scheduled 200 ms compliance in the first ten seconds after reset. The recovery complement is a descriptive deadline shortfall in percentage points, not a direct count of dropped requests. See E9.*

## Statistical interpretation

The paired design tests differences between policies under matched input schedules and balances run order. It cannot remove every effect of the shared host, and per-request state makes the sample size of each confirmatory contrast twelve paired blocks. A bootstrap interval summarizes the estimated mean contrast and remains nominal. A sign test against the practical margin answers a different question. A directionally positive estimate whose interval remains below that margin can be precise and still fail the intervention criterion. D deadline compliance illustrates this case. The evidence supports a small gain under the tested condition. The gain falls short of the prespecified one-point threshold. (Evidence E7 and E9.)

The older three-block results point to questions for follow-up and record negative observations worth preserving. They are not additional replications of the final A–D hypotheses. The prespecified two-endpoint 140 requests/s replication supplies evidence of a typical-versus-extreme-tail trade-off in an independent cohort. The development screens provide directional evidence, and the held-out family addresses the frozen workload-specific claims. Similar results between successive cohorts strengthen the empirical account within those workloads. Combining their requests or treating reanalyzed cohorts as new runs would overstate precision. (Evidence E1, E5–E9.)

## Limitations and operational implications

- **External validity.** The simulator used bounded worker pools, additive uniform jitter, controlled delay and fault steps, a fixed backend fleet, and one Windows AC host. It does not sample arbitrary production service distributions, persistent connections across many proxies, geography, large fleets, battery behavior, or traffic mixes. There is no proof of queue stability, convergence, or regret for these routing policies under endogenous rewards.
- **Observability and timing.** Proxy pending is local and includes transport and response delivery. Queue residence and worker utilization are reconstructed from recorded intervals. Event snapshots, time-weighted queue estimates and physical worker identity are different observations. Client dispatch is inferred, and events close to boundaries can change windows. The archived acknowledgement and inward-trim sensitivity checks preserved the practical direction of the relevant affected-window conclusions. The C tail contrast was sensitive in magnitude to the window trim.
- **Health and failure scope.** All 109 pre-workload snapshots recorded `Unknown`. That is cold eligibility. The archive does not continuously prove per-backend probe health at every moment of a fault window. Eligible application errors and health-based exclusion are separate operating conditions.
- **Learning and reproducibility.** A valid feedback count is not elapsed time. Legacy schedules reused some numeric seeds across backend positions, and even disjoint matched seed streams are consumed in routing-dependent order. Detailed tracing can perturb trajectories. Audited replay independently reconstructs the supported pending-aware policy behavior, while older diagnostics can check recorded legacy scores without reconstructing every historical state. The main held-out traces do not identify the score that caused a particular assignment.
- **Version and environment.** Collection used pinned source and fixture binaries. Later changes added bounded proxy forwarding, runtime capacity verification, stronger timing and archival integrity checks, and cleanup. They are engineering changes separate from the collected performance evidence. Independent rebuilding of the fixture container images and repeating the physical host measurements remain unverified.

Mean-Only is supported when typical latency or successful completion during the tested eligible-fault regime has priority. It carries a substantial cost when the objective is the far successful tail during a delay step. Full-Scan is supported for that delay-driven extreme-tail objective, while the baseline estimator's treatment of application errors can be a serious disadvantage when an eligible backend fails quickly. The tested failure-aware extension reduces this problem and does not meet the frozen fault success floor. State which status, latency, and service-level outcomes take priority when choosing a policy. The observed 160 requests/s mean advantage alone is insufficient evidence of a practically meaningful deadline-compliance advantage.

## Reproducibility and provenance

The frozen collection source was `8d15986827f85e73ecdf2967b6c716a9067c2dbb`. The recorded workspace revision was `cc850fda9847f7f9cd0878cb9e1afa0c2ab138c8`, with later remediation and cleanup outside the measured code identity. The held-out `PROTOCOL.json` SHA-256 is `69522c3c3b61d9a1913beaa77ffe9f96882a215c58d781f6ac70aadec8ae1a56`. `FREEZE.json` pins this protocol and its original analysis set. `ANALYSIS_ADDENDUM.json` pins the revised analysis and the affected status handling. The earlier replication preregistration fingerprint is `6222197e05be387d9a3d94f942d74a26ab6115bd8a13d432f5c35a51a78e9656`. The archived manifests record fixture source maps, executable hashes, image identities, and the accepted and excluded trial evidence. The current checkout was not used to regenerate historical measurements. (Evidence E7–E9.)

Authorized researchers can independently verify the held-out results offline with the portable evidence package. It provides the exact sealed inputs, historical source and fixture identities, and a checksum verifier. An authorized recipient can run `python -I -B verify_files.py` in the package root, then follow the included instructions for optional offline reconstruction from archived data. There is no approved public download URL. Original records contain host-specific metadata and some bundled binaries need redistribution clearance. Researchers reading the report from a source checkout can inspect the code and plotting logic. Rerendering these figures requires the separately authorized evidence excerpts or results tree named in the [figure sources and reproduction instructions](docs/research/FIGURES.md). Plot inputs are fingerprinted, and no raw request records are shipped with this report.

<a id="evidence-register"></a>

### Evidence register

Archive identifiers below name locations relative to the experiment results root. They are citations for authorized archive users. They are not links to public files. Evidence sources and plotting inputs are kept distinct from the external literature.

| ID | Campaign or analysis | Authoritative archive location and artifacts |
| --- | --- | --- |
| E1 | Exploratory pilot and matched recovery analysis | `exploratory-pilot-2026-11-14-manifest.jsonl`, `scenario_8_degradation_recovery/EVALUATION.md`, and `analysis/matched-campaigns/20261115T195918Z-3a339f77/` with `analysis-metadata.json`, `statistics.csv` and `summary.md`. |
| E2 | Delay, exploration and feedback mechanism study | `mab-mechanisms/20261117T135910Z-34baaed5/` with `protocol.json`, `manifest.jsonl`, `findings.md` and `trial-summaries.json`. |
| E3 | Decision replay and instrumentation | `recovery-decisions/20261120T144228Z-ff86b72e/COMPARATIVE_FINDINGS.md` and `tracing-overhead/20261120T170905Z-continuation-3740bdd6/FINAL_INSTRUMENTATION_VERDICT.md`, with their predecessor and retry ledgers. |
| E4 | Pending-aware comparison | `pending-aware-evaluation/20261120T125837Z-6121e147/analysis/` with `MANIFEST.json`, `trial-results.json`, `RESEARCH_CONCLUSION.md` and `success-criteria.json`. |
| E5 | Tail convergence and timing decomposition | `tail-convergence/20261121T185517Z-7e86278d/` with `MANIFEST.json`, `TAIL_ATTRIBUTION.md`, `TAIL_REQUESTS.csv` and `stratified-decomposition.json`. |
| E6 | Exploratory learning ablation and its tail analysis | `learning-ablation-screening/20261121T213739Z-50d9b8d1/` with `execution.jsonl`, `RESULTS.md`, `CDF_POINTS.csv` and `MANIFEST.json`. See `extreme-tail-investigation/20261121T235719Z-6f8df700/RESEARCH_FINDINGS.md` and its exact-ID timing outputs. |
| E7 | Independent 140 requests/s replication | `learning-ablation-replication/20261122T002751Z-84af7b52/` with `cohort-disposition.json`, `continuation-001/analysis-view/execution.jsonl`, `TRIAL_METRICS.csv` in the analysis view, and `continuation-001/final-analysis/STATISTICAL_ANALYSIS.md`, `RESULTS.md` and `MANIFEST.json`. |
| E8 | Eligible failures, heterogeneous capacity and higher-utilization development screens | `algorithm-evaluation/20261205-ac-resumption/` with `eligible-failure/r2/`, `capacity/r4/` and `rps160/` protocols and ledgers, and `final-analysis/` with `CANDIDATES.json`, `FINDINGS.md`, `BURST_DECISION.json` and `MANIFEST.json`. |
| E9 | Independent held-out validation | `independent-validation/20261211-holdout/` with `PROTOCOL.json`, `FREEZE.json`, `ANALYSIS_ADDENDUM.json`, `A–D` execution ledgers, `MEASUREMENTS.json`, `STATISTICS.json`, `PAIRED_EFFECTS.csv`, `CLIENT_OUTCOMES.csv`, `BACKEND_OUTCOMES.csv`, `SEED_AUDIT.json`, and `MANIFEST.json`. |

## Conclusion

Routing based on completed rewards is sensitive to the amount of work launched before new observations arrive. Pending-aware selection improved the original windowed bandit's queue-dominated delay tail without giving it an overall advantage over the best conventional baselines. The later ablation and independent studies separated three objectives that would otherwise look interchangeable. Mean-Only improved typical latency and eligible-failure resilience under the tested conditions. Full-Scan limited the most extreme successful durations when service degraded. A positive deadline estimate at higher load missed its practical threshold. Within the workloads we tested, the choice of policy depends on the objective. The measurements distinguish reliability, useful completions, and the latency tail of successful requests.

## References

- Auer, P., Cesa-Bianchi, N., and Fischer, P. (2002). Finite-time analysis of the multiarmed bandit problem. *Machine Learning*, 47, 235–256. [Publisher](https://link.springer.com/article/10.1023/A:1013689704352)
- Dean, J., and Barroso, L. A. (2013). The tail at scale. *Communications of the ACM*, 56(2), 74–80. [Author publication record](https://research.google/pubs/the-tail-at-scale/)
- Efron, B., and Tibshirani, R. J. (1993). *An Introduction to the Bootstrap*. Chapman & Hall. [CERN library record](https://catalogue.library.cern/literature/fc0ns-p8v38)
- Garivier, A., and Moulines, E. (2011). On upper-confidence bound policies for switching bandit problems. *Algorithmic Learning Theory*, 174–188. [Bibliographic record](https://dblp.org/rec/conf/alt/GarivierM11.html)
- Harchol-Balter, M. (2013). *Performance Modeling and Design of Computer Systems: Queueing Theory in Action*. Cambridge University Press. [Publisher record](https://www.cambridge.org/core/books/abs/performance-modeling-and-design-of-computer-systems/contents/7914F714D00DE8678C790E703E306191)
- Holm, S. (1979). A simple sequentially rejective multiple test procedure. *Scandinavian Journal of Statistics*, 6(2), 65–70. [Journal archive](https://www.jstor.org/stable/4615733)
- Joulani, P., György, A., and Szepesvári, C. (2013). Online learning under delayed feedback. *Proceedings of the 30th International Conference on Machine Learning*, PMLR 28(3), 1453–1461. [Proceedings](https://proceedings.mlr.press/v28/joulani13.html)
- Mitzenmacher, M. (2001). The power of two choices in randomized load balancing. *IEEE Transactions on Parallel and Distributed Systems*, 12(10), 1094–1104. [Publisher DOI](https://doi.org/10.1109/71.963420)
