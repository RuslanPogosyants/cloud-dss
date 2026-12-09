"""E2E test of full optimization flow, SSE notification, compare, exports, health, metrics."""

from __future__ import annotations

import asyncio
import json
from uuid import UUID

import pytest

from cloud_dss.adapters.redis_streams import sse_channel_for_user
from tests.e2e.conftest import E2EHarness
from tests.e2e.conftest import drain_worker_events


@pytest.mark.e2e
async def test_full_optimization_e2e_flow_with_presets_sse_compare_exports_and_metrics(
    e2e_harness: E2EHarness,
) -> None:
    # Login as seeded demo analyst
    login = await e2e_harness.client.post(
        "/api/v1/auth/login",
        json={"email": "analyst@cloud-dss.local", "password": "AnalystPassword123!"},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]
    user_id = UUID(login.json()["user"]["id"])
    headers = {"Authorization": f"Bearer {token}"}

    # 1. GET /presets
    presets_resp = await e2e_harness.client.get("/api/v1/presets", headers=headers)
    assert presets_resp.status_code == 200
    presets = presets_resp.json()
    assert len(presets) == 4
    fintech = presets[0]

    # 2. POST /scenarios
    create_resp = await e2e_harness.client.post(
        "/api/v1/scenarios",
        headers=headers,
        json={
            "title": "E2E Fintech Cluster",
            "description": "Full E2E validation",
            "goals": fintech["goals"],
            "hard_constraints": fintech["hard_constraints"],
            "settings": fintech["settings"],
        },
    )
    assert create_resp.status_code == 201
    scenario_id = create_resp.json()["id"]

    # 3. PATCH /scenarios/{id} -> is_stale = True
    patch_resp = await e2e_harness.client.patch(
        f"/api/v1/scenarios/{scenario_id}",
        headers=headers,
        json={
            "title": "E2E Fintech Cluster v2",
            "description": "Updated",
            "goals": fintech["goals"],
            "hard_constraints": fintech["hard_constraints"],
            "settings": fintech["settings"],
        },
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["is_stale"] is True

    # Subscribe to user-scoped SSE Redis channel before optimization so we catch analytics_ready
    pubsub = e2e_harness.container.redis_client.pubsub()
    await pubsub.subscribe(sse_channel_for_user(user_id))
    await asyncio.wait_for(pubsub.get_message(ignore_subscribe_messages=False, timeout=1.0), timeout=2.0)

    # 4. POST /scenarios/{id}/optimize (Run 1: Chebyshev alpha=0)
    opt1_resp = await e2e_harness.client.post(f"/api/v1/scenarios/{scenario_id}/optimize", headers=headers)
    assert opt1_resp.status_code == 200, opt1_resp.text
    run1 = opt1_resp.json()
    assert run1["status"] == "optimal"
    assert run1["analytics_status"] == "pending"
    run1_id = run1["id"]

    # Pump OutboxRelay + StreamEventConsumer -> triggers analytics + SSE publish
    await drain_worker_events(e2e_harness)

    sse_msg = await asyncio.wait_for(pubsub.get_message(ignore_subscribe_messages=True, timeout=2.0), timeout=3.0)
    await pubsub.unsubscribe()
    await pubsub.aclose()
    assert sse_msg is not None
    sse_payload = json.loads(str(sse_msg["data"]))
    assert sse_payload["event"] == "analytics_ready"
    assert sse_payload["run_id"] == run1_id

    # 5. GET /runs/{run_id} -> analytics now READY with Romero frontier, sensitivity, benchmark
    run1_ready = (await e2e_harness.client.get(f"/api/v1/runs/{run1_id}", headers=headers)).json()
    assert run1_ready["analytics_status"] == "ready"
    assert len(run1_ready["romero_frontier"]) == 11
    assert len(run1_ready["method_benchmark"]) == 3
    assert len(run1_ready["weight_sensitivity"]["points"]) == 16

    # Run 2 for POST /runs/compare
    opt2_resp = await e2e_harness.client.post(f"/api/v1/scenarios/{scenario_id}/optimize", headers=headers)
    assert opt2_resp.status_code == 200
    run2_id = opt2_resp.json()["id"]

    # 6. POST /runs/compare
    cmp_resp = await e2e_harness.client.post(
        "/api/v1/runs/compare",
        headers=headers,
        json={"run_ids": [run1_id, run2_id]},
    )
    assert cmp_resp.status_code == 200
    assert len(cmp_resp.json()["runs"]) == 2

    # 7. GET /runs/{run_id}/export.lp and export.json
    lp_resp = await e2e_harness.client.get(f"/api/v1/runs/{run1_id}/export.lp", headers=headers)
    assert lp_resp.status_code == 200
    assert lp_resp.headers["content-type"].startswith("text/plain")
    assert lp_resp.headers["content-disposition"] == f'attachment; filename="run_{run1_id}.lp"'
    assert "Minimize" in lp_resp.text or "min" in lp_resp.text.lower()

    json_resp = await e2e_harness.client.get(f"/api/v1/runs/{run1_id}/export.json", headers=headers)
    assert json_resp.status_code == 200
    assert json_resp.headers["content-disposition"] == f'attachment; filename="run_{run1_id}.json"'
    assert json_resp.json()["id"] == run1_id

    # 8. GET /system/architecture-stats, /health, /metrics
    stats_resp = await e2e_harness.client.get("/api/v1/system/architecture-stats", headers=headers)
    assert stats_resp.status_code == 200
    stats = stats_resp.json()
    assert stats["outbox_published"] > 0
    assert stats["stream"]["dlq_length"] == 0

    health_resp = await e2e_harness.client.get("/health")
    assert health_resp.status_code == 200
    assert health_resp.json()["status"] == "ok"

    metrics_resp = await e2e_harness.client.get("/metrics")
    assert metrics_resp.status_code == 200
    assert "cloud_dss_http_requests_total" in metrics_resp.text
