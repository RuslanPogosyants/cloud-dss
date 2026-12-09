"""Unit tests for 8-criteria Pareto dominance filtering."""

from __future__ import annotations

from uuid import uuid4

from cloud_dss.domain.model import ServerConfiguration
from cloud_dss.domain.services.pareto import filter_pareto_efficient
from cloud_dss.domain.services.pareto import find_pareto_efficient_ids
from cloud_dss.domain.services.pareto import is_dominated_by
from cloud_dss.domain.value_objects import CriteriaVector


def _make_server(name: str, specs: CriteriaVector) -> ServerConfiguration:
    return ServerConfiguration(
        id=uuid4(),
        provider="Selectel",
        name=name,
        region="ru-1",
        is_fz152_compliant=True,
        specs=specs,
    )


def test_pareto_identifies_strictly_dominated_server_when_all_eight_criteria_worse_or_equal() -> None:
    efficient_cheap = _make_server(
        "efficient-cheap",
        CriteriaVector(20_000.0, 8, 32, 500, 99.95, 10.0, 10.0, 8),
    )
    dominated = _make_server(
        "dominated",
        CriteriaVector(25_000.0, 8, 32, 500, 99.90, 15.0, 10.0, 8),
    )
    efficient_fast = _make_server(
        "efficient-fast",
        CriteriaVector(45_000.0, 16, 64, 1000, 99.99, 5.0, 25.0, 9),
    )

    assert is_dominated_by(dominated.specs, efficient_cheap.specs) is True
    assert is_dominated_by(efficient_cheap.specs, efficient_fast.specs) is False
    assert is_dominated_by(efficient_fast.specs, efficient_cheap.specs) is False

    efficient_ids = find_pareto_efficient_ids([efficient_cheap, dominated, efficient_fast])
    filtered = filter_pareto_efficient([efficient_cheap, dominated, efficient_fast])

    assert efficient_ids == {efficient_cheap.id, efficient_fast.id}
    assert [s.name for s in filtered] == ["efficient-cheap", "efficient-fast"]


def test_pareto_keeps_identical_twins_as_non_dominated_when_specs_equal() -> None:
    twin_a = _make_server("twin-a", CriteriaVector(20_000.0, 8, 32, 500, 99.95, 10.0, 10.0, 8))
    twin_b = _make_server("twin-b", CriteriaVector(20_000.0, 8, 32, 500, 99.95, 10.0, 10.0, 8))

    assert is_dominated_by(twin_a.specs, twin_b.specs) is False
    assert find_pareto_efficient_ids([twin_a, twin_b]) == {twin_a.id, twin_b.id}
