"""Per-company isolated workspaces, auto-selection from cwd, AGENT_EMAIL_HOME precedence, and SSH forwarding."""
import io
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
import approvals.config
from approvals import pods, router, transcripts

from agent_email import cli, config, deliver, listener, records


@pytest.fixture
def two_workspaces(tmp_path, monkeypatch):
    """Root (~/.agent-email) for the primary company and ~/.agent-email/cratejoy for a second company."""
    root_ws = tmp_path / ".agent-email"
    cj_ws = root_ws / "cratejoy"
    root_grants = tmp_path / "grants-root"
    cj_grants = tmp_path / "grants-cj"
    psbrain = tmp_path / "workspace" / "psbrain"
    agentspace = tmp_path / "workspace" / "agentspace"
    pod_homes = tmp_path / "pod-homes"

    for d in (
        root_ws / "approvals-settings",
        cj_ws,
        root_grants,
        cj_grants,
        psbrain / "pods/growth/lead",
        psbrain / "projects/cratejoy",
        agentspace / "pods/exec/chief-of-staff",
        agentspace / "pods/paid/lead",
        tmp_path / "workspace" / "agentspace-old",
        pod_homes / "growth/lead",
        pod_homes / "cratejoy/exec/chief-of-staff",
        pod_homes / "cratejoy/paid/lead",
        tmp_path / "elsewhere",
    ):
        d.mkdir(parents=True, exist_ok=True)

    # Internal approvals-settings/config.json must never be mistaken for a company workspace.
    (root_ws / "approvals-settings" / "config.json").write_text(json.dumps({"default_herdr_session": "default"}))

    (psbrain / ".agent-identities.json").write_text(json.dumps({
        "folders": {"pods/growth/lead": "growth-lead"},
    }))
    (agentspace / ".agent-identities.json").write_text(json.dumps({
        "folders": {"pods/exec/chief-of-staff": "exec-chief", "pods/paid/lead": "paid-lead"},
    }))

    for name in ("chief", "fc", "growth-lead"):
        (root_grants / f"gws-{name}-credentials.json").write_text("{}")
    for name in ("cj-chief", "cj-owner", "paid-lead"):
        (cj_grants / f"gws-{name}-credentials.json").write_text("{}")

    # Root still carries a catch-all and even a legacy agentspace folder rule: cratejoy must still win.
    (root_ws / "config.json").write_text(json.dumps({
        "owner": "Owner",
        "owner_addresses": ["owner@example.com"],
        "grants_dir": str(root_grants),
        "home_machine": "m5",
        "agent_domain": "example.com",
        "domain": "example.com",
        "start_time": "2026-11-06T00:00:00+00:00",
        "machines": {"m5": "me@m5", "studio": "agents@studio"},
        "owner_accounts": {"fc": None},
        "default_account": "fc",
        "agent_repos": [str(psbrain)],
        "pod_homes_dir": str(pod_homes),
        "folders": [
            {"path": "~", "account": "chief", "to": "owner@example.com"},
            {"path": str(tmp_path), "account": "chief", "to": "owner@example.com"},
            {"path": str(psbrain), "account": "chief", "to": "owner@example.com"},
            {"path": str(agentspace), "account": "chief", "to": "owner@example.com"},
        ],
        "mailboxes": {"chief": {"folder": str(psbrain)}},
    }))
    (root_ws / "machine.json").write_text(json.dumps({"name": "m5", "gws_bin": shutil.which("true") or "/usr/bin/true"}))

    # Cratejoy workspace has NO machine.json of its own (inherits root_ws/machine.json).
    (cj_ws / "config.json").write_text(json.dumps({
        "owner": "Owner",
        "owner_addresses": ["owner@cratejoy.com"],
        "grants_dir": str(cj_grants),
        "home_machine": "m5",
        "domain": "cratejoy.com",
        "start_time": "2026-11-06T00:00:00+00:00",
        "machines": {"m5": "me@m5", "studio": "agents@studio"},
        "owner_accounts": {"cj-owner": "owner+agent@cratejoy.com"},
        "default_account": "cj-owner",
        "workspaces": [str(agentspace)],
        "pod_homes_dir": str(pod_homes / "cratejoy"),
        "agent_repos": [str(agentspace)],
        "folders": [
            {"path": "/", "account": "cj-chief", "to": "owner@cratejoy.com"},
            {"path": "~", "account": "cj-chief", "to": "owner@cratejoy.com"},
            {"path": str(agentspace), "account": "cj-chief", "to": "owner@cratejoy.com"},
            {"path": str(pod_homes / "cratejoy"), "account": "cj-chief", "to": "owner@cratejoy.com"},
        ],
        "mailboxes": {
            "cj-chief": {"address": "chief@cratejoy.com", "folder": str(agentspace), "agent_id": "exec-chief"},
        },
    }))

    monkeypatch.delenv("AGENT_EMAIL_HOME", raising=False)
    monkeypatch.delenv("POD_HOMES_DIR", raising=False)
    for var in ("AGENT_ID", "GIT_AUTHOR_NAME", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID",
                "ANTIGRAVITY_CONVERSATION_ID", "HERDR_SESSION", "APPROVALS_HOME", "POD_DASHBOARD_URL"):
        monkeypatch.delenv(var, raising=False)
    for attr in ("ROOT", "HOME", "CONFIG", "SENT", "INBOUND", "INBOX", "LOGS", "LOCK", "DEAD_LOGINS", "APPROVALS_SETTINGS"):
        monkeypatch.setattr(config, attr, getattr(config, attr))
    config.ROOT = root_ws
    config.use(root_ws)
    monkeypatch.setattr(transcripts, "live_sessions", lambda runtime: [])
    return SimpleNamespace(
        tmp=tmp_path,
        root=root_ws,
        cj=cj_ws,
        root_grants=root_grants,
        cj_grants=cj_grants,
        psbrain=psbrain,
        agentspace=agentspace,
        pod_homes=pod_homes,
    )


