"""Acceptance gates for new generic comparative experiments."""

from collections import Counter
import csv
import gzip
import json
import math

from .data import REQUEST_OBSERVATION_METRICS, parse_iso_to_epoch

EVENT_CLOCK_TOLERANCE_S = 0.010
ADMIN_EVENT_TOLERANCE_S = 0.100
ARRIVAL_COUNT_TOLERANCE = 3


def timing_errors(sync, scheduled, executed):
    errors = []
    if sync.sync_method != "stdout" or not sync.workload_start_wall or not (
        0 <= sync.sync_uncertainty_ms <= EVENT_CLOCK_TOLERANCE_S * 1000
    ):
        errors.append("A k6 start marker aligned within 10 ms is required")
    if len(scheduled) != len(executed):
        errors.append(f"Expected {len(scheduled)} admin events, observed {len(executed)}")
    for index, (planned, record) in enumerate(zip(scheduled, executed)):
        aim = float(planned["timestamp_seconds"])
        trigger, ack = record.triggered_at_epoch_seconds, record.acknowledged_at_epoch_seconds
        if (record.event_index != index or record.target != planned["target"] or record.action != planned["action"]
                or record.planned_timestamp_seconds != aim or not record.success or not record.verified
                or abs(record.scheduling_drift_seconds) > ADMIN_EVENT_TOLERANCE_S
                or not math.isfinite(record.scheduling_drift_seconds)
                or trigger is None or ack is None or sync.workload_start_wall is None
                or not abs(trigger - sync.workload_start_wall - aim) <= ADMIN_EVENT_TOLERANCE_S
                or not 0 <= ack - trigger <= ADMIN_EVENT_TOLERANCE_S):
            errors.append(f"Missing, inconsistent or mistimed admin event {index} at {aim:g}s")
    return errors


def expected_arrivals(scenario):
    workload = scenario["workload"]
    stages = workload["stages"]
    if workload.get("pattern") != "ramping":
        return {f"stage_{index}": stage["target_rps"] * stage["duration_seconds"]
                for index, stage in enumerate(stages)}
    previous = stages[0]["target_rps"]
    total = 0
    for stage in stages:
        target = stage["target_rps"]
        total += (previous + target) * stage["duration_seconds"] / 2
        previous = target
    return {"ramping_workload": total}


def verify_evidence(run_dir, scenario, start, timeout, observability, summary):
    """Compare raw observations, exports and diagnostic clocks without rejecting HTTP outcomes."""
    if not (observability and observability["complete"] and observability["sample_every"] == 1
            and observability["dropped_events"] == 0 and len(observability["snapshots"]) == 12):
        return ["Complete before/after metrics and zero-loss every-request diagnostics are required"], {}
    try:
        return _verify_evidence(run_dir, scenario, start, timeout, summary)
    except (OSError, EOFError, ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError) as exc:
        return [f"Cannot verify timing and workload artifacts: {type(exc).__name__}"], {}


def _verify_evidence(run_dir, scenario, start, timeout, summary):
    from ..degradation_recovery import event_traces, metric_statuses, read_metrics, verify_traces

    errors = []
    statuses, arrivals = Counter(), Counter()
    nominal = expected_arrivals(scenario)
    raw = run_dir / "raw-metrics.json"
    stream = raw.open(encoding="utf-8") if raw.exists() else gzip.open(raw.with_suffix(".json.gz"), "rt", encoding="utf-8")
    drops = 0
    with stream, (run_dir / "requests.csv").open(encoding="utf-8", newline="") as csv_stream:
        exports = csv.DictReader(csv_stream)
        for line in stream:
            row = json.loads(line)
            if row["type"] != "Point":
                continue
            sample = row["data"]
            if row["metric"] == "dropped_iterations":
                count = sample["value"]
                if type(count) not in (int, float) or count != 0:
                    drops = 1
            if row["metric"] not in REQUEST_OBSERVATION_METRICS:
                continue
            timestamp = parse_iso_to_epoch(sample["time"])
            value = sample["value"]
            if (type(value) not in (float, int) or not 0 <= value <= 600000
                    or not start - EVENT_CLOCK_TOLERANCE_S <= timestamp <= start + scenario["duration_seconds"] + max(timeout, 5) + 1):
                return ["Invalid request observation timestamp or duration"], {}
            exported = next(exports, None)
            if (exported is None or exported["timestamp_iso"] != sample["time"]
                    or float(exported["duration_ms"]) != round(value, 6)
                    or exported["status_code"] != sample["tags"]["status"]):
                return ["Raw and exported request timestamps, durations or statuses differ"], {}
            statuses[sample["tags"]["status"]] += 1
            arrivals[sample["tags"]["executor"]] += 1
        if next(exports, None) is not None:
            errors.append("Export contains requests missing from raw data")
    stats = summary["workload_integrity"]
    if (type(stats["total_requests"]) is not int or stats["total_requests"] != statuses.total()
            or not statuses or type(stats["dropped_iterations"]) is not int or stats["dropped_iterations"] != 0 or drops != 0):
        errors.append("Raw and summary counts differ, or the generator recorded dropped iterations")
    if set(arrivals) - set(nominal) or any(abs(arrivals[name] - count) > ARRIVAL_COUNT_TOLERANCE for name, count in nominal.items()):
        errors.append("Observed arrivals differ from the declared workload by more than three per executor")
    proxy = read_metrics(run_dir / "observability-after-proxy.prom")
    client_http = Counter({status: count for status, count in statuses.items() if status != "0"})
    observed = metric_statuses(proxy)
    if (metric_statuses(read_metrics(run_dir / "observability-before-proxy.prom"))
            or client_http - observed or not client_http.total() <= observed.total() <= statuses.total()):
        errors.append("Proxy counters disagree with received HTTP responses or contain prior traffic")
    backend_metrics = {name: read_metrics(run_dir / f"observability-after-{name}.prom") for name in scenario["backends"]}
    for name in scenario["backends"]:
        if not read_metrics(run_dir / f"observability-before-{name}.prom"):
            errors.append(f"Baseline metrics are empty for {name}")
    traces = event_traces(run_dir / "diagnostic-events.jsonl")
    for trace in traces.values():
        for kind, (at, event) in trace.items():
            if not start - EVENT_CLOCK_TOLERANCE_S <= at <= start + scenario["duration_seconds"] + max(timeout, 5) + 1:
                return errors + ["Invalid diagnostic timestamp or trace outside the measured workload"], {}
            if kind in ("request_completed", "work_completed") and (
                type(event.get("duration_ns")) is not int or event["duration_ns"] < 0
            ):
                return errors + ["Invalid diagnostic monotonic duration"], {}
    trace_errors, clocks = verify_traces(traces, proxy, backend_metrics)
    return errors + trace_errors, {**clocks, "nominal_arrivals": nominal, "observed_arrivals": dict(arrivals)}
