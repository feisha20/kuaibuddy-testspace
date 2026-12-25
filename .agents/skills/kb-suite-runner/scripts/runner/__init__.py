"""KB-SUITE-001 模块化跨环境回归执行引擎。"""

from __future__ import annotations

from .common import (
    ENV_TO_LANGFUSE,
    RunnerContext,
    extract_account_context_snapshots,
    extract_records,
    extract_sse_usage_points,
    extract_sys_and_tools_from_obs,
    has_real_memory_index,
    load_env_config_from_yaml_file,
    now_local_str,
    parse_env_config_yaml,
    parse_yaml_lite,
    summarize_observations,
    unpack_zip_texts,
)
from .cases_core import evaluate_case01, evaluate_case02, evaluate_case03, evaluate_case04, run_case01, run_case02, run_case03, run_case04
from .cases_tools import evaluate_case05, evaluate_case07, run_case05, run_case07
from .cases_platform import evaluate_case06, evaluate_case08, evaluate_case09, evaluate_case10, run_case06, run_case08, run_case09, run_case10

def __getattr__(name: str):
    # 兼容旧调用方，按需取目录，避免在导入执行器时锁定用例清单。
    if name == "ALL_CASE_IDS":
        from render_suite_report import parse_suite_catalog
        return [case["id"] for case in parse_suite_catalog()["cases"]]
    raise AttributeError(name)


__all__ = [
    "ALL_CASE_IDS",
    "ENV_TO_LANGFUSE",
    "RunnerContext",
    "extract_account_context_snapshots",
    "extract_records",
    "extract_sse_usage_points",
    "extract_sys_and_tools_from_obs",
    "has_real_memory_index",
    "load_env_config_from_yaml_file",
    "now_local_str",
    "parse_env_config_yaml",
    "parse_yaml_lite",
    "summarize_observations",
    "unpack_zip_texts",
    "run_case01",
    "run_case02",
    "run_case03",
    "run_case04",
    "run_case05",
    "run_case06",
    "run_case07",
    "run_case08",
    "run_case09",
    "run_case10",
    "evaluate_case01",
    "evaluate_case02",
    "evaluate_case03",
    "evaluate_case04",
    "evaluate_case05",
    "evaluate_case06",
    "evaluate_case07",
    "evaluate_case08",
    "evaluate_case09",
    "evaluate_case10",
]
