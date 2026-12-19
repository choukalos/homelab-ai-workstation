#!/usr/bin/env python3
"""workbench_collect — run workbench benchmark suite v1 against a candidate
model on an OpenAI-compatible endpoint and record the collected run.

Thin CLI wrapper around scripts/benchmark/collector.py:

    scripts/workbench_collect.py --tier quick                 # ~15 min
    scripts/workbench_collect.py --tier full                  # all 12 tasks
    scripts/workbench_collect.py --tier quick --dry-run       # selection only

Results land in data/benchmarks/workbench/collected/<candidate>/<run_ts>/.
See scripts/benchmark/collector.py --help for all flags.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.benchmark.collector import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
