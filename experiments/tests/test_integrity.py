import csv
import datetime as dt
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from concurrent.futures import ThreadPoolExecutor

from experiments.orchestrator.admin import AdminClient, EventExecutionRecord
from experiments.orchestrator.config import ExperimentConfig, load_scenario
from experiments.orchestrator.history import ExperimentHistory
from experiments.orchestrator.integrity import expected_arrivals, timing_errors, verify_evidence
from experiments.orchestrator.k6 import K6Runner
from experiments.orchestrator.runner import ExperimentRunner


class ResearchIntegrityTests(unittest.TestCase):
    def test_mismatched_effective_capacity_prevents_workload(self):
        scenario = load_scenario("scenario_1_homogeneous")
        scenario["backends"]["backend-b"].update(workers=3, queue_capacity=0)
        with (
            TemporaryDirectory() as folder,
            patch("experiments.orchestrator.runner.DockerLifecycle") as docker,
            patch("experiments.orchestrator.runner.get_docker_version", return_value=None),
            patch("experiments.orchestrator.runner.get_k6_version", return_value=None),
            patch("experiments.orchestrator.runner.subprocess.Popen") as launch,
            patch.object(AdminClient, "apply_baseline"),
            patch.object(AdminClient, "get_workload") as readback,
        ):
            # Only A matches. The requested capacity must reach Compose even though B never confirms it.
            readback.side_effect = lambda name: scenario["backends"]["backend-a"]
            runner = ExperimentRunner(ExperimentConfig(scenario, "round-robin", output_dir=Path(folder), k6_exec="local"))
            runner.k6_runner.resolve_execution_method = Mock(return_value="local")
            with (patch("experiments.orchestrator.runner.get_git_commit", return_value="revision"),
                  patch("experiments.orchestrator.runner.source_tree_dirty", return_value=True),
                  self.assertLogs("regretlb.orchestrator", level="WARNING")):
                result = runner.run_trial(1)
            env = docker.call_args.kwargs["env"]
            self.assertEqual(env["REGRETLB_BACKEND_B_WORKERS"], "3")
            self.assertEqual(env["REGRETLB_BACKEND_B_QUEUE_CAPACITY"], "0")
            launch.assert_not_called()
            self.assertFalse(result.valid)
            self.assertIn("Backend backend-b effective workers", result.failure_reason)
            self.assertIsNone(result.metadata["backend_configurations"]["effective_capacity"])

    def test_effective_capacity_requires_exact_integer_readback(self):
        admin = AdminClient({}, "")
        admin.get_workload = Mock(return_value={"workers": 3, "queue_capacity": 0})
        expected = {"backend-b": {"workers": 3, "queue_capacity": 0}}
        self.assertEqual(admin.verify_capacity(expected), expected)
        admin.get_workload.return_value["queue_capacity"] = False
        with self.assertRaisesRegex(RuntimeError, "queue_capacity"):
            admin.verify_capacity(expected)

    def test_missing_clock_and_early_admin_event_fail(self):
        sync = SimpleNamespace(sync_method="fallback", workload_start_wall=100, sync_uncertainty_ms=0)
        self.assertTrue(timing_errors(sync, [], []))
        sync.sync_method = "stdout"
        sync.sync_uncertainty_ms = 10.01
        self.assertTrue(timing_errors(sync, [], []))
        sync.sync_uncertainty_ms = 10
        planned = [{"timestamp_seconds": 2, "target": "backend-a", "action": "reset"}]
        record = EventExecutionRecord(0, "backend-a", "reset", 2, 2, 0, .001, 200, True, True,
                                      triggered_at_epoch_seconds=102, acknowledged_at_epoch_seconds=102.001)
        self.assertEqual(timing_errors(sync, planned, [record]), [])
        record.scheduling_drift_seconds = -.101
        self.assertTrue(timing_errors(sync, planned, [record]))
        self.assertTrue(timing_errors(sync, planned, []))

    def test_research_accepts_failure_outcome_and_rejects_bad_trace_or_absent_evidence(self):
        scenario = {"backends": {f"backend-{letter}": {} for letter in "abcde"}, "duration_seconds": 1,
                    "workload": {"stages": [{"target_rps": 1, "duration_seconds": 1}]}}
        start = 1000

        def iso(at):
            return dt.datetime.fromtimestamp(at, tz=dt.timezone.utc).isoformat()

        def write_trace(root, elapsed):
            events = [(start, {"kind": "backend_selected", "backend_id": "backend-a",
                               "in_flight": [{"BackendID": backend} for backend in scenario["backends"]]}),
                      (start + elapsed, {"kind": "request_completed", "status": 502, "backend_id": "backend-a",
                                        "outcome": "transport_failure", "duration_ns": 30_000_000})]
            (root / "diagnostic-events.jsonl").write_text("\n".join(
                json.dumps({"time": iso(at), "event": {"request_id": "request-1", **event}}) for at, event in events),
                encoding="utf-8")

        with TemporaryDirectory() as folder:
            root = Path(folder)
            observation = {"type": "Point", "metric": "regretlb_request_observation",
                           "data": {"time": iso(start + .03), "value": 30, "tags": {"status": "502", "executor": "stage_0"}}}
            (root / "raw-metrics.json").write_text(json.dumps(observation) + "\n", encoding="utf-8")
            with (root / "requests.csv").open("w", encoding="utf-8", newline="") as stream:
                csv.writer(stream).writerows([["status_code", "timestamp_iso", "duration_ms"], [502, iso(start + .03), 30]])
            (root / "observability-before-proxy.prom").write_text("", encoding="utf-8")
            after = ['regretlb_proxy_requests_total{status="502"} 1']
            for backend in scenario["backends"]:
                after.append(f'regretlb_proxy_routed_requests_total{{backend="{backend}"}} {int(backend == "backend-a")}')
                (root / f"observability-after-{backend}.prom").write_text(
                    'regretlb_backend_rejections_total{reason="queue_full"} 0\n', encoding="utf-8")
                (root / f"observability-before-{backend}.prom").write_text("regretlb_backend_workers_capacity 4\n", encoding="utf-8")
            (root / "observability-after-proxy.prom").write_text("\n".join(after), encoding="utf-8")
            observability = {"complete": True, "sample_every": 1, "dropped_events": 0, "snapshots": [None] * 12}
            summary = {"workload_integrity": {"total_requests": 1, "dropped_iterations": 0}}
            write_trace(root, .03)
            self.assertEqual(verify_evidence(root, scenario, start, 5, observability, summary)[0], [])
            write_trace(root, .01)
            self.assertIn("10 ms", " ".join(verify_evidence(root, scenario, start, 5, observability, summary)[0]))
            self.assertTrue(verify_evidence(root, scenario, start, 5, None, summary)[0])
            (root / "raw-metrics.json").unlink()
            self.assertTrue(verify_evidence(root, scenario, start, 5, observability, summary)[0])

    def test_ramp_integrates_adjacent_rates(self):
        workload = {"pattern": "ramping", "stages": [{"target_rps": 80, "duration_seconds": 10},
                    {"target_rps": 120, "duration_seconds": 10}]}
        self.assertEqual(expected_arrivals({"workload": workload}), {"ramping_workload": 1800})

    def test_external_trials_share_one_container_mount_for_all_artifacts(self):
        root = Path(__file__).resolve().parents[2]
        with TemporaryDirectory() as folder:
            trial = Path(folder)
            command, _ = K6Runner(repo_root=root).build_command("test", 8080, "round-robin",
                trial / "k6-summary.json", "", trial / "scenario.json", trial / "raw-metrics.json", method="docker")
            self.assertIn(f"{trial.resolve()}:/trial-0", command)
            for argument in ("REGRETLB_SCENARIO_FILE=/trial-0/scenario.json", "REGRETLB_SUMMARY_OUTPUT=/trial-0/k6-summary.json",
                             "json=/trial-0/raw-metrics.json"):
                self.assertIn(argument, command)

    def test_history_keeps_dry_calls_separate_and_preserves_corruption(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            history = ExperimentHistory(root)
            history.record_trial({"valid": True, "dry_run": True}, root / "run-001")
            self.assertEqual(history.load_index()["valid_trials"], 0)
            self.assertEqual(history.load_index()["dry_runs"], 1)
            self.assertIn("DRY RUN", history.index_md_path.read_text(encoding="utf-8"))
            history.index_json_path.write_text("broken", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "rebuild"):
                history.record_trial({"valid": True}, root / "run-002")
            self.assertEqual(history.index_json_path.read_text(encoding="utf-8"), "broken")

    def test_concurrent_index_updates_keep_every_attempt(self):
        with TemporaryDirectory() as folder, ThreadPoolExecutor(max_workers=3) as pool:
            root = Path(folder)
            history = ExperimentHistory(root)

            def record(index):
                history.record_trial({"valid": True}, root / f"run-{index:03d}")

            list(pool.map(record, range(1, 7)))
            self.assertEqual(history.load_index()["valid_trials"], 6)

    def test_launch_preserves_timeout_and_teardown_failure_stops_repetitions(self):
        scenario = load_scenario("scenario_1_homogeneous")
        with (TemporaryDirectory() as folder, patch("experiments.orchestrator.runner.DockerLifecycle") as docker,
              patch("experiments.orchestrator.runner.get_docker_version", return_value=None),
              patch("experiments.orchestrator.runner.get_k6_version", return_value=None),
              patch.object(AdminClient, "apply_baseline"),
              patch.object(AdminClient, "verify_capacity", side_effect=lambda expected: expected),
              patch("experiments.orchestrator.runner.collect_metrics")):
            runner = ExperimentRunner(ExperimentConfig(scenario, "round-robin", output_dir=Path(folder), k6_exec="local",
                                                       http_timeout=1.25, repetitions=2, diagnostic_sample_every=0))
            runner.k6_runner.resolve_execution_method = Mock(return_value="local")
            runner.k6_runner.build_command = Mock(side_effect=OSError("k6 command unavailable"))
            docker.return_value.stop.side_effect = RuntimeError("Compose teardown error")
            with self.assertLogs("regretlb.orchestrator", level="WARNING"):
                results = runner.run_all()
            self.assertEqual(runner.k6_runner.build_command.call_args.kwargs["http_timeout"], "1.25s")
            self.assertEqual(len(results), 1)
            self.assertTrue(results[0].metadata["cleanup_failed"])
            self.assertFalse(results[0].metadata["research_valid"])
