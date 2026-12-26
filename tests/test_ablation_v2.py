from __future__ import annotations

import unittest

from tests.ablation_v2 import CONDITIONS, TASKS, WEIGHTS, choose, schedule, score


class AblationV2Tests(unittest.TestCase):
    budgets = {"seconds": 10, "visible_input_bytes": 1000}

    def observations(self):
        return {
            row["slot_id"]: {
                "state": "scored", "vetoes": [], "checkpoints": {key: [10, 10] for key in WEIGHTS},
                "resources": {"seconds": 10, "visible_input_bytes": 1000},
            }
            for row in schedule()
        }

    def test_reproducible_balanced_schedule_nothing_simulated(self) -> None:
        slots = schedule()
        self.assertEqual(slots, schedule())
        self.assertEqual(len({row["slot_id"] for row in slots}), 18)
        for repeat in range(1, 4):
            self.assertEqual(
                {(row["task"], row["condition"]) for row in slots if row["repeat"] == repeat},
                {(task, condition) for task in TASKS for condition in CONDITIONS},
            )
        with self.assertRaisesRegex(ValueError, "all 18"):
            choose(slots, {}, self.budgets)

    def test_budget_penalty_and_score_with_a_nonperfect_observation(self) -> None:
        observation = next(iter(self.observations().values()))
        observation["checkpoints"]["promotion"] = [3, 5]
        observation["resources"]["seconds"] = 20
        self.assertEqual(score(observation, self.budgets), 87.5)
        observation["checkpoints"]["protected"] = [0, 0]
        with self.assertRaisesRegex(ValueError, "checkpoint"):
            score(observation, self.budgets)

    def test_missing_repeat_relabel_and_order_drift_are_rejected_before_scoring(self) -> None:
        for change in ("duplicate", "repeat", "bool", "order", "foreign"):
            slots = schedule()
            row = slots[0]
            if change == "duplicate":
                index = next(i for i, slot in enumerate(slots) if i and
                             (slot["task"], slot["condition"]) == (row["task"], row["condition"]))
                slots[index] = row.copy()
            elif change == "order":
                slots[0], slots[1] = slots[1], slots[0]
            elif change == "foreign":
                row["slot_id"] = "other"
            else:
                row["repeat"] = True if change == "bool" else 2
            obs = {entry["slot_id"]: {"state": "failed"} for entry in slots}
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "all 18"):
                choose(slots, obs, self.budgets)

    def test_rejects_leak_and_vetoes_condition_even_if_other_slots_are_good(self) -> None:
        observations = self.observations()
        entry = next(row for row in schedule() if row["condition"] == "C")
        observation = observations[entry["slot_id"]]
        observation["vetoes"] = ["protected_text_damaged"]
        result = choose(schedule(), observations, self.budgets)
        self.assertEqual(result["slot_scores"][entry["slot_id"]], 0)
        self.assertEqual(result["selected"], "B")
        observation["protocol_leak"] = True
        with self.assertRaisesRegex(ValueError, "suspend study"):
            choose(schedule(), observations, self.budgets)

    def test_extra_guidance_requires_gain_and_no_task_regression(self) -> None:
        observations = self.observations()
        for row in schedule():
            if row["condition"] == "C":
                observations[row["slot_id"]]["checkpoints"]["workflow"] = [8, 10]
            if row["condition"] == "A" and row["task"] == "T2":
                observations[row["slot_id"]]["checkpoints"]["workflow"] = [9, 10]
        self.assertEqual(choose(schedule(), observations, self.budgets)["selected"], "B")
        perfect = self.observations()
        self.assertEqual(choose(schedule(), perfect, self.budgets)["selected"], "C")
