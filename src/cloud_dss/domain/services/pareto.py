"""Pure 8-criteria Pareto dominance analysis for the cloud server catalog."""

from __future__ import annotations

from typing import Final
from uuid import UUID

from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import GoalDirection
from cloud_dss.domain.model import ServerConfiguration
from cloud_dss.domain.value_objects import CRITERION_DIRECTIONS
from cloud_dss.domain.value_objects import CriteriaVector

DOMINANCE_EPS: Final[float] = 1e-9


def is_dominated_by(candidate: CriteriaVector, other: CriteriaVector) -> bool:
    """Return True if other is at least as good on all 8 criteria and strictly better on >= 1."""
    cand_map = candidate.as_criteria_dict()
    other_map = other.as_criteria_dict()
    has_strict_improvement = False
    for key in CriterionKey:
        c_val = cand_map[key]
        o_val = other_map[key]
        if CRITERION_DIRECTIONS[key] == GoalDirection.LE:
            if o_val > c_val + DOMINANCE_EPS:
                return False
            if o_val < c_val - DOMINANCE_EPS:
                has_strict_improvement = True
        else:
            if o_val < c_val - DOMINANCE_EPS:
                return False
            if o_val > c_val + DOMINANCE_EPS:
                has_strict_improvement = True
    return has_strict_improvement


def find_pareto_efficient_ids(servers: list[ServerConfiguration]) -> set[UUID]:
    """Return IDs of servers that are not strictly dominated by any other server in the list."""
    efficient: set[UUID] = set()
    for candidate in servers:
        is_dominated = any(
            other.id != candidate.id and is_dominated_by(candidate.specs, other.specs) for other in servers
        )
        if not is_dominated:
            efficient.add(candidate.id)
    return efficient


def filter_pareto_efficient(servers: list[ServerConfiguration]) -> list[ServerConfiguration]:
    """Filter a server list keeping only Pareto-efficient configurations in original order."""
    efficient_ids = find_pareto_efficient_ids(servers)
    return [server for server in servers if server.id in efficient_ids]
