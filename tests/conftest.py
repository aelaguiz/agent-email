import json

import pytest

from agent_email import config, roles


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A machine's agent-email folder, with one shared mailbox, one agent mailbox and an owner's own plus address."""
    root = tmp_path / ".agent-email"
    grants = tmp_path / "grants"
    repo = tmp_path / "brain"
    for d in (root, grants, repo):
        d.mkdir(parents=True)
    for name in ("chief", "fc", "side", "growth-lead"):
        (grants / f"gws-{name}-credentials.json").write_text("{}")
    (root / "config.json").write_text(json.dumps({
        "owner": "Owner", "owner_addresses": ["owner@example.com", "owner@example.org", "owner@gmail.com"],
        "grants_dir": str(grants), "home_machine": "m5", "agent_domain": "example.com",
        "start_time": "2026-11-06T00:00:00+00:00",
        "owner_accounts": {"fc": None, "side": "owner+agent@example.net"},
        "folders": [{"path": str(tmp_path), "account": "chief", "to": "owner@gmail.com"},
                    {"path": str(repo), "account": "chief", "to": "owner@example.org"},
                    {"path": str(tmp_path / "cj"), "account": "side", "to": "owner@example.net"}],
        "mailboxes": {"chief": {"role": "chief-of-staff"},
                      "side": {"address": "owner+agent@example.net", "own_mailbox": True, "role": "side-lead"}}}))
    (root / "machine.json").write_text(json.dumps({"name": "m5", "gws_bin": "/bin/true"}))
    monkeypatch.delenv("AGENT_EMAIL_HOME", raising=False)
    for name, value in (("ROOT", root), ("HOME", root), ("CONFIG", root / "config.json"), ("SENT", root / "sent"),
                        ("INBOUND", root / "inbound"), ("INBOX", root / "inbox"), ("LOGS", root / "logs"),
                        ("LOCK", root / "store.lock"), ("DEAD_LOGINS", root / "dead-logins.json"),
                        ("APPROVALS_SETTINGS", root / "approvals-settings")):
        monkeypatch.setattr(config, name, value)
    monkeypatch.setattr(roles, "sessions", lambda s=None: {})    # no agent running here, unless a test says so
    monkeypatch.setattr(roles, "role", lambda name, s=None: PEOPLE.get(name) and {
        "address": name, "name": name.replace("-", " ").title(), "member": PEOPLE[name]})
    return tmp_path


# Who is in each role in the tests' Pod Base. A test that changes hands sets its own.
PEOPLE = {"chief-of-staff": "M-1", "growth-lead": "M-2", "cfo": "M-3", "side-lead": "M-4"}
