"""Measure local workflow replays using the evaluator-side synthetic driver."""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROFILES = {
    "smoke": ("short",),
    "ci": ("zero", "short", "verse", "dense-100k", "dense-1m", "late-conflict"),
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="ci", choices=tuple(PROFILES))
    parser.add_argument("--case", choices=PROFILES["ci"], action="append")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--seed", type=int, default=20260715)
    parser.add_argument("--engine", type=Path, default=ROOT)
    parser.add_argument("--compare", type=Path, help="Optional old checkout, run alternately on the same host")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 1 <= args.repeat <= 10:
        parser.error("--repeat must be from 1 to 10")
    engines = {"after": args.engine.resolve()}
    if args.compare:
        engines = {"before": args.compare.resolve(), **engines}
    output = {"evidence_class": "deterministic-replay", "seed": args.seed, "cases": {}}
    driver = ROOT / "tests/workflow_replay_v2.py"
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONHASHSEED": "0"}
    for case in args.case or PROFILES[args.profile]:
        results = {label: [] for label in engines}
        for index in range(args.repeat):
            for label, engine in (list(engines.items()) if index % 2 == 0 else reversed(engines.items())):
                process = subprocess.run(
                    [sys.executable, str(driver), str(engine), case, str(args.seed)],
                    check=False, capture_output=True, encoding="utf-8", env=env,
                )
                if process.returncode:
                    raise RuntimeError(f"{label} {case} exited {process.returncode}: {process.stderr}")
                results[label].append(json.loads(process.stdout))
                print(f"{case} {label} {index + 1}/{args.repeat} {results[label][-1]['status']}", flush=True)
        output["cases"][case] = {
            label: {
                "runs": rows,
                "median": {
                    key: statistics.median(row[key] for row in rows)
                    for key in ("seconds", "cpu_seconds", "peak_rss_bytes", "agent_input_bytes",
                                "mechanical_fields", "short_identifier_fields", "human_cases",
                                "resume_seconds", "workspace_bytes")
                },
            }
            for label, rows in results.items()
        }
        args.output.write_text(json.dumps(output, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
