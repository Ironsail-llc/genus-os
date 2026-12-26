"""Split-deployment doctor behaviour.

The Helm chart runs the engine, bridge and orchestrator as separate workloads.
It sets ``BRIDGE_URL`` / ``ORCHESTRATOR_URL`` on the engine to the in-cluster
Service names, does not deploy vision, and projects ``GENUS_BRIDGE_SSO_SECRET``
only into the bridge and dashboard. Run in the engine container, the doctor
must probe the URLs the deployment actually uses and must not report the
bridge's secret as missing on a process that never reads it.

Every test here runs with the host's service-url overrides removed by the
doctor conftest, so the single-host cases use the declared loopback defaults.
"""

from __future__ import annotations

import asyncio

import pytest

from robothor.doctor.checks import secrets as secret_checks
from robothor.doctor.checks import services as service_checks
from robothor.doctor.tests.conftest import make_ctx

BRIDGE_SERVICE_NAME = "http://bridge.internal:9100"
ORCHESTRATOR_SERVICE_NAME = "http://orchestrator.internal:9099"
VISION_SERVICE_NAME = "http://vision.internal:8600"


def _run(checks, check_id: str, ctx=None):
    check = next(item for item in checks if item.id == check_id)
    answer = asyncio.run(check.run(ctx or make_ctx()))
    return answer if isinstance(answer, list) else [answer]


@pytest.fixture
def settings(monkeypatch):
    """Re-resolve settings after a test sets one or more variables."""

    def _set(**pairs: str) -> None:
        from robothor.settings import reset_settings

        for name, value in pairs.items():
            monkeypatch.setenv(name, value)
        reset_settings()

    return _set


# ── services: URL resolution ─────────────────────────────────────────────────


def test_explicit_bridge_and_orchestrator_urls_override_the_declared_ports(settings) -> None:
    settings(
        BRIDGE_URL=BRIDGE_SERVICE_NAME,
        ORCHESTRATOR_URL=ORCHESTRATOR_SERVICE_NAME,
        ROBOTHOR_BRIDGE_PORT="9200",
        ROBOTHOR_ORCHESTRATOR_PORT="9199",
    )

    urls = service_checks._urls(make_ctx())

    assert urls["bridge"] == BRIDGE_SERVICE_NAME
    assert urls["orchestrator"] == ORCHESTRATOR_SERVICE_NAME


def test_a_service_url_is_normalised_without_a_trailing_slash(settings) -> None:
    settings(BRIDGE_URL=f"{BRIDGE_SERVICE_NAME}/")

    assert service_checks._urls(make_ctx())["bridge"] == BRIDGE_SERVICE_NAME


def test_an_explicit_engine_url_wins_over_the_engine_port(settings) -> None:
    settings(
        ROBOTHOR_ENGINE_URL="http://engine.internal:18800",
        ROBOTHOR_ENGINE_PORT="19000",
    )

    assert service_checks._urls(make_ctx())["engine"] == "http://engine.internal:18800"


def test_single_host_falls_back_to_loopback_ports_when_no_url_is_set(settings) -> None:
    settings(
        ROBOTHOR_ENGINE_PORT="19000",
        ROBOTHOR_BRIDGE_PORT="9200",
        ROBOTHOR_ORCHESTRATOR_PORT="9199",
        ROBOTHOR_VISION_PORT="8700",
    )

    urls = service_checks._urls(make_ctx())

    assert urls["engine"] == "http://127.0.0.1:19000"
    assert urls["bridge"] == "http://127.0.0.1:9200"
    assert urls["orchestrator"] == "http://127.0.0.1:9199"
    assert urls["vision"] == "http://127.0.0.1:8700"


def test_single_host_probes_vision_on_its_default_loopback_port(settings) -> None:
    assert service_checks._urls(make_ctx())["vision"] == "http://127.0.0.1:8600"


def test_split_deployment_probes_the_configured_urls(monkeypatch, settings) -> None:
    settings(BRIDGE_URL=BRIDGE_SERVICE_NAME, ORCHESTRATOR_URL=ORCHESTRATOR_SERVICE_NAME)
    seen: list[str] = []

    def _probe(url: str, _timeout: float) -> tuple[bool, str]:
        seen.append(url)
        return True, f"{url}/ready → 200"

    monkeypatch.setattr(service_checks, "_probe", _probe)

    assert _run(service_checks.CHECKS, "service.bridge")[0].status == "pass"
    assert _run(service_checks.CHECKS, "service.orchestrator")[0].status == "pass"
    assert seen == [BRIDGE_SERVICE_NAME, ORCHESTRATOR_SERVICE_NAME]


def test_a_refused_configured_url_still_fails(monkeypatch, settings) -> None:
    settings(BRIDGE_URL=BRIDGE_SERVICE_NAME)
    monkeypatch.setattr(service_checks, "_probe", lambda url, _t: (False, f"{url}: refused"))

    row = _run(service_checks.CHECKS, "service.bridge", make_ctx(services_expected=True))[0]

    assert row.status == "fail"
    assert "bridge.internal" in row.detail


# ── services: vision in a split deployment ───────────────────────────────────


def test_split_deployment_reports_vision_as_not_configured(monkeypatch, settings) -> None:
    settings(BRIDGE_URL=BRIDGE_SERVICE_NAME, ORCHESTRATOR_URL=ORCHESTRATOR_SERVICE_NAME)
    monkeypatch.setattr(
        service_checks, "_probe", lambda *_a: pytest.fail("vision must not be probed")
    )

    row = _run(service_checks.CHECKS, "service.vision")[0]

    assert row.status == "skip"
    assert "not configured" in row.detail.lower()
    assert service_checks._urls(make_ctx())["vision"] is None


