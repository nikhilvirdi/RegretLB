"""
Experiment trial runner and metadata persister.
"""

from dataclasses import dataclass
import datetime
from decimal import Decimal
import json
import logging
from pathlib import Path
import platform
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional

from .admin import AdminClient, EventExecutionRecord
from .config import ExperimentConfig, resolve_repo_root
from .data import DataCollector, DataValidator, IntervalTimeline
from .docker import DockerLifecycle, compose_service_name
from .history import ExperimentHistory
from .integrity import timing_errors, verify_evidence
from .k6 import K6ExecutionResult, K6Runner
from .observability import SCHEMA_VERSION, collect_events, collect_metrics, compose_observability, utc_now
from .sync import SyncCoordinator

logger = logging.getLogger("regretlb.orchestrator.runner")


def requested_capacity(backends, admin_ports):
    expected = {f"backend-{letter}" for letter in "abcde"}
    if set(backends) != expected or set(admin_ports) != expected:
        raise ValueError("Scenario and admin ports must identify backend-a through backend-e")
    requested = {}
    for backend, config in backends.items():
        fields = {}
        for key, minimum, maximum in (("workers", 1, 1024), ("queue_capacity", 0, 65536)):
            value = config.get(key, {"workers": 4, "queue_capacity": 32}[key])
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError(f"{backend}.{key} must be an integer from {minimum} to {maximum}")
            fields[key] = value
        requested[backend] = fields
    return requested


def get_git_commit(repo_root: Path) -> Optional[str]:
    """Retrieves current git commit hash if git is available."""
    try:
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_root),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
            timeout=2.0,
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except Exception:
        pass
    return None


def source_tree_dirty(repo_root: Path) -> Optional[bool]:
    try:
        summary = subprocess.check_output(["git", "status", "--porcelain"], cwd=repo_root, text=True, timeout=2.0,
                                          stderr=subprocess.DEVNULL)
        return bool(summary.strip())
    except (OSError, subprocess.SubprocessError):
        return None


