"""The real script, run with a fake gws, under the oldest Python it has to support."""
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "bin" / "gws-account"
PYTHON = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else shutil.which("python3")


@pytest.fixture
def world(tmp_path):
    root, grants, bin_dir = tmp_path / ".agent-email", tmp_path / "grants", tmp_path / "bin"
    for d in (root, grants, bin_dir, tmp_path / ".local" / "bin"):
        d.mkdir(parents=True)
    fake = bin_dir / "real-gws"
    fake.write_text('#!/bin/sh\necho "$@" > "$HOME/called"\nenv > "$HOME/env"\n'
                    'echo \'{"id":"m1","threadId":"t1"}\'\nexit ${FAKE_EXIT:-0}\n')
    fake.chmod(0o755)
    # A stand-in for agent-email, so the test can see the record being asked for.
    rec = tmp_path / ".local" / "bin" / "agent-email"
    rec.write_text('#!/bin/sh\necho "$@" > "$HOME/recorded"\n')
    rec.chmod(0o755)
    (root / "config.json").write_text(json.dumps({
        "grants_dir": str(grants), "agent_domain": "example.com",
        "owner_addresses": ["owner@example.com", "owner@example.org"], "default_account": "fc",
        "owner_accounts": {"fc": None, "side": "owner+agent@example.org"}, "mailboxes": {"chief": {"folder": "/brain"}}}))
    (root / "machine.json").write_text(json.dumps({"name": "m5", "gws_bin": str(fake)}))
    for account in ("chief", "fc", "side", "growth-lead"):
        (grants / f"gws-{account}-credentials.json").write_text("{}")
    for name in ("gws", "gws-chief", "gws-fc", "gws-side", "gws-growth-lead", "gws-nobody"):
        (bin_dir / name).symlink_to(SCRIPT)
    return tmp_path


def run(world, name, *args, **env):
    full = {"HOME": str(world), "PATH": os.environ["PATH"], "AGENT_EMAIL_HOME": str(world / ".agent-email"), **env}
    return subprocess.run([PYTHON, str(world / "bin" / name), *args], env=full, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL)


def called(world):
    return (world / "called").read_text().strip()


def wait_for_record(world):
    for _ in range(25):
        if (world / "recorded").exists():
            return (world / "recorded").read_text()
        time.sleep(0.02)
    return None


def test_the_called_name_picks_the_grant(world):
    run(world, "gws-growth-lead", "drive", "files", "list")
    env = (world / "env").read_text()
    assert "gws-growth-lead-credentials.json" in env and "KEYRING_BACKEND=file" in env


def test_an_account_with_no_grant_refuses(world):
    r = run(world, "gws-nobody", "drive", "files", "list")
    assert r.returncode == 78 and "no saved grant" in r.stderr and not (world / "called").exists()


def test_bare_gws_is_the_owner_and_follows_the_profile(world):
    run(world, "gws", "drive", "files", "list")
    assert "gws-fc-credentials" in (world / "env").read_text()
    run(world, "gws", "drive", "files", "list", GWS_PROFILE="side")
    assert "gws-side-credentials" in (world / "env").read_text()
    assert run(world, "gws", "drive", GWS_PROFILE="nope").returncode == 78


def test_login_is_refused(world):
    assert run(world, "gws-chief", "auth", "login").returncode == 78


def test_a_non_send_is_left_alone_and_records_nothing(world):
    r = run(world, "gws-chief", "gmail", "users", "messages", "list", CLAUDE_CODE_SESSION_ID="s1", GIT_AUTHOR_NAME="Tech lead (agent)")
    assert called(world) == "gmail users messages list" and r.returncode == 0
    assert wait_for_record(world) is None


@pytest.mark.parametrize("args", [
    ("+send", "--to", "owner@example.com"),
    ("+reply-all", "--message-id", "prior", "--remove", "chief@example.com"),
])
def test_a_send_keeps_stdout_and_exit_code_and_saves_a_record(world, args):
    r = run(world, "gws-chief", "gmail", *args)
    assert json.loads(r.stdout)["id"] == "m1" and r.returncode == 0
    assert f"--account chief --kind {args[0]}" in wait_for_record(world)


def test_a_failed_send_keeps_its_exit_code_and_records_nothing(world):
    r = run(world, "gws-chief", "gmail", "+send", "--to", "x@y.z", FAKE_EXIT="3")
    assert r.returncode == 3 and wait_for_record(world) is None