def test_homes_discovers_subworkspaces_and_skips_internal_dirs(two_workspaces):
    w = two_workspaces
    assert config.homes() == [w.root, w.cj]


def test_use_switches_all_workspace_scoped_paths_grants_and_labels(two_workspaces):
    w = two_workspaces
    config.use(w.cj)
    assert config.HOME == w.cj
    assert config.CONFIG == w.cj / "config.json"
    assert config.SENT == w.cj / "sent"
    assert config.INBOUND == w.cj / "inbound"
    assert config.INBOX == w.cj / "inbox"
    assert config.LOGS == w.cj / "logs"
    assert config.LOCK == w.cj / "store.lock"
    assert config.DEAD_LOGINS == w.cj / "dead-logins.json"
    assert config.APPROVALS_SETTINGS == w.cj / "approvals-settings"
    assert config.workspace_name() == "cratejoy"
    assert config.launchd_label() == "com.agent-email.listener.cratejoy"
    assert config.systemd_unit() == "agent-email-cratejoy"
    assert config.accounts() == ["cj-chief", "cj-owner", "paid-lead"]
    assert config.grant_path("cj-chief") == w.cj_grants / "gws-cj-chief-credentials.json"
    assert config.settings()["agent_domain"] == "cratejoy.com"
    assert config.machine()["name"] == "m5"   # inherited from ROOT/machine.json

    config.use(w.root)
    assert config.HOME == w.root
    assert config.CONFIG == w.root / "config.json"
    assert config.SENT == w.root / "sent"
    assert config.INBOUND == w.root / "inbound"
    assert config.INBOX == w.root / "inbox"
    assert config.LOGS == w.root / "logs"
    assert config.LOCK == w.root / "store.lock"
    assert config.DEAD_LOGINS == w.root / "dead-logins.json"
    assert config.APPROVALS_SETTINGS == w.root / "approvals-settings"
    assert config.workspace_name() is None
    assert config.launchd_label() == "com.agent-email.listener"
    assert config.systemd_unit() == "agent-email"
    assert config.accounts() == ["chief", "fc", "growth-lead"]
    assert config.grant_path("chief") == w.root_grants / "gws-chief-credentials.json"


