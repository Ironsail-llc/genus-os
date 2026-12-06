"""Every ladder consumer must honor `alert`, not just one of them.

PR #190 made the alert rung real but wired notify_guardrail_alert() into the
exec_allowlist check alone. The other consumers still branch solely on
`== "enforce"` and fall through to the observe path, so promoting THOSE flags
to alert would still notify nobody — the same silent no-op, one layer down.

The original contract test only required >=1 consumer to act on alert, so it
passed while the gap remained. This pins per-consumer coverage.
"""

from __future__ import annotations

from pathlib import Path

import robothor.engine.feature_flags as ff

# (module, the ladder flag it consumes)
LADDER_CONSUMERS = [
    ("robothor/engine/guardrails.py", "exec_allowlist"),
    # 2026-08-24: both post-run ladder notifications moved with _finish_run in
    # the runner decomposition (phase 1) — the consumers' alert rung lives in
    # the finalization mixin now.
    ("robothor/engine/run_finalizer.py", "completion_contract + sandbox_default"),
    ("robothor/memory/drift.py", "rip 7 (memory drift)"),
]

REPO_ROOT = Path(ff.__file__).resolve().parents[2]


def test_every_ladder_consumer_honors_alert():
    missing = []
    for rel, flag in LADDER_CONSUMERS:
        src = (REPO_ROOT / rel).read_text()
        if "notify_guardrail_alert" not in src:
            missing.append(f"{rel} ({flag})")
    assert not missing, (
        "these ladder consumers never call notify_guardrail_alert, so promoting "
        "their flag to 'alert' notifies nobody — the middle rung is a silent "
        f"no-op for them: {missing}"
    )


class TestAlertRoutesThroughAlertDigest:
    """Guardrail alert mode routes through alerts as warning (digest + throttled),
    never via unthrottled direct Telegram pages."""

    def test_alert_routes_to_warning_digest_and_never_posts_direct_telegram(self, monkeypatch):
        import robothor.crm.dal as dal
        import robothor.engine.alerts as alerts_mod
        import robothor.engine.feature_flags as ff

        alerts_mod._delivered_at.clear()
        notifs: list[dict] = []
        monkeypatch.setattr(dal, "send_notification", lambda **kw: notifs.append(kw) or "id-1")
        monkeypatch.setenv("ROBOTHOR_TELEGRAM_BOT_TOKEN", "tok")
        monkeypatch.setenv("ROBOTHOR_TELEGRAM_CHAT_ID", "42")

        posted: list[str] = []
        monkeypatch.setattr(ff, "_post_telegram", lambda text: posted.append(text) or True)

        assert ff.notify_guardrail_alert(
            guardrail_name="exec_allowlist", agent_id="auto-agent", reason="chained shell"
        )
        # Repeat within cooldown is throttled rather than flooding.
        assert ff.notify_guardrail_alert(
            guardrail_name="exec_allowlist", agent_id="auto-agent", reason="chained shell"
        )

        assert posted == [], "notify_guardrail_alert must not bypass alerts with direct Telegram"
        assert len(notifs) == 1
        assert notifs[0]["notification_type"] == "alert_digest"
        assert "exec_allowlist" in notifs[0]["subject"]
