"""scripts/devops_send_emails.py: one message to all recipients; fail on unresolvable."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "devops_send_emails.py"


def _load():
    spec = importlib.util.spec_from_file_location("devops_send_emails_script", _SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["devops_send_emails_script"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def run_dir(tmp_path):
    week = tmp_path / "2026-05-11"
    week.mkdir()
    (week / "report.html").write_text("<html>report</html>")
    (week / "meta.json").write_text(json.dumps({"subject": "Dev Team Operations Report — W"}))
    return tmp_path


def _args(run_dir, *extra):
    return ["--week-start", "2026-05-11", "--runs-dir", str(run_dir), *extra]


def test_env_recipients_get_one_message(run_dir, monkeypatch):
    mod = _load()
    sent = []
    monkeypatch.setenv("DEVOPS_REPORT_RECIPIENTS", "alice@example.com, bob@example.com")
    monkeypatch.setattr(mod, "_send_html", lambda to, s, h: sent.append((to, s, h)) or {})
    monkeypatch.setattr(mod, "_load_recipients", lambda: pytest.fail("memory block not used"))
    assert mod.main(_args(run_dir)) == 0
    assert len(sent) == 1
    assert sent[0][0] == ["alice@example.com", "bob@example.com"]
    assert sent[0][1] == "Dev Team Operations Report — W"


def test_to_override_wins(run_dir, monkeypatch):
    mod = _load()
    sent = []
    monkeypatch.setenv("DEVOPS_REPORT_RECIPIENTS", "alice@example.com")
    monkeypatch.setattr(mod, "_send_html", lambda to, s, h: sent.append(to) or {})
    assert mod.main(_args(run_dir, "--to", "carol@example.com")) == 0
    assert sent == [["carol@example.com"]]


def test_memory_block_mixed_entries(run_dir, monkeypatch):
    mod = _load()
    sent = []
    monkeypatch.delenv("DEVOPS_REPORT_RECIPIENTS", raising=False)
    monkeypatch.setattr(
        mod,
        "_load_recipients",
        lambda: [
            {"name": "Alice", "person_id": "p1"},
            {"name": "Bob", "email": "bob@example.com"},
            "dave@example.com",
        ],
    )
    monkeypatch.setattr(mod, "_lookup_email", lambda pid: "alice@example.com")
    monkeypatch.setattr(mod, "_send_html", lambda to, s, h: sent.append(to) or {})
    assert mod.main(_args(run_dir)) == 0
    assert sent == [["alice@example.com", "bob@example.com", "dave@example.com"]]


def test_unresolvable_recipient_exits_nonzero(run_dir, monkeypatch):
    mod = _load()
    sent = []
    monkeypatch.delenv("DEVOPS_REPORT_RECIPIENTS", raising=False)
    monkeypatch.setattr(
        mod,
        "_load_recipients",
        lambda: [{"name": "Alice", "person_id": "p1"}, {"name": "Ghost", "person_id": "p2"}],
    )
    monkeypatch.setattr(
        mod, "_lookup_email", lambda pid: "alice@example.com" if pid == "p1" else None
    )
    monkeypatch.setattr(mod, "_send_html", lambda to, s, h: sent.append(to) or {})
    assert mod.main(_args(run_dir)) == 1
    assert sent == [["alice@example.com"]]


def test_invalid_env_address_is_unresolvable(run_dir, monkeypatch):
    mod = _load()
    monkeypatch.setenv("DEVOPS_REPORT_RECIPIENTS", "alice@example.com,not-an-email")
    monkeypatch.setattr(mod, "_send_html", lambda to, s, h: {})
    assert mod.main(_args(run_dir)) == 1


def test_missing_report_fails(tmp_path, monkeypatch):
    mod = _load()
    monkeypatch.setenv("DEVOPS_REPORT_RECIPIENTS", "alice@example.com")
    assert mod.main(_args(tmp_path)) == 1


def test_a_second_run_for_the_same_week_sends_nothing(run_dir, monkeypatch):
    mod = _load()
    sent = []
    monkeypatch.setenv("DEVOPS_REPORT_RECIPIENTS", "alice@example.com, bob@example.com")
    monkeypatch.setattr(mod, "_send_html", lambda to, s, h: sent.append(to) or {})
    assert mod.main(_args(run_dir)) == 0
    assert mod.main(_args(run_dir)) == 0  # a resumed step runs the script again
    assert sent == [["alice@example.com", "bob@example.com"]]


def test_a_failed_send_needs_a_not_sent_decision_before_retry(run_dir, monkeypatch):
    mod = _load()
    sent = []
    monkeypatch.setenv("DEVOPS_REPORT_RECIPIENTS", "alice@example.com")

    def fail(to, s, h):
        raise RuntimeError("gws exit 1")

    monkeypatch.setattr(mod, "_send_html", fail)
    assert mod.main(_args(run_dir)) == 1
    monkeypatch.setattr(mod, "_send_html", lambda to, s, h: sent.append(to) or {})
    assert mod.main(_args(run_dir)) == 1
    assert sent == []
    assert mod.main(_args(run_dir, "--reconcile-send", "not-sent")) == 0
    assert mod.main(_args(run_dir)) == 0
    assert sent == [["alice@example.com"]]


def test_ambiguous_send_blocks_restart_until_operator_records_sent(run_dir, monkeypatch):
    mod = _load()
    calls = []
    monkeypatch.setenv("DEVOPS_REPORT_RECIPIENTS", "alice@example.com")

    def uncertain(to, s, h):
        calls.append(to)
        raise TimeoutError("provider response lost after acceptance")

    monkeypatch.setattr(mod, "_send_html", uncertain)
    assert mod.main(_args(run_dir)) == 1
    assert mod.main(_args(run_dir)) == 1
    assert calls == [["alice@example.com"]]
    assert (run_dir / "2026-05-11" / "send-uncertain.json").exists()

    assert mod.main(_args(run_dir, "--reconcile-send", "sent")) == 0
    assert mod.main(_args(run_dir)) == 0
    assert calls == [["alice@example.com"]]
    assert json.loads((run_dir / "2026-05-11" / "sent.json").read_text()) == ["alice@example.com"]


def test_operator_can_record_not_sent_before_retry(run_dir, monkeypatch):
    mod = _load()
    calls = []
    monkeypatch.setenv("DEVOPS_REPORT_RECIPIENTS", "alice@example.com")

    def uncertain(to, s, h):
        calls.append(to)
        raise TimeoutError("provider response lost")

    monkeypatch.setattr(mod, "_send_html", uncertain)
    assert mod.main(_args(run_dir)) == 1
    monkeypatch.setattr(mod, "_send_html", lambda to, s, h: calls.append(to) or {})
    assert mod.main(_args(run_dir, "--reconcile-send", "not-sent")) == 0
    assert mod.main(_args(run_dir)) == 0
    assert calls == [["alice@example.com"], ["alice@example.com"]]


def test_receipt_write_failure_after_provider_acceptance_blocks_restart(run_dir, monkeypatch):
    mod = _load()
    calls = []
    monkeypatch.setenv("DEVOPS_REPORT_RECIPIENTS", "alice@example.com")
    monkeypatch.setattr(mod, "_send_html", lambda to, s, h: calls.append(to) or {})
    write = mod._write_json

    def fail_receipt(path, value):
        if path.name == "sent.json":
            raise OSError("receipt write interrupted")
        write(path, value)

    monkeypatch.setattr(mod, "_write_json", fail_receipt)
    with pytest.raises(OSError, match="receipt write interrupted"):
        mod.main(_args(run_dir))
    assert mod.main(_args(run_dir)) == 1
    assert calls == [["alice@example.com"]]


def test_only_recipients_not_yet_sent_this_week_get_the_report(run_dir, monkeypatch):
    mod = _load()
    sent = []
    monkeypatch.setattr(mod, "_send_html", lambda to, s, h: sent.append(to) or {})
    monkeypatch.setenv("DEVOPS_REPORT_RECIPIENTS", "alice@example.com")
    assert mod.main(_args(run_dir)) == 0
    monkeypatch.setenv("DEVOPS_REPORT_RECIPIENTS", "Alice@example.com, bob@example.com")
    assert mod.main(_args(run_dir)) == 0
    assert sent == [["alice@example.com"], ["bob@example.com"]]


def test_another_week_is_sent_as_usual(run_dir, monkeypatch):
    mod = _load()
    sent = []
    other = run_dir / "2026-05-18"
    other.mkdir()
    for name in ("report.html", "meta.json"):
        (other / name).write_text((run_dir / "2026-05-11" / name).read_text())
    monkeypatch.setenv("DEVOPS_REPORT_RECIPIENTS", "alice@example.com")
    monkeypatch.setattr(mod, "_send_html", lambda to, s, h: sent.append(to) or {})
    assert mod.main(_args(run_dir)) == 0
    assert mod.main(["--week-start", "2026-05-18", "--runs-dir", str(run_dir)]) == 0
    assert sent == [["alice@example.com"], ["alice@example.com"]]


def test_a_to_dry_run_neither_blocks_nor_is_blocked_by_the_real_send(run_dir, monkeypatch):
    mod = _load()
    sent = []
    monkeypatch.setenv("DEVOPS_REPORT_RECIPIENTS", "alice@example.com")
    monkeypatch.setattr(mod, "_send_html", lambda to, s, h: sent.append(to) or {})
    assert mod.main(_args(run_dir, "--to", "alice@example.com")) == 0  # dry run
    assert mod.main(_args(run_dir)) == 0  # the week's real send still goes
    assert mod.main(_args(run_dir, "--to", "alice@example.com")) == 0  # a deliberate re-send
    assert mod.main(_args(run_dir)) == 0  # the real send is not repeated
    assert sent == [["alice@example.com"]] * 3
    assert json.loads((run_dir / "2026-05-11" / "sent.json").read_text()) == ["alice@example.com"]