def test_complete_runtime_isolation_between_workspaces(two_workspaces, monkeypatch):
    """sent/, inbound/, inbox/, dead-logins.json, and approvals-settings stay strictly isolated on config.use()."""
    w = two_workspaces

    # Write records and state in ROOT.
    config.use(w.root)
    records.write(records.sent_path("chief", "r-sent"), {"gmail_id": "r-sent", "account": "chief"})
    records.save_inbound({"ref": "EM-root1", "account": "chief"})

    # Switch to cratejoy and exercise every stateful path.
    config.use(w.cj)
    records.write(records.sent_path("cj-chief", "cj-sent"), {"gmail_id": "cj-sent", "account": "cj-chief"})
    records.save_inbound({"ref": "EM-cj1", "account": "cj-chief"})

    # Inbox attachments.
    class FakeAttachAccount:
        def attachment(self, mid, aid):
            return "aGVsbG8="  # base64("hello")

    payload = {"parts": [{"filename": "report.txt", "mimeType": "text/plain", "body": {"attachmentId": "a1", "size": 5}}]}
    saved = cli.save_attachments(FakeAttachAccount(), {"ref": "EM-cj1", "gmail_id": "cj1"}, payload)
    assert saved == [w.cj / "inbox" / "EM-cj1" / "report.txt"]
    assert not (w.root / "inbox" / "EM-cj1").exists()

    # Dead-logins tracking in listener.check_logins().
    l = listener.Listener()
    sent_notes = []
    monkeypatch.setattr(listener, "new_email", lambda *a: sent_notes.append(a))

    class BrokenAccount:
        def profile(self):
            raise listener.GmailError("invalid_grant")
        def token(self):
            raise listener.GmailError("invalid_grant")

    class HealthyAccount:
        def profile(self):
            return {"emailAddress": "chief@cratejoy.com"}
        def token(self):
            return "tok"

    l.accounts = {"cj-chief": HealthyAccount(), "cj-owner": BrokenAccount(), "paid-lead": HealthyAccount()}
    l.check_logins()
    assert json.loads((w.cj / "dead-logins.json").read_text()) == ["cj-owner"]
    assert not (w.root / "dead-logins.json").exists()
    assert len(sent_notes) == 1 and sent_notes[0][0] == "cj-chief"

    # deliver._use_our_settings() isolates approvals-settings per workspace.
    orig_approvals_home = approvals.config.HOME
    try:
        deliver._use_our_settings()
        assert (w.cj / "approvals-settings" / "config.json").exists()
        assert approvals.config.HOME == w.cj / "approvals-settings"
    finally:
        approvals.config.use(orig_approvals_home)

    # Verify zero cross-workspace visibility for sent/inbound records.
    assert [r["gmail_id"] for r in records.all_sent()] == ["cj-sent"]
    assert [r["ref"] for r in records.all_inbound()] == ["EM-cj1"]
    config.use(w.root)
    assert [r["gmail_id"] for r in records.all_sent()] == ["r-sent"]
    assert [r["ref"] for r in records.all_inbound()] == ["EM-root1"]


def test_choose_detects_company_workspace_from_repo_and_pod_homes(two_workspaces):
    w = two_workspaces
    assert config.choose(cwd=w.agentspace) == w.cj
    assert config.choose(cwd=w.agentspace / "pods/exec/chief-of-staff") == w.cj
    assert config.choose(cwd=w.pod_homes / "cratejoy/exec/chief-of-staff") == w.cj
    assert config.choose(cwd=w.pod_homes / "cratejoy") == w.cj
    assert config.choose(cwd=w.psbrain) == w.root
    assert config.choose(cwd=w.psbrain / "pods/growth/lead") == w.root
    assert config.choose(cwd=w.pod_homes / "growth/lead") == w.root
    assert config.choose(cwd=w.tmp / "workspace" / "agentspace-old") == w.root
    assert config.choose(cwd=w.psbrain / "projects/cratejoy") == w.root
    assert config.choose(cwd=w.tmp / "elsewhere") == w.root
    assert config.choose(domain="cratejoy.com") == w.cj
    assert config.choose(domain="owner@cratejoy.com") == w.cj
    assert config.choose(domain="example.com") == w.root