def test_explicit_vision_url_is_probed_even_on_a_split_deployment(monkeypatch, settings) -> None:
    settings(BRIDGE_URL=BRIDGE_SERVICE_NAME, VISION_URL=VISION_SERVICE_NAME)
    seen: list[str] = []

    def _probe(url: str, _timeout: float) -> tuple[bool, str]:
        seen.append(url)
        return True, f"{url}/health → 200"

    monkeypatch.setattr(service_checks, "_probe", _probe)

    row = _run(service_checks.CHECKS, "service.vision")[0]

    assert row.status == "pass"
    assert seen == [VISION_SERVICE_NAME]


def test_an_explicit_vision_port_is_probed_on_a_split_deployment(monkeypatch, settings) -> None:
    settings(BRIDGE_URL=BRIDGE_SERVICE_NAME, ROBOTHOR_VISION_PORT="8700")
    seen: list[str] = []

    def _probe(url: str, _timeout: float) -> tuple[bool, str]:
        seen.append(url)
        return True, f"{url}/health → 200"

    monkeypatch.setattr(service_checks, "_probe", _probe)

    row = _run(service_checks.CHECKS, "service.vision")[0]

    assert row.status == "pass"
    assert seen == ["http://127.0.0.1:8700"]


def test_a_zero_vision_port_reports_vision_as_not_configured(monkeypatch, settings) -> None:
    settings(ROBOTHOR_VISION_PORT="0")
    monkeypatch.setattr(
        service_checks, "_probe", lambda *_a: pytest.fail("vision must not be probed")
    )

    row = _run(service_checks.CHECKS, "service.vision")[0]

    assert row.status == "skip"
    assert "not configured" in row.detail.lower()


def test_single_host_vision_still_probes_its_loopback_port(monkeypatch) -> None:
    seen: list[str] = []

    def _probe(url: str, _timeout: float) -> tuple[bool, str]:
        seen.append(url)
        return True, f"{url}/health → 200"

    monkeypatch.setattr(service_checks, "_probe", _probe)

    row = _run(service_checks.CHECKS, "service.vision")[0]

    assert row.status == "pass"
    assert seen == ["http://127.0.0.1:8600"]


# ── secrets: bridge SSO on a split deployment ────────────────────────────────


def test_bridge_sso_is_skipped_when_bridge_is_off_host_and_secret_unavailable(
    monkeypatch, settings
) -> None:
    settings(BRIDGE_URL=BRIDGE_SERVICE_NAME)
    monkeypatch.setattr("robothor.auth.runtime.auth_required", lambda: True)
    looked_up: list[str] = []

    def _secret_source(name: str, **_kwargs) -> str:
        looked_up.append(name)
        return "unavailable"

    monkeypatch.setattr("robothor.secrets.secret_source", _secret_source)

    row = _run(secret_checks.CHECKS, "secrets.bridge_sso")[0]

    assert row.status == "skip"
    assert "off-host" in row.detail
    assert "BRIDGE_URL" in row.detail
    assert looked_up == []


def test_bridge_sso_still_fails_on_single_host_when_missing(monkeypatch, settings) -> None:
    settings(BRIDGE_URL="http://127.0.0.1:9100")
    monkeypatch.setattr("robothor.auth.runtime.auth_required", lambda: True)
    monkeypatch.setattr("robothor.secrets.secret_source", lambda *_a, **_k: "missing")

    row = _run(secret_checks.CHECKS, "secrets.bridge_sso")[0]

    assert row.status == "fail"
    assert "nobody will be able to sign in" in row.detail


def test_bridge_sso_still_fails_on_single_host_when_vault_is_unreadable(
    monkeypatch, settings
) -> None:
    settings(BRIDGE_URL="http://127.0.0.1:9100")
    monkeypatch.setattr("robothor.auth.runtime.auth_required", lambda: True)
    monkeypatch.setattr("robothor.secrets.secret_source", lambda *_a, **_k: "unavailable")

    row = _run(secret_checks.CHECKS, "secrets.bridge_sso")[0]

    assert row.status == "fail"
    assert "vault unreadable" in row.detail


def test_bridge_sso_passes_on_single_host_when_present(monkeypatch, settings) -> None:
    settings(BRIDGE_URL="http://127.0.0.1:9100")
    monkeypatch.setattr("robothor.auth.runtime.auth_required", lambda: True)
    monkeypatch.setattr("robothor.secrets.secret_source", lambda *_a, **_k: "vault")

    row = _run(secret_checks.CHECKS, "secrets.bridge_sso")[0]

    assert row.status == "pass"


def test_bridge_sso_is_still_checked_in_the_bridge_process(monkeypatch, settings) -> None:
    """The bridge container binds a non-loopback address; its own doctor run
    must still fail when the secret it needs is missing, even when BRIDGE_URL
    names the Service it is itself serving."""
    settings(BRIDGE_URL=BRIDGE_SERVICE_NAME, ROBOTHOR_BRIDGE_HOST="0.0.0.0")
    monkeypatch.setattr("robothor.auth.runtime.auth_required", lambda: True)
    monkeypatch.setattr("robothor.secrets.secret_source", lambda *_a, **_k: "missing")

    row = _run(secret_checks.CHECKS, "secrets.bridge_sso")[0]

    assert row.status == "fail"
    assert "nobody will be able to sign in" in row.detail
