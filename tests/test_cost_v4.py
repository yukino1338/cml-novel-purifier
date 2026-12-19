from __future__ import annotations

from collections import Counter
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from tests.test_delete_authority_v2 import AD, apply_decisions, common, scan
import verify


class WorkCostTests(unittest.TestCase):
    def test_each_snapshot_is_hashed_once_per_validation_and_again_after_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            workspace, _, _ = scan(Path(directory), "第1章 风\n" + AD + "\n")
            with patch.object(common, "sha256_file", wraps=common.sha256_file) as file_hash:
                common.resolve_workspace_paths(workspace)
            counts = Counter(call.args[0] for call in file_hash.call_args_list)
            snapshot = workspace / "versions/v0_original.txt"
            self.assertEqual(counts[snapshot], 1)
            self.assertEqual(max(counts.values()), 1)
            original = snapshot.read_bytes()
            snapshot.chmod(0o600)
            snapshot.write_bytes(b"x" + original[1:])
            with self.assertRaises(common.WorkspaceIdentityError):
                common.resolve_workspace_paths(workspace)

    def test_non_overlapping_splices_match_independent_reverse_replay(self) -> None:
        text = "头" + ("星光🌌\n" * 1500) + "尾"
        records = [
            dict(action="delete", start=i, end=i+1, original=text[i:i+1], replacement="\n" if i % 5 else "")
            for i in [0, 1, *range(3, len(text) - 1, 7), len(text)-1]
        ]
        expected = text
        for row in reversed(records):
            expected = expected[:row["start"]] + row["replacement"] + expected[row["end"]:]
        records.reverse()
        self.assertEqual(apply_decisions.apply_operations(text, [SimpleNamespace(**r) for r in records]), expected)
        self.assertEqual(verify.replay_operations(text, records), (expected, []))
        self.assertEqual(verify.replay_operations(text, []), (text, []))