def test_choose_handles_repo_root_implicit_3level_pod_homes_pod_toml_and_domain(two_workspaces):
    w = two_workspaces
    # Strip workspaces & pod_homes_dir & folders & mailboxes & agent_repos to test each signal independently.
    base = json.loads((w.cj / "config.json").read_text())
    minimal = {k: v for k, v in base.items()
               if k not in ("workspaces", "repo_root", "pod_homes_dir", "agent_repos", "folders", "mailboxes")}

    # 1. Implicit 3-level pod-homes/<company>/<pod>/<member> works even without pod_homes_dir in cratejoy's config.
    (w.cj / "config.json").write_text(json.dumps(minimal))
    assert config.choose(cwd=w.pod_homes / "cratejoy/paid/lead") == w.cj
    assert config.choose(cwd=w.pod_homes / "growth/lead") == w.root

    # 2. domain ("cratejoy.com") matches workspace/cratejoy/... but never workspace/cratejoy-old/...
    cj_repo = w.tmp / "workspace" / "cratejoy" / "storefront"
    cj_old = w.tmp / "workspace" / "cratejoy-old" / "storefront"
    cj_repo.mkdir(parents=True)
    cj_old.mkdir(parents=True)
    assert config.choose(cwd=cj_repo) == w.cj
    assert config.choose(cwd=cj_old) == w.root

    # 3. repo_root alone matches agentspace and symlinked pod folder inside it.
    (w.cj / "config.json").write_text(json.dumps({**minimal, "repo_root": str(w.agentspace)}))
    assert config.choose(cwd=w.agentspace / "pods/paid/lead") == w.cj
    link = w.agentspace / "pods/paid/symlink-seat"
    link.symlink_to(w.pod_homes / "cratejoy/paid/lead")
    assert config.choose(cwd=link) == w.cj

    # 4. Ancestor pod.toml with company_slug matches even for an unlisted repo name.
    unlisted = w.tmp / "other-repos" / "cj-extra"
    (unlisted / "sub").mkdir(parents=True)
    (unlisted / "pod.toml").write_text('company_slug = "cratejoy"\n')
    (w.cj / "config.json").write_text(json.dumps(minimal))
    assert config.choose(cwd=unlisted / "sub") == w.cj


def test_explicit_agent_email_home_takes_precedence_over_cwd(two_workspaces, monkeypatch, capsys):
    w = two_workspaces
    # cwd is in psbrain, but explicit AGENT_EMAIL_HOME pins cratejoy.
    monkeypatch.chdir(w.psbrain / "pods/growth/lead")
    monkeypatch.setenv("AGENT_EMAIL_HOME", str(w.cj))
    assert config.choose(cwd=w.psbrain / "pods/growth/lead") == w.cj
    cli.main(["whoami"])
    out = capsys.readouterr().out
    assert "chief@cratejoy.com" in out and "owner@cratejoy.com" in out

    # Doctor reports cratejoy's LaunchAgent label when pinned to cratejoy.
    monkeypatch.setattr(cli, "check_accounts", lambda s: [{"account": "cj-chief", "address": "chief@cratejoy.com", "ok": True}])
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))
    cli.main(["doctor"])
    out = capsys.readouterr().out
    assert "com.agent-email.listener.cratejoy" in out

    # Conversely, cwd is in agentspace, but explicit AGENT_EMAIL_HOME pins root.
    monkeypatch.chdir(w.agentspace / "pods/exec/chief-of-staff")
    monkeypatch.setenv("AGENT_EMAIL_HOME", str(w.root))
    assert config.choose(cwd=w.agentspace / "pods/exec/chief-of-staff") == w.root
    cli.main(["doctor"])
    out = capsys.readouterr().out
    assert "(com.agent-email.listener)" in out
    assert "com.agent-email.listener.cratejoy" not in out


def test_choose_respects_company_session_env_outside_known_paths(two_workspaces, monkeypatch):
    w = two_workspaces
    monkeypatch.delenv("AGENT_EMAIL_HOME", raising=False)
    for var in ("HERDR_SESSION", "APPROVALS_HOME", "POD_DASHBOARD_URL"):
        monkeypatch.delenv(var, raising=False)
    elsewhere = w.tmp / "unlisted-scratch"
    elsewhere.mkdir(parents=True, exist_ok=True)
    assert config.choose(cwd=elsewhere) == w.root

    monkeypatch.setenv("APPROVALS_HOME", "/Users/test/.approvals/cratejoy")
    assert config.choose(cwd=elsewhere) == w.cj
    monkeypatch.delenv("APPROVALS_HOME")

    monkeypatch.setenv("POD_DASHBOARD_URL", "https://pods.cratejoy.com")
    assert config.choose(cwd=elsewhere) == w.cj
    monkeypatch.delenv("POD_DASHBOARD_URL")

    monkeypatch.setenv("HERDR_SESSION", "cratejoy-pods")
    assert config.choose(cwd=elsewhere) == w.cj


