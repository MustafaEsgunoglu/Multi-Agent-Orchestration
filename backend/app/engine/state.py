"""Shared LangGraph StateGraph state schema and execution exceptions."""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


class ExecutionError(RuntimeError):
    """Base error for workflow compilation or runtime failures."""


class CostLimitExceededError(ExecutionError):
    """Raised when accumulated USD cost reaches execution_config.max_cost_usd."""


def _merge_dicts(left: dict[str, Any] | None, right: dict[str, Any] | None) -> dict[str, Any]:
    merged = dict(left or {})
    if right:
        merged.update(right)
    return merged


def _take_last(left: Any, right: Any) -> Any:
    return right if right is not None else left


def _take_max_int(left: int | None, right: int | None) -> int:
    return max(int(left or 0), int(right or 0))


def _take_max_float(left: float | None, right: float | None) -> float:
    return max(float(left or 0.0), float(right or 0.0))


class WorkflowState(TypedDict, total=False):
    """Canonical mutable state flowing through every compiled LangGraph StateGraph."""

    input: dict[str, Any]
    attachments: list[dict[str, Any]]
    messages: Annotated[list[dict[str, Any]], operator.add]
    context: Annotated[dict[str, Any], _merge_dicts]
    last_output: Annotated[str, _take_last]
    next_route: Annotated[str | None, _take_last]
    step_metrics: Annotated[list[dict[str, Any]], operator.add]
    artifacts: Annotated[list[dict[str, Any]], operator.add]
    total_tokens: Annotated[int, _take_max_int]
    total_cost_usd: Annotated[float, _take_max_float]
    human_decision: Annotated[str | None, _take_last]
    final_output: Annotated[dict[str, Any], _take_last]
