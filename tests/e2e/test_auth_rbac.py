"""E2E security tests: Auth, RBAC, IDOR (incl. cache hit), CSRF, SSE isolation, Event Log privacy."""

from __future__ import annotations

import asyncio
import json
from uuid import UUID

import pytest

from cloud_dss.adapters.redis_streams import sse_channel_for_user
from tests.e2e.conftest import E2EHarness
from tests.e2e.conftest import drain_worker_events


async def _register_user(harness: E2EHarness, email: str, password: str, full_name: str) -> dict[str, object]:
    resp = await harness.client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": full_name},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert resp.status_code == 201, resp.text
    data: dict[str, object] = resp.json()
    return data


@pytest.mark.e2e
async def test_auth_lifecycle_session_duplicate_mass_assignment_and_logout(e2e_harness: E2EHarness) -> None:
    # Guest session is always 200 (never red 401 on initial page load)
    guest_resp = await e2e_harness.client.get("/api/v1/auth/session")
    assert guest_resp.status_code == 200
    assert guest_resp.json() == {"authenticated": False, "user": None}

    # Mass-assignment attempt ("role": "admin") rejected with 422
    mass_assign = await e2e_harness.client.post(
        "/api/v1/auth/register",
        json={"email": "bad@test.local", "password": "Password123!", "full_name": "Bad", "role": "admin"},
    )
    assert mass_assign.status_code == 422

    # Valid registration -> 201
    reg = await _register_user(e2e_harness, "alice@test.local", "AlicePass123!", "Alice")
    token = str(reg["access_token"])

    # Duplicate email -> 409
    dup = await e2e_harness.client.post(
        "/api/v1/auth/register",
        json={"email": "alice@test.local", "password": "AlicePass123!", "full_name": "Alice 2"},
    )
    assert dup.status_code == 409

    # Wrong password -> 401
    bad_login = await e2e_harness.client.post(
        "/api/v1/auth/login",
        json={"email": "alice@test.local", "password": "WrongPassword!"},
    )
    assert bad_login.status_code == 401

    # Logout invalidates cookie AND revokes token -> subsequent /me returns 401
    logout_resp = await e2e_harness.client.post(
        "/api/v1/auth/logout",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert logout_resp.status_code == 200

    after_logout = await e2e_harness.client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert after_logout.status_code == 401


@pytest.mark.e2e
async def test_rbac_idor_csrf_and_event_log_privacy(e2e_harness: E2EHarness) -> None:
    # Register two distinct analysts: Alice and Bob
    alice_reg = await _register_user(e2e_harness, "alice_idor@test.local", "AlicePass123!", "Alice")
    alice_token = str(alice_reg["access_token"])
    alice_headers = {"Authorization": f"Bearer {alice_token}"}

    bob_reg = await _register_user(e2e_harness, "bob_idor@test.local", "BobPass123!", "Bob")
    bob_token = str(bob_reg["access_token"])
    bob_headers = {"Authorization": f"Bearer {bob_token}"}

    # Analyst cannot mutate catalog (POST /servers -> 403)
    forbidden_server = await e2e_harness.client.post(
        "/api/v1/servers",
        headers=alice_headers,
        json={
            "provider": "Test",
            "name": "Hack",
            "region": "ru-1",
            "is_fz152_compliant": True,
            "monthly_cost_rub": 10000,
            "vcpu": 4,
            "ram_gb": 16,
            "nvme_gb": 100,
            "sla_percent": 99.9,
            "latency_ms": 10,
            "network_gbps": 5,
            "security_score": 8,
        },
    )
    assert forbidden_server.status_code == 403

    # Alice creates a scenario from preset and runs optimization
    presets = (await e2e_harness.client.get("/api/v1/presets")).json()
    preset = presets[0]
    sc_resp = await e2e_harness.client.post(
        "/api/v1/scenarios",
        headers=alice_headers,
        json={
            "title": "Alice Secret Scenario",
            "description": "Private",
            "goals": preset["goals"],
            "hard_constraints": preset["hard_constraints"],
            "settings": preset["settings"],
        },
    )
    assert sc_resp.status_code == 201, sc_resp.text
    scenario_id = sc_resp.json()["id"]

    opt_resp = await e2e_harness.client.post(f"/api/v1/scenarios/{scenario_id}/optimize", headers=alice_headers)
    assert opt_resp.status_code == 200, opt_resp.text
    run_id = opt_resp.json()["id"]

    # Pump worker so Redis cache run_analytics:{run_id} is warmed!
    await drain_worker_events(e2e_harness)

    # Bob tries IDOR on Alice's scenario, optimize, run (even with warm cache!), export.lp, export.json, compare
    assert (await e2e_harness.client.get(f"/api/v1/scenarios/{scenario_id}", headers=bob_headers)).status_code == 403
    assert (
        await e2e_harness.client.post(f"/api/v1/scenarios/{scenario_id}/optimize", headers=bob_headers)
    ).status_code == 403
    assert (await e2e_harness.client.get(f"/api/v1/runs/{run_id}", headers=bob_headers)).status_code == 403
    assert (await e2e_harness.client.get(f"/api/v1/runs/{run_id}/export.lp", headers=bob_headers)).status_code == 403
    assert (await e2e_harness.client.get(f"/api/v1/runs/{run_id}/export.json", headers=bob_headers)).status_code == 403
    assert (
        await e2e_harness.client.post("/api/v1/runs/compare", headers=bob_headers, json={"run_ids": [run_id]})
    ).status_code == 403

    # Event Log privacy: Bob's /system/architecture-stats must NOT leak Alice's OptimizationCompleted event
    bob_stats = await e2e_harness.client.get("/api/v1/system/architecture-stats", headers=bob_headers)
    assert bob_stats.status_code == 200
    bob_event_ids = [ev["aggregate_id"] for ev in bob_stats.json()["events"]]
    assert scenario_id not in bob_event_ids

    # SSE without auth -> 401
    e2e_harness.client.cookies.clear()
    assert (await e2e_harness.client.get("/api/v1/events/stream")).status_code == 401

    # Cookie-authenticated mutation without Origin or X-Requested-With -> 403 CSRF
    login_resp = await e2e_harness.client.post(
        "/api/v1/auth/login",
        json={"email": "alice_idor@test.local", "password": "AlicePass123!"},
    )
    assert login_resp.status_code == 200
    csrf_blocked = await e2e_harness.client.patch(
        "/api/v1/auth/me",
        json={
            "full_name": "CSRF Attempt",
            "default_normalization": "payoff_table",
            "default_mode": "cluster_synthesis",
        },
    )
    assert csrf_blocked.status_code == 403

    # Same cookie mutation WITH X-Requested-With -> 200
    csrf_allowed = await e2e_harness.client.patch(
        "/api/v1/auth/me",
        headers={"X-Requested-With": "XMLHttpRequest"},
        json={
            "full_name": "Alice Updated",
            "default_normalization": "catalog_range",
            "default_mode": "discrete_selection",
        },
    )
    assert csrf_allowed.status_code == 200
    assert csrf_allowed.json()["full_name"] == "Alice Updated"


@pytest.mark.e2e
async def test_sse_pubsub_channel_is_user_scoped(e2e_harness: E2EHarness) -> None:
    alice = await _register_user(e2e_harness, "sse_a@test.local", "Password123!", "SSE Alice")
    bob = await _register_user(e2e_harness, "sse_b@test.local", "Password123!", "SSE Bob")
    alice_user = alice["user"]
    bob_user = bob["user"]
    assert isinstance(alice_user, dict) and isinstance(bob_user, dict)
    alice_uid = UUID(str(alice_user["id"]))
    bob_uid = UUID(str(bob_user["id"]))

    pubsub = e2e_harness.container.redis_client.pubsub()
    await pubsub.subscribe(sse_channel_for_user(alice_uid))
    # Drain subscribe confirmation message
    await asyncio.wait_for(pubsub.get_message(ignore_subscribe_messages=False, timeout=1.0), timeout=2.0)

    # Publish to Bob -> Alice must NOT receive it
    await e2e_harness.container.event_publisher.notify_sse(bob_uid, {"event": "analytics_ready", "for": "bob"})
    await e2e_harness.container.event_publisher.notify_sse(alice_uid, {"event": "analytics_ready", "for": "alice"})

    msg = await asyncio.wait_for(pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0), timeout=2.0)
    await pubsub.unsubscribe()
    await pubsub.aclose()

    assert msg is not None
    payload = json.loads(str(msg["data"]))
    assert payload["for"] == "alice"
