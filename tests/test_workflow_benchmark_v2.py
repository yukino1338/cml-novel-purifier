from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tests.test_workflow_v2 import ROOT
from tests.workflow_replay_v2 import synthetic
import benchmark_workflow


class WorkflowBenchmarkV2Tests(unittest.TestCase):
    def test_deterministic_benchmark_exercises_required_terminal_and_labels_metrics(self) -> None:
        self.assertEqual(synthetic("short", 13), synthetic("short", 13))
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "sample.json"
            argv = [
                "benchmark_workflow.py", "--profile", "smoke", "--repeat", "1",
                "--seed", "13", "--engine", str(ROOT), "--output", str(output),
            ]
            with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()):
                self.assertEqual(benchmark_workflow.main(), 0)
            report = json.loads(output.read_bytes())
        self.assertEqual(report["evidence_class"], "deterministic-replay")
        self.assertEqual(report["seed"], 13)
        self.assertEqual(set(report["cases"]), {"short"})
        result, = report["cases"]["short"]["after"]["runs"]
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["source_intact"])
        self.assertEqual(result["human_cases"], 0)
        self.assertGreater(result["agent_input_bytes"], 0)
        self.assertGreater(result["stage_seconds"]["verify"], 0)
        self.assertIsNone(result["token_input"])