def test_a_broken_recorder_never_fails_the_send(world):
    (world / ".local" / "bin" / "agent-email").unlink()
    assert run(world, "gws-chief", "gmail", "+send", "--to", "x@y.z").returncode == 0


@pytest.mark.parametrize("args", [("gmail", "+send", "--to", "a@b.c", "--dry-run"), ("gmail", "+send", "--to", "a@b.c", "--draft")])
def test_nothing_is_recorded_for_a_draft_or_dry_run(world, args):
    run(world, "gws-chief", *args)
    assert wait_for_record(world) is None


def test_raw_sends_are_recorded(world):
    run(world, "gws-chief", "gmail", "users", "messages", "send", "--json", "{}")
    assert "users messages send" in wait_for_record(world)


def session(**extra):
    return {"CLAUDE_CODE_SESSION_ID": "s1", "GIT_AUTHOR_NAME": "Tech lead (agent)", **extra}


def test_an_agent_mailbox_gets_the_agents_name(world):
    run(world, "gws-chief", "gmail", "+send", "--to", "owner@example.com", **session())
    assert called(world).endswith("--from Tech lead (agent) <chief@example.com>")


def test_an_agent_mailbox_with_an_address_of_its_own_uses_it(world):
    cfg = world / ".agent-email" / "config.json"
    s = json.loads(cfg.read_text())
    s["mailboxes"]["money"] = {"address": "ledger@example.com"}
    cfg.write_text(json.dumps(s))
    (world / "grants" / "gws-money-credentials.json").write_text("{}")
    (world / "bin" / "gws-money").symlink_to(SCRIPT)
    run(world, "gws-money", "gmail", "+send", "--to", "owner@example.com", **session())
    assert called(world).endswith("--from Tech lead (agent) <ledger@example.com>")


def test_a_generic_name_leaves_the_mailbox_as_it_is(world):
    run(world, "gws-chief", "gmail", "+send", "--to", "owner@example.com", **session(GIT_AUTHOR_NAME="Claude (agent)"))
    assert "--from" not in called(world)


def test_outside_a_session_nothing_is_added(world):
    run(world, "gws-chief", "gmail", "+send", "--to", "owner@example.com", GIT_AUTHOR_NAME="Tech lead (agent)")
    assert "--from" not in called(world)


def test_an_explicit_from_is_kept(world):
    run(world, "gws-chief", "gmail", "+send", "--to", "a@b.c", "--from", "x@y.z", **session())
    assert called(world).count("--from") == 1 and "x@y.z" in called(world)


def test_an_owner_account_allows_mail_only_to_the_owner_without_from(world):
    r = run(world, "gws-fc", "gmail", "+send", "--to", "owner@example.com", **session())
    assert r.returncode == 0 and called(world) == "gmail +send --to owner@example.com"


def test_an_owner_account_with_an_agent_address_uses_it_only_for_mail_to_the_owner(world):
    r = run(world, "gws-side", "gmail", "+send", "--to", "merchant@example.org", **session())
    assert r.returncode == 78 and not (world / "called").exists()

    run(world, "gws-side", "gmail", "+send", "--to", "owner@example.org", **session())
    assert "owner+agent@example.org" in called(world)

    r = run(world, "gws-side", "gmail", "+send", "--to", "merchant@example.org", "--from", "owner@example.org",
            **session())
    assert r.returncode == 0 and called(world) == "gmail +send --to merchant@example.org --from owner@example.org"


@pytest.mark.parametrize("args", [
    ("+reply", "--message-id", "m1", "--body", "hi"),
    ("+reply", "--message-id", "m1", "--body", "hi", "--dry-run"),
    ("+send", "--to", "ext@example.com", "--draft"),
])
def test_an_agent_using_an_owner_account_must_explicitly_pass_from(world, args):
    r = run(world, "gws-fc", "gmail", *args, **session())
    assert r.returncode == 78 and not (world / "called").exists()
    assert ("gws-fc: pass --from <address> explicitly when sending from an owner account. "
            "Use the exact From address on the approved card.") in r.stderr.splitlines()


def test_an_owner_account_keeps_explicit_from_on_a_reply_dry_run(world):
    r = run(world, "gws-fc", "gmail", "+reply", "--message-id", "m1", "--from", "owner@example.com", "--dry-run",
            **session())
    assert r.returncode == 0
    assert called(world) == "gmail +reply --message-id m1 --from owner@example.com --dry-run"


