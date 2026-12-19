"""Workbench benchmark suite package (benchmark redesign, benchmark_todo.md).

suite_v1     — the 12-task suite v1 definitions + deterministic graders
               and baked LLM-judge prompt builders.
mock_tools   — mock tool environments for the 5 DevOps tool-chain tasks
               (OpenAI-style tool schemas + deterministic executors).
coding_graders — sandboxed hidden-test graders for the 3 coding tasks.

Contract with scripts/workbench_score.py (unchanged):
  * deterministic tasks produce det_score in [0, 1]
  * rubric tasks produce judge messages for "judge.messages"
  * the collector writes manifest.json + transcripts/<task>.json
"""
from .suite_v1 import (  # noqa: F401
    SUITE_VERSION,
    TASKS,
    TASKS_BY_ID,
    TaskSpec,
    bake_judge_messages,
    grade_task,
    domain_counts,
    manifest_task_entry,
)