def get_docker_version() -> Optional[str]:
    """Retrieves Docker version string."""
    try:
        res = subprocess.run(
            ["docker", "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
            timeout=2.0,
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except Exception:
        pass
    return None


def get_k6_version(k6_runner: K6Runner) -> Optional[str]:
    """Retrieves k6 version string."""
    try:
        method = k6_runner.resolve_execution_method()
        if method == "local":
            res = subprocess.run(
                ["k6", "version"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                check=False,
                timeout=3.0,
            )
            if res.returncode == 0:
                return res.stdout.strip()
        elif method == "docker":
            res = subprocess.run(
                ["docker", "run", "--rm", k6_runner.docker_image, "version"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                check=False,
                timeout=5.0,
            )
            if res.returncode == 0:
                return res.stdout.strip()
    except Exception:
        pass
    return None


def resolve_run_dir(base_dir: Path, scenario_id: str, policy: str) -> Path:
    """Finds the next sequential non-existing run directory: run-001, run-002, etc."""
    target_parent = base_dir / scenario_id / policy
    target_parent.mkdir(parents=True, exist_ok=True)

    idx = 1
    while True:
        run_name = f"run-{idx:03d}"
        candidate = target_parent / run_name
        try:
            candidate.mkdir(parents=True, exist_ok=False)
            return candidate
        except FileExistsError:
            idx += 1


@dataclass
class TrialResult:
    """Complete summary of a single experimental repetition."""

    trial_index: int
    scenario_id: str
    policy: str
    run_dir: Path
    valid: bool
    failure_reason: Optional[str]
    metadata: Dict[str, Any]
    events: List[EventExecutionRecord]
    k6_result: Optional[K6ExecutionResult]


class ExperimentRunner:
    """Coordinates and executes isolated, reproducible experiment trials."""

    def __init__(self, config: ExperimentConfig):
        self.config = config
        self.repo_root = resolve_repo_root()
        self.k6_runner = K6Runner(repo_root=self.repo_root, exec_mode=config.k6_exec)
        self.history = ExperimentHistory(self.config.output_dir)

    def run_trial(self, trial_index: int) -> TrialResult:
        """Executes a single end-to-end experimental trial."""
        scenario = self.config.scenario
        scenario_id = scenario.get("id", "unknown_scenario")
        policy = self.config.routing_policy
        trial_seed = self.config.seed + trial_index - 1

        run_dir = resolve_run_dir(self.config.output_dir, scenario_id, policy)
        logger.info(
            "=== Starting Trial %d/%d for '%s' [%s] in %s ===",
            trial_index,
            self.config.repetitions,
            scenario_id,
            policy,
            run_dir,
        )

        trial_start_wall = time.time()
        start_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        git_sha = get_git_commit(self.repo_root)
        docker_ver = get_docker_version()
        k6_ver = get_k6_version(self.k6_runner)
        k6_method = self.k6_runner.resolve_execution_method()

        backend_seeds = {
            "backend-a": trial_seed + 1,
            "backend-b": trial_seed + 2,
            "backend-c": trial_seed + 3,
            "backend-d": trial_seed + 4,
            "backend-e": trial_seed + 5,
        }
        backends_cfg = scenario.get("backends", {})
        capacity = requested_capacity(backends_cfg, self.config.admin_ports)
        proxy_policy_env = self.config.get_proxy_policy_env()

        metadata: Dict[str, Any] = {
            "scenario_id": scenario_id,
            "scenario_name": scenario.get("name", ""),
            "routing_policy": policy,
            "trial_index": trial_index,
            "random_seed": trial_seed,
            "backend_seeds": backend_seeds,
            "git_commit": git_sha,
            "source_tree_dirty": source_tree_dirty(self.repo_root) if git_sha is not None else None,
            "versions": {
                "python": platform.python_version(),
                "docker": docker_ver,
                "k6": k6_ver,
                "k6_execution_method": k6_method,
                "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
            },
            "start_time": start_iso,
            "valid": False,
            "failure_reason": None,
            "note": self.config.note or None,
            "hypothesis": self.config.hypothesis or None,
            "scenario_definition": scenario,
            "backend_configurations": {
                "baseline": backends_cfg,
                "seeds": backend_seeds,
                "requested_capacity": capacity,
                "effective_capacity": None,
            },
            "configuration": {
                "proxy_port": self.config.proxy_port,
                "admin_ports": self.config.admin_ports,
                "compose_project": self.config.compose_project,
                "http_timeout": self.config.http_timeout,
                "readiness_timeout": self.config.readiness_timeout,
                "policy_configuration": proxy_policy_env,
                "workload": {
                    "vus_preallocated": self.config.vus_preallocated,
                    "vus_max": self.config.vus_max,
                    "k6_compose_network": self.config.k6_compose_network,
                },
            },
            "reproducibility": {
                "deterministic_elements": [
                    "Workload arrival rate schedule and stage durations",
                    "Virtual user allocation and k6 scenario definition",
                    "Backend random seeds (REGRETLB_BACKEND_<ID>_DELAY_SEED) governing uniform random processing jitter",
                    "Administrative event timestamps and delay targets",
                ],
                "nondeterministic_elements": [
                    "OS thread scheduling and Go runtime goroutine preemption",
                    "Host kernel TCP/IP network stack latency and socket buffer dynamics",
                    "Docker bridge network virtual packet switching",
                    "Sub-millisecond timer resolution differences across operating systems",
                ],
            },
        }

        observability = None
        services = ["proxy", *self.config.admin_ports]
        if self.config.collect_observability:
            observability = {"schema_version": SCHEMA_VERSION, "sample_every": self.config.diagnostic_sample_every,
                             "snapshots": [], "errors": [], "dropped_events": None, "complete": False}
            if self.config.bandit_trace:
                observability["bandit_trace"] = True
            metadata["observability"] = observability

        # Dry run short-circuit
        if self.config.dry_run:
            logger.info("Dry run mode: validating without starting infrastructure.")
            metadata["valid"] = True
            metadata["dry_run"] = True
            metadata["research_valid"] = False
            metadata["end_time"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
            metadata["duration_seconds"] = 0.0

            trial_scenario_file = run_dir / "scenario.json"
            with open(trial_scenario_file, "w", encoding="utf-8") as f:
                json.dump(scenario, f, indent=2)

            override_file = run_dir / "compose.override.yaml"
            override_lines = ["services:", f"  {compose_service_name('proxy')}:", "    environment:"]
            for k, v in sorted(proxy_policy_env.items()):
                override_lines.append(f'      {k}: "{v}"')
            if observability is not None:
                override_lines.extend(compose_observability(
                    self.config.admin_ports, self.config.diagnostic_sample_every, self.config.bandit_trace,
                ))
            override_file.write_text("\n".join(override_lines) + "\n", encoding="utf-8")

            events_file = run_dir / "events.json"
            with open(events_file, "w", encoding="utf-8") as f:
                json.dump([], f, indent=2)

            with open(run_dir / "k6-summary.json", "w", encoding="utf-8") as f:
                json.dump({
                    "metadata": {"scenario_id": scenario_id, "routing_policy": policy},
                    "workload_integrity": {"total_requests": 0, "dropped_iterations": 0},
                    "outcomes": {"successful_200": 0},
                }, f, indent=2)

            with open(run_dir / "k6-output.log", "w", encoding="utf-8") as f:
                f.write("[DRY RUN] No k6 output generated\n")

            timeline = IntervalTimeline(events=[], scenario=scenario)
            DataCollector.collect_and_export(
                raw_metrics_path=run_dir / "raw-metrics.json",
                output_dir=run_dir,
                workload_start_wall=trial_start_wall,
                timeline=timeline,
                scenario=scenario,
                policy=policy,
                trial_index=trial_index,
                dropped_iterations=0,
                dry_run=True,
            )

            meta_file = run_dir / "metadata.json"
            with open(meta_file, "w", encoding="utf-8") as f:
                json.dump(metadata, f, indent=2)

            metrics_file = run_dir / "metrics.json"
            m_data = None
            if metrics_file.is_file():
                try:
                    with open(metrics_file, "r", encoding="utf-8") as mf:
                        m_data = json.load(mf)
                except Exception:
                    pass

            self.history.record_trial(
                metadata=metadata,
                run_dir=run_dir,
                metrics_data=m_data,
                note=self.config.note,
                hypothesis=self.config.hypothesis,
            )

            return TrialResult(
                trial_index=trial_index,
                scenario_id=scenario_id,
                policy=policy,
                run_dir=run_dir,
                valid=True,
                failure_reason=None,
                metadata=metadata,
                events=[],
                k6_result=None,
            )

        admin_client = AdminClient(
            admin_ports=self.config.admin_ports,
            admin_token=self.config.admin_token,
            timeout=self.config.http_timeout,
        )

        # Derive backend delay seeds
        env = {
            "REGRETLB_PROXY_POLICY": policy,
            "REGRETLB_PROXY_PORT": str(self.config.proxy_port),
            "REGRETLB_BACKEND_ADMIN_TOKEN": self.config.admin_token,
            "REGRETLB_BACKEND_A_ADMIN_PORT": str(self.config.admin_ports["backend-a"]),
            "REGRETLB_BACKEND_B_ADMIN_PORT": str(self.config.admin_ports["backend-b"]),
            "REGRETLB_BACKEND_C_ADMIN_PORT": str(self.config.admin_ports["backend-c"]),
            "REGRETLB_BACKEND_D_ADMIN_PORT": str(self.config.admin_ports["backend-d"]),
            "REGRETLB_BACKEND_E_ADMIN_PORT": str(self.config.admin_ports["backend-e"]),
            "REGRETLB_BACKEND_A_DELAY_SEED": str(trial_seed + 1),
            "REGRETLB_BACKEND_B_DELAY_SEED": str(trial_seed + 2),
            "REGRETLB_BACKEND_C_DELAY_SEED": str(trial_seed + 3),
            "REGRETLB_BACKEND_D_DELAY_SEED": str(trial_seed + 4),
            "REGRETLB_BACKEND_E_DELAY_SEED": str(trial_seed + 5),
        }
        env.update(proxy_policy_env)
        for backend, fields in capacity.items():
            prefix = f"REGRETLB_{backend.upper().replace('-', '_')}"
            env.update({f"{prefix}_{field.upper()}": str(value) for field, value in fields.items()})

        # Write trial-scoped compose override ensuring policy settings reach proxy
        override_file = run_dir / "compose.override.yaml"
        override_lines = ["services:", f"  {compose_service_name('proxy')}:", "    environment:"]
        for k, v in sorted(proxy_policy_env.items()):
            override_lines.append(f'      {k}: "{v}"')
        if observability is not None:
            override_lines.extend(compose_observability(
                self.config.admin_ports, self.config.diagnostic_sample_every, self.config.bandit_trace,
            ))
        override_file.write_text("\n".join(override_lines) + "\n", encoding="utf-8")

        compose_files = [
            self.repo_root / "deployments" / "compose.yaml",
            self.repo_root / "deployments" / "compose.experiments.yaml",
            override_file,
        ]

        docker_lifecycle = DockerLifecycle(
            compose_project=self.config.compose_project,
            compose_files=compose_files,
            repo_root=self.repo_root,
            env=env,
        )

        sync_coord = SyncCoordinator()
        events_recorded: List[EventExecutionRecord] = []
        k6_result: Optional[K6ExecutionResult] = None
        summary_data: Optional[Dict] = None
        k6_proc = None
        stream_thread = None
        cidfile = None
        failure_reasons: List[str] = []
        backends_cfg = scenario.get("backends", {})
        scheduled_events = list(scenario.get("events", []))
        scheduled_events.sort(key=lambda ev: float(ev.get("timestamp_seconds", 0.0)))

        interrupted = False
        try:
            # Clear stale containers from interrupted trials.
            docker_lifecycle.ensure_clean_state()

            docker_lifecycle.start(build=self.config.docker_build)

            docker_lifecycle.wait_until_healthy(
                proxy_port=self.config.proxy_port,
                admin_ports=self.config.admin_ports,
                admin_token=self.config.admin_token,
                timeout=self.config.readiness_timeout,
            )

            backends_cfg = scenario.get("backends", {})
            admin_client.apply_baseline(backends_cfg)
            metadata["backend_configurations"]["effective_capacity"] = admin_client.verify_capacity(capacity)
            if observability is not None:
                collect_metrics(docker_lifecycle, run_dir, services, "before", observability)

            summary_path = run_dir / "k6-summary.json"
            log_path = run_dir / "k6-output.log"
            raw_metrics_path = run_dir / "raw-metrics.json"
            cidfile = run_dir / "k6-container.cid" if k6_method == "docker" else None
            trial_scenario_file = run_dir / "scenario.json"
            with open(trial_scenario_file, "w", encoding="utf-8") as f:
                json.dump(scenario, f, indent=2)

            k6_cmd, k6_env = self.k6_runner.build_command(
                scenario_id=scenario_id,
                proxy_port=self.config.proxy_port,
                policy=policy,
                summary_output_path=summary_path,
                sync_url="",
                scenario_file=trial_scenario_file,
                raw_metrics_output_path=raw_metrics_path,
                http_timeout=f"{Decimal(str(self.config.http_timeout)):f}s",
                preallocated_vus=self.config.vus_preallocated,
                max_vus=self.config.vus_max,
                method=k6_method,
                docker_network=f"{self.config.compose_project}_ingress" if self.config.k6_compose_network else None,
                container_id_file=cidfile,
            )

            launch_monotonic = time.monotonic()
            k6_proc = subprocess.Popen(
                k6_cmd,
                cwd=str(self.repo_root),
                env=k6_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )

            k6_output_lines: List[str] = []

            def read_k6_stream():
                if k6_proc.stdout is None:
                    return
                for raw_line in k6_proc.stdout:
                    line = raw_line.rstrip("\r\n")
                    k6_output_lines.append(line)
                    sync_coord.on_stdout_line(line)

            stream_thread = threading.Thread(target=read_k6_stream, daemon=True)
            stream_thread.start()

            workload_start_mono = sync_coord.wait_for_start(
                timeout=20.0,
                fallback_monotonic=launch_monotonic,
            )

            # Skip scheduled changes when the workload clock cannot be verified.
            timing_verified = not timing_errors(sync_coord, [], [])
            if not timing_verified:
                failure_reasons.append("Workload start is missing or outside the 10 ms synchronization tolerance")
            for idx, ev in enumerate(scheduled_events if timing_verified else []):
                target_offset = float(ev.get("timestamp_seconds", 0.0))
                intended_mono = workload_start_mono + target_offset

                # Sleep until intended event time
                while True:
                    remaining = intended_mono - time.monotonic()
                    if remaining <= 0:
                        break
                    # Check if k6 process died prematurely
                    if k6_proc.poll() is not None:
                        failure_reasons.append("k6 process terminated before scheduled event")
                        break
                    time.sleep(min(remaining, 0.05))

                if k6_proc.poll() is not None:
                    break

                # Execute event
                rec = admin_client.execute_event(ev, idx, workload_start_mono)
                events_recorded.append(rec)
                if not rec.success or not rec.verified:
                    err_detail = rec.error or f"status={rec.status_code}"
                    failure_reasons.append(
                        f"Administrative event {idx} ({rec.action} on {rec.target}) failed: {err_detail}"
                    )

            # Allow 30 seconds beyond the scenario duration for k6 to exit.
            scenario_duration = float(scenario.get("duration_seconds", 60.0))
            k6_timeout = max(30.0, scenario_duration + 30.0)

            try:
                retcode = k6_proc.wait(timeout=k6_timeout)
            except subprocess.TimeoutExpired:
                k6_proc.kill()
                k6_proc.wait()
                retcode = -1
                failure_reasons.append(f"k6 process timed out after {k6_timeout}s")

            stream_thread.join(timeout=2.0)
            k6_stdout = "\n".join(k6_output_lines)
            with open(log_path, "w", encoding="utf-8") as f:
                f.write(k6_stdout)

            # Parse and validate summary
            summary_data: Optional[Dict] = None
            if summary_path.is_file():
                try:
                    with open(summary_path, "r", encoding="utf-8") as f:
                        summary_data = json.load(f)
                    dropped = summary_data.get("workload_integrity", {}).get("dropped_iterations", 0)
                    total_reqs = summary_data.get("workload_integrity", {}).get("total_requests", 0)
                    if dropped > 0:
                        failure_reasons.append(f"Dropped iterations detected in k6 summary: {dropped}")
                    if total_reqs == 0:
                        failure_reasons.append("Zero requests recorded in k6 summary")
                except Exception as e:
                    failure_reasons.append(f"Failed to read k6 summary JSON: {e}")
            else:
                failure_reasons.append("k6 summary JSON file was not generated")

            if retcode != 0:
                failure_reasons.append(f"k6 process exited with return code {retcode}")

            k6_result = K6ExecutionResult(
                returncode=retcode,
                started_at_wall=trial_start_wall,
                finished_at_wall=time.time(),
                duration_seconds=time.time() - trial_start_wall,
                stdout=k6_stdout,
                summary_data=summary_data,
                summary_path=summary_path,
                log_path=log_path,
                valid=(len(failure_reasons) == 0),
                validation_reason="; ".join(failure_reasons) or "OK",
            )

        except (Exception, KeyboardInterrupt) as e:
            if isinstance(e, KeyboardInterrupt):
                interrupted = True
                failure_reasons.append("Trial interrupted by user (KeyboardInterrupt)")
                logger.warning("Trial %d interrupted by user", trial_index)
            else:
                failure_reasons.append(admin_client.redact(f"Trial execution error: {e}"))
                logger.exception("Error during trial execution")

        finally:
            try:
                try:
                    if k6_proc is not None and k6_proc.poll() is None:
                        k6_proc.kill()
                        k6_proc.wait(timeout=10)
                finally:
                    if cidfile is not None and cidfile.is_file():
                        self.k6_runner.remove_container(cidfile)
                if stream_thread is not None:
                    stream_thread.join(timeout=2)
                    if stream_thread.is_alive():
                        failure_reasons.append("k6 stdout reader did not finish")
                if observability is not None:
                    collect_metrics(docker_lifecycle, run_dir, services, "after", observability)
                if observability is not None:
                    if self.config.diagnostic_sample_every:
                        collect_events(docker_lifecycle, run_dir, services, self.config.diagnostic_sample_every, observability)
                    if len(observability["snapshots"]) != 2 * len(services):
                        observability["errors"].append("missing one or more metrics snapshots")
                    observability["complete"] = not observability["errors"]
                    observability["finished_at"] = utc_now()
                    if observability["errors"]:
                        logger.warning("Incomplete observability export: %s", "; ".join(observability["errors"]))
            except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as exc:
                failure_reasons.append(f"Trial collection or process cleanup failed: {type(exc).__name__}")
                metadata["cleanup_failed"] = True
            finally:
                try:
                    docker_lifecycle.stop()
                except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                    failure_reasons.append(admin_client.redact(f"Trial teardown failed: {exc}"))
                    metadata["cleanup_failed"] = True

        # Finalize metadata
        trial_end_wall = time.time()
        metadata["end_time"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        metadata["duration_seconds"] = trial_end_wall - trial_start_wall

        # Timing analysis
        drifts = [rec.scheduling_drift_seconds for rec in events_recorded]
        latencies = [rec.request_latency_seconds for rec in events_recorded]

        metadata["timing_summary"] = {
            "sync_method": sync_coord.sync_method,
            "events_scheduled": len(scheduled_events),
            "events_executed": len(events_recorded),
            "max_scheduling_drift_seconds": max(map(abs, drifts)) if drifts else 0.0,
            "mean_scheduling_drift_seconds": (sum(drifts) / len(drifts)) if drifts else 0.0,
            "max_request_latency_seconds": max(latencies) if latencies else 0.0,
            "mean_request_latency_seconds": (sum(latencies) / len(latencies)) if latencies else 0.0,
            "synchronization": {
                "method": sync_coord.sync_method,
                "uncertainty_estimate_ms": round(sync_coord.sync_uncertainty_ms, 2),
                "description": (
                    "k6 first-executor iteration 0 timestamp synchronized via stdout"
                    if sync_coord.sync_method == "stdout"
                    else "Synchronized via HTTP webhook"
                    if sync_coord.sync_method == "webhook"
                    else "Fallback to process launch timestamp due to sync timeout"
                ),
            },
        }

        metadata["workload_completed"] = k6_result is not None and k6_result.returncode == 0

        # Write events.json
        events_file = run_dir / "events.json"
        with open(events_file, "w", encoding="utf-8") as f:
            json.dump([rec.to_dict() for rec in events_recorded], f, indent=2)

        # Process and export structured data (requests.csv and metrics.json)
        timeline = IntervalTimeline(events=[rec.to_dict() for rec in events_recorded], scenario=scenario)
        start_wall = sync_coord.workload_start_wall or trial_start_wall
        dropped_iters = summary_data.get("workload_integrity", {}).get("dropped_iterations", 0) if summary_data else 0

        raw_metrics_path = run_dir / "raw-metrics.json"
        DataCollector.collect_and_export(
            raw_metrics_path=raw_metrics_path,
            output_dir=run_dir,
            workload_start_wall=start_wall,
            timeline=timeline,
            scenario=scenario,
            policy=policy,
            trial_index=trial_index,
            dropped_iterations=dropped_iters,
            raw_metrics_mode=self.config.raw_metrics,
        )

        # Write metadata.json (initial before validation)
        metadata["valid"] = False
        metadata["research_valid"] = False
        metadata["failure_reason"] = "; ".join(failure_reasons) if failure_reasons else None
        meta_file = run_dir / "metadata.json"
        with open(meta_file, "w", encoding="utf-8") as f:
            json.dump(metadata, f, indent=2)

        # Validate trial artifacts on disk
        is_data_valid, data_errors = DataValidator.validate_trial(
            run_dir=run_dir,
            scenario=scenario,
            policy=policy,
            trial_index=trial_index,
        )
        for err in data_errors:
            if err not in failure_reasons:
                failure_reasons.append(err)
        metadata["workload_valid"] = is_data_valid and not failure_reasons
        research_errors = timing_errors(sync_coord, scheduled_events, events_recorded)
        if metadata["workload_valid"] and not research_errors:
            evidence_errors, clocks = verify_evidence(run_dir, scenario, start_wall, self.config.http_timeout,
                                                      observability, summary_data)
            research_errors.extend(evidence_errors)
            metadata["timing_summary"].update(clocks)
        failure_reasons.extend(research_errors)
        metadata["research_valid"] = metadata["valid"] = not failure_reasons
        metadata["failure_reason"] = "; ".join(failure_reasons) or None
        with open(meta_file, "w", encoding="utf-8") as f:
            json.dump(metadata, f, indent=2)

        # Record trial into persistent experiment history and research journal
        metrics_file = run_dir / "metrics.json"
        m_data = None
        if metrics_file.is_file():
            try:
                with open(metrics_file, "r", encoding="utf-8") as mf:
                    m_data = json.load(mf)
            except Exception:
                pass

        self.history.record_trial(
            metadata=metadata,
            run_dir=run_dir,
            metrics_data=m_data,
            note=self.config.note,
            hypothesis=self.config.hypothesis,
        )

        status_str = "VALID" if metadata["valid"] else "INVALID"
        logger.info(
            "=== Trial %d completed: [%s] (drift max=%.3fs, latency max=%.3fs) ===",
            trial_index,
            status_str,
            metadata["timing_summary"]["max_scheduling_drift_seconds"],
            metadata["timing_summary"]["max_request_latency_seconds"],
        )

        if interrupted:
            raise KeyboardInterrupt("Trial was interrupted by user")

        return TrialResult(
            trial_index=trial_index,
            scenario_id=scenario_id,
            policy=policy,
            run_dir=run_dir,
            valid=metadata["valid"],
            failure_reason=metadata["failure_reason"],
            metadata=metadata,
            events=events_recorded,
            k6_result=k6_result,
        )

    def run_all(self) -> List[TrialResult]:
        """Sequentially executes all configured repetitions for this experiment."""
        results: List[TrialResult] = []
        for i in range(1, self.config.repetitions + 1):
            res = self.run_trial(trial_index=i)
            results.append(res)
            if res.metadata.get("cleanup_failed"):
                break
        return results