def test_bare_gws_shows_the_configured_default_alias_in_the_from_error(world):
    cfg = world / ".agent-email" / "config.json"
    s = json.loads(cfg.read_text())
    s["owner_default_from"] = {"fc": "alias@example.com"}
    cfg.write_text(json.dumps(s))
    r = run(world, "gws", "gmail", "+send", "--to", "ext@example.com", CODEX_THREAD_ID="s1")
    assert r.returncode == 78 and not (world / "called").exists()
    assert "(without --from, Gmail sends from its default alias alias@example.com)" in r.stderr


def test_an_owner_account_allows_external_mail_without_from_outside_an_agent_session(world):
    r = run(world, "gws-fc", "gmail", "+send", "--to", "ext@example.com")
    assert r.returncode == 0 and called(world) == "gmail +send --to ext@example.com"


def test_an_agents_own_login_refuses_gmail_and_keeps_everything_else(world):
    done = run(world, "gws-growth-lead", "gmail", "+send", "--to", "owner@example.com")
    assert done.returncode == 78 and "agent-email send" in done.stderr and not (world / "called").exists()
    run(world, "gws-growth-lead", "drive", "files", "list")
    assert called(world) == "drive files list"


def test_antigravity_session_gets_the_agents_name_unless_generic(world):
    run(world, "gws-chief", "gmail", "+send", "--to", "owner@example.com",
        ANTIGRAVITY_CONVERSATION_ID="conv-1", GIT_AUTHOR_NAME="Tech lead (agent)")
    assert called(world).endswith("--from Tech lead (agent) <chief@example.com>")
    run(world, "gws-chief", "gmail", "+send", "--to", "owner@example.com",
        ANTIGRAVITY_CONVERSATION_ID="conv-1", GIT_AUTHOR_NAME="Antigravity (agent)")
    assert "--from" not in called(world)


def test_subworkspace_uses_own_grants_config_dir_root_machine_and_forwards_env(world):
    cj = world / ".agent-email" / "cratejoy"
    cj_grants = world / "grants-cj"
    agentspace = world / "workspace" / "agentspace" / "pods" / "exec" / "lead"
    for d in (cj, cj_grants, agentspace):
        d.mkdir(parents=True)
    (cj_grants / "gws-chief-credentials.json").write_text("{}")
    (cj / "config.json").write_text(json.dumps({
        "grants_dir": str(cj_grants),
        "domain": "cratejoy.com",
        "owner_addresses": ["owner@cratejoy.com"],
        "default_account": "cj-owner",
        "owner_accounts": {"cj-owner": "owner+agent@cratejoy.com"},
        "workspaces": [str(world / "workspace" / "agentspace")],
        "mailboxes": {"chief": {"address": "chief@cratejoy.com", "folder": str(world / "workspace" / "agentspace")}},
    }))
    # Capture AGENT_EMAIL_HOME passed to `agent-email record`.
    rec = world / ".local" / "bin" / "agent-email"
    rec.write_text('#!/bin/sh\necho "$AGENT_EMAIL_HOME|$@" > "$HOME/recorded"\n')
    rec.chmod(0o755)

    # 1. Auto-selected from cwd inside agentspace when AGENT_EMAIL_HOME is unset.
    env_unset = {"HOME": str(world), "PATH": os.environ["PATH"]}
    r = subprocess.run([PYTHON, str(world / "bin" / "gws-chief"), "gmail", "+send", "--to", "owner@cratejoy.com"],
                       cwd=str(agentspace), env=env_unset, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stderr
    gws_env = (world / "env").read_text()
    assert f"GOOGLE_WORKSPACE_CLI_CREDENTIALS_FILE={cj_grants}/gws-chief-credentials.json" in gws_env
    assert f"GOOGLE_WORKSPACE_CLI_CONFIG_DIR={world}/.config/gws-agents/cratejoy/chief" in gws_env
    rec_out = wait_for_record(world)
    assert rec_out is not None and rec_out.startswith(f"{cj}|record --account chief")

    # 2. Explicit AGENT_EMAIL_HOME overrides cwd and still inherits root machine.json.
    (world / "recorded").unlink()
    r2 = run(world, "gws-chief", "drive", "files", "list", AGENT_EMAIL_HOME=str(cj))
    assert r2.returncode == 0, r2.stderr
    gws_env2 = (world / "env").read_text()
    assert f"GOOGLE_WORKSPACE_CLI_CREDENTIALS_FILE={cj_grants}/gws-chief-credentials.json" in gws_env2
    assert f"GOOGLE_WORKSPACE_CLI_CONFIG_DIR={world}/.config/gws-agents/cratejoy/chief" in gws_env2