def test_cli_auto_selects_workspace_from_cwd_when_env_unset(two_workspaces, monkeypatch, capsys):
    w = two_workspaces
    monkeypatch.delenv("AGENT_EMAIL_HOME", raising=False)

    # Repo path under agentspace -> cratejoy.
    monkeypatch.chdir(w.agentspace / "pods/exec/chief-of-staff")
    cli.main(["whoami"])
    out = capsys.readouterr().out
    assert "chief@cratejoy.com (gws-cj-chief)" in out and "owner@cratejoy.com" in out

    # 3-level pod home under ~/pod-homes/cratejoy -> cratejoy.
    monkeypatch.chdir(w.pod_homes / "cratejoy/exec/chief-of-staff")
    cli.main(["whoami"])
    out = capsys.readouterr().out
    assert "chief@cratejoy.com (gws-cj-chief)" in out

    # Sending from cratejoy forwards AGENT_EMAIL_HOME to gws-<account>.
    calls = []
    monkeypatch.setattr(cli.subprocess, "run", lambda args, **kw: calls.append((args, kw)) or SimpleNamespace(returncode=0))
    with pytest.raises(SystemExit) as res:
        cli.main(["send", "--for", "asked", "--subject", "Hi", "--body", "Update"])
    assert res.value.code == 0
    assert calls[0][0][0].endswith("gws-cj-chief")
    assert calls[0][1]["env"]["AGENT_EMAIL_HOME"] == str(w.cj)

    # 2-level pod home under ~/pod-homes/growth/lead -> root.
    monkeypatch.chdir(w.pod_homes / "growth/lead")
    cli.main(["whoami"])
    out = capsys.readouterr().out
    assert "chief@example.com (gws-chief)" in out and "owner@example.com" in out


def test_ssh_running_adopt_handoff_and_accounts_forward_portable_agent_email_home(two_workspaces, monkeypatch, capsys):
    w = two_workspaces

    # Root workspace keeps remote commands clean without AGENT_EMAIL_HOME prefix.
    config.use(w.root)
    assert cli.remote_command("running", "growth-lead") == "$HOME/.local/bin/agent-email running growth-lead"
    assert cli.remote_command("adopt") == "$HOME/.local/bin/agent-email adopt"
    assert cli.remote_command("accounts", "--json") == "$HOME/.local/bin/agent-email accounts --json"

    # Non-root workspace forwards portable "$HOME/.agent-email/cratejoy" (never hardcoding local username/paths).
    config.use(w.cj)
    for args, expected in (
        (("running", "paid-lead"), 'AGENT_EMAIL_HOME="$HOME/.agent-email/cratejoy" $HOME/.local/bin/agent-email running paid-lead'),
        (("adopt",), 'AGENT_EMAIL_HOME="$HOME/.agent-email/cratejoy" $HOME/.local/bin/agent-email adopt'),
        (("accounts", "--json"), 'AGENT_EMAIL_HOME="$HOME/.agent-email/cratejoy" $HOME/.local/bin/agent-email accounts --json'),
    ):
        got = cli.remote_command(*args)
        assert got == expected
        assert str(Path.home()) not in got
        assert str(w.tmp) not in got

    # End-to-end handoff under cratejoy sends portable AGENT_EMAIL_HOME to both `running` and `adopt`.
    records.save_inbound({
        "ref": "EM-cj9", "gmail_id": "cj9", "thread_id": "t9", "kind": "new",
        "account": "cj-chief", "mailbox": "chief@cratejoy.com", "subject": "Budget",
        "reply_to": "owner@cratejoy.com", "agent_id": "exec-chief", "folder": str(w.agentspace),
        "sent_id": None, "reach": {"session_id": "s1"}, "received_at": records.iso(),
        "attempts": 0, "next_try": records.iso(), "notified_at": records.iso(),
        "read_at": records.iso(), "answered_at": None, "warned": False,
    })
    ssh_calls = []

    def fake_ssh(cmd, **kw):
        ssh_calls.append((cmd, kw.get("input")))
        remote = cmd[-1]
        return SimpleNamespace(returncode=0, stdout="yes\n" if "running" in remote else "", stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake_ssh)
    cli.cmd_handoff(SimpleNamespace(ref="EM-cj9", agent="paid-lead"))
    assert len(ssh_calls) == 2
    assert ssh_calls[0][0][-1] == 'AGENT_EMAIL_HOME="$HOME/.agent-email/cratejoy" $HOME/.local/bin/agent-email running paid-lead'
    assert ssh_calls[1][0][-1] == 'AGENT_EMAIL_HOME="$HOME/.agent-email/cratejoy" $HOME/.local/bin/agent-email adopt'
    assert records.load_inbound("EM-cj9") is None

    # Remote `running` and `adopt` with AGENT_EMAIL_HOME=cratejoy operate strictly on cratejoy's workspace.
    monkeypatch.setenv("AGENT_EMAIL_HOME", str(w.cj))
    monkeypatch.setattr(transcripts, "live_sessions",
                        lambda runtime: [(99, "s-paid", str(w.agentspace / "pods/paid/lead"))] if runtime == "claude" else [])
    capsys.readouterr()
    cli.main(["running", "paid-lead"])
    assert capsys.readouterr().out.strip() == "yes"
    cli.main(["running", "growth-lead"])
    assert capsys.readouterr().out.strip() == "no"

    monkeypatch.setattr(cli.sys, "stdin", io.StringIO(ssh_calls[1][1]))
    cli.main(["adopt"])
    adopted = json.loads((w.cj / "inbound" / "EM-cj9.json").read_text())
    assert adopted["agent_id"] == "paid-lead" and adopted["folder"].endswith("pods/paid/lead")
    assert not (w.root / "inbound" / "EM-cj9.json").exists()

    # Fleet accounts check under cratejoy also forwards AGENT_EMAIL_HOME over SSH.
    fleet_cmds = []
    monkeypatch.setattr(cli, "check_accounts", lambda s: [{"account": "cj-chief", "address": "chief@cratejoy.com", "ok": True}])
    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **kw: fleet_cmds.append(cmd) or SimpleNamespace(
        returncode=0, stdout=json.dumps([{"account": "cj-chief", "address": "chief@cratejoy.com", "ok": True}]), stderr=""))
    cli.main(["accounts", "--fleet"])
    assert len(fleet_cmds) == 1
    assert fleet_cmds[0][-1] == 'AGENT_EMAIL_HOME="$HOME/.agent-email/cratejoy" $HOME/.local/bin/agent-email accounts --json'


