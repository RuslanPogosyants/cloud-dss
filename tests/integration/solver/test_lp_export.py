"""Integration tests for safe ASCII LP model export readable by HiGHS."""

from __future__ import annotations

import tempfile
from pathlib import Path
from uuid import uuid4

import highspy
import pytest

from cloud_dss.adapters.solvers.pyomo_chebyshev import PyomoChebyshevSolver
from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.model import ServerConfiguration
from cloud_dss.domain.ports import OptimizationProblem
from cloud_dss.domain.value_objects import CRITERION_DIRECTIONS
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.domain.value_objects import GoalSpec
from cloud_dss.domain.value_objects import HardConstraints
from cloud_dss.domain.value_objects import OptimizationSettings


@pytest.mark.integration
def test_export_lp_model_produces_highs_readable_lp_when_names_have_cyrillic_and_operators() -> None:
    solver = PyomoChebyshevSolver()
    tricky_server = ServerConfiguration(
        id=uuid4(),
        provider='Яндекс Облако "Pro" + Extra:1',
        name="Сервер №1 - [Тест]\n+ 2xCPU: 'fast'",
        region="ru-central1",
        is_fz152_compliant=True,
        specs=CriteriaVector(30_000.0, 8, 32, 500, 99.95, 10.0, 10.0, 8),
    )
    goals = tuple(
        GoalSpec(
            criterion=key,
            target_value=10.0 if key != CriterionKey.SECURITY_SCORE else 8.0,
            weight=1.0,
            direction=CRITERION_DIRECTIONS[key],
        )
        for key in CriterionKey
    )
    problem = OptimizationProblem(
        goals=goals,
        hard_constraints=HardConstraints(min_nodes=1, max_nodes=3),
        settings=OptimizationSettings(
            mode=OptimizationMode.CLUSTER_SYNTHESIS,
            normalization=NormalizationMethod.PERCENTAGE_TARGET,
        ),
        catalog=(tricky_server,),
    )

    lp_text = solver.export_lp_model(problem)

    assert "Яндекс" not in lp_text
    assert "Сервер" not in lp_text
    assert "min" in lp_text.lower()
    assert "end" in lp_text.lower()

    with tempfile.TemporaryDirectory() as tmpdir:
        lp_path = Path(tmpdir) / "exported.lp"
        lp_path.write_text(lp_text, encoding="utf-8")
        highs = highspy.Highs()
        highs.setOptionValue("output_flag", False)
        status = highs.readModel(str(lp_path))
        assert status == highspy.HighsStatus.kOk
