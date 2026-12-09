"""E2E tests for HTML dashboard, vendored Plotly bundle, and CSP headers."""

from __future__ import annotations

import re

import pytest

from tests.e2e.conftest import E2EHarness


@pytest.mark.e2e
async def test_root_html_serves_zero_cdn_dashboard_with_strict_csp(e2e_harness: E2EHarness) -> None:
    resp = await e2e_harness.client.get("/")

    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    csp = resp.headers.get("content-security-policy", "")
    assert "script-src 'self'" in csp

    html = resp.text
    # Check that no external scripts or stylesheets are referenced
    external_tags = re.findall(r'<(?:script|link)[^>]+(?:src|href)=["\']https?://', html, flags=re.IGNORECASE)
    assert external_tags == []
    assert "/static/vendor/plotly.min.js" in html
    assert "/static/app.js" in html
    assert "/static/charts.js" in html
    assert "/static/styles.css" in html
    # Regression guard: decimal/cost inputs must use step="any" to accept arbitrary round numbers in HTML5
    assert 'id="srv-cost" type="number" step="any"' in html
    assert 'id="hc-max-cost" type="number" step="any"' in html


@pytest.mark.e2e
async def test_vendored_plotly_bundle_is_served_locally_with_scatterpolar_support(
    e2e_harness: E2EHarness,
) -> None:
    resp = await e2e_harness.client.get("/static/vendor/plotly.min.js")

    assert resp.status_code == 200
    assert len(resp.content) > 500_000
    assert b"scatterpolar" in resp.content