def test_approvals_m3a_pin_imports_and_supports_multi_company_pod_homes(tmp_path, monkeypatch):
    """Verify bumped approvals 7b6b30b imports cleanly and exposes M3a multi-company pod-homes resolution."""
    assert callable(pods._known_companies)
    assert callable(pods._repo_company_slug)
    assert callable(approvals.config._required_tokens)
    assert hasattr(router, "deliver")

    ap_root = tmp_path / ".approvals"
    ap_cj = ap_root / "cratejoy"
    ap_cj.mkdir(parents=True)
    (ap_root / "config.json").write_text(json.dumps({"bot_token_file": "/dev/null"}))
    (ap_cj / "config.json").write_text(json.dumps({"bot_token_file": "/dev/null", "id_prefix": "CJ"}))
    monkeypatch.setattr(approvals.config, "ROOT", ap_root)
    assert "cratejoy" in pods._known_companies()

    # 3-level ~/pod-homes/cratejoy/<pod>/<member> resolves to the repo whose pod.toml has company_slug = "cratejoy".
    repo = tmp_path / "workspace" / "agentspace"
    seat = tmp_path / "pod-homes" / "cratejoy" / "paid" / "lead"
    (repo / "pods" / "paid").mkdir(parents=True)
    seat.mkdir(parents=True)
    pod_bin = repo / "pod"
    pod_bin.write_text("#!/bin/sh\nexit 0\n")
    pod_bin.chmod(0o755)
    (repo / "pod.toml").write_text('company_slug = "cratejoy"\n')
    monkeypatch.delenv("POD_COMMAND", raising=False)
    monkeypatch.delenv("POD_HOMES_DIR", raising=False)

    found = pods.command(str(seat))
    assert found is not None
    assert Path(found[0]).resolve() == pod_bin.resolve()
    assert found[1] == "paid"
    assert Path(found[2]).resolve() == seat.resolve()
