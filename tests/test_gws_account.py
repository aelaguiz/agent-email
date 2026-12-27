"""The real script, run with a fake gws, under the oldest Python it has to support."""
import json
import os
import shutil
import subprocess
import time
from datetime import datetime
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
    # Pod Base's answer: M-1983 is in every role.
    pd = tmp_path / ".local" / "bin" / "pd"
    pd.write_text('#!/bin/sh\necho \'{"holder":{"id":"M-1983"}}\'\n')
    pd.chmod(0o755)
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


def run(world, name, *args, text=True, **env):
    full = {"HOME": str(world), "PATH": f"{world}/.local/bin:" + os.environ["PATH"], "AGENT_EMAIL_HOME": str(world / ".agent-email"), **env}
    return subprocess.run([PYTHON, str(world / "bin" / name), *args], env=full, capture_output=True, text=text,
                          stdin=subprocess.DEVNULL)


def called(world):
    return (world / "called").read_text().strip()


def wait_for_record(world, path="recorded"):
    for _ in range(25):
        if (world / path).exists():
            record = (world / path).read_text()
            if record:
                return record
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


POD = dict(PD_GWS_WORKSPACE="example", PD_OWNER_SEAT="growth-lead")


def assignments(world, **overrides):
    data = dict(workspace="example", default="chief", roles={"growth-lead": "growth-lead"})
    (world / ".agent-email" / "gws-documents.json").write_text(json.dumps({**data, **overrides}))


@pytest.mark.parametrize("service", ["sheets", "slides", "docs"])
def test_pod_documents_use_the_saved_grant_without_a_shortcut(world, service):
    assignments(world)
    (world / "bin" / "gws-growth-lead").unlink()
    p = run(world, "gws", service, "get", **POD, GWS_PROFILE="side", GOOGLE_WORKSPACE_CLI_TOKEN="stale",
            GOOGLE_WORKSPACE_CLI_CREDENTIALS_FILE="old", GOOGLE_APPLICATION_CREDENTIALS="old")
    assert p.returncode == 0, p.stderr
    actual = (world / "env").read_text()
    assert f"GOOGLE_WORKSPACE_CLI_CREDENTIALS_FILE={world}/grants/gws-growth-lead-credentials.json" in actual
    assert f"GOOGLE_WORKSPACE_CLI_CONFIG_DIR={world}/.config/gws-agents/growth-lead" in actual
    assert "GOOGLE_WORKSPACE_CLI_TOKEN=" not in actual and "GWS_PROFILE=" not in actual
    assert ".adc-fallback-disabled" in actual and "GOOGLE_APPLICATION_CREDENTIALS=old" not in actual


@pytest.mark.parametrize("role,expected", [("growth-lead", "growth-lead"), ("pod-1127-review", "chief")])
def test_documents_use_the_roles_login_or_the_companys_shared_one(world, role, expected):
    assignments(world)
    p = run(world, "gws", "--pod-documents", **{**POD, "PD_OWNER_SEAT": role, "PD_OWNER_MEMBER": "M-1983"})
    assert json.loads(p.stdout) == dict(workspace="example", role=role, account=expected)
    assert not (world / "called").exists()


def test_a_former_holder_uses_the_shared_login_and_cannot_send_from_the_roles_mailbox(world):
    assignments(world)
    settings = json.loads((world / ".agent-email" / "config.json").read_text())
    settings["mailboxes"]["growth-lead"] = {"role": "growth-lead"}
    (world / ".agent-email" / "config.json").write_text(json.dumps(settings))
    send = ("gmail", "+send", "--to", "a@b.c")
    for member, login, code in (("M-1983", "growth-lead", 0), ("M-7", "chief", 78)):
        env = session(**POD, PD_OWNER_MEMBER=member)
        assert json.loads(run(world, "gws", "--pod-documents", **env).stdout)["account"] == login
        assert run(world, "gws-growth-lead", *send, **env).returncode == code


def test_an_unreachable_pod_base_leaves_the_last_answer_standing(world):
    assignments(world)
    settings = json.loads((world / ".agent-email" / "config.json").read_text())
    settings["mailboxes"]["growth-lead"] = {"role": "growth-lead"}
    (world / ".agent-email" / "config.json").write_text(json.dumps(settings))
    pd, up = world / ".local" / "bin" / "pd", (world / ".local" / "bin" / "pd").read_text()

    def works(member):
        env = session(**POD, PD_OWNER_MEMBER=member)
        login = json.loads(run(world, "gws", "--pod-documents", **env).stdout)["account"]
        sent = run(world, "gws-growth-lead", "gmail", "+send", "--to", "a@b.c", **env).returncode
        assert (login, sent) in (("growth-lead", 0), ("chief", 78))
        return sent == 0

    down = "#!/bin/sh\necho \"pd: the record at https://pods.example didn't answer: refused\" >&2\nexit 2\n"
    pd.write_text(down)
    assert not works("M-1983")          # nothing was ever answered here
    pd.write_text(up)
    assert works("M-1983")
    pd.write_text(down)
    assert works("M-1983") and not works("M-7")
    pd.write_text("#!/bin/sh\necho 'growth-lead is not a role.' >&2\nexit 2\n")
    assert not works("M-1983")          # it answered, and refused
    pd.write_text("#!/bin/sh\necho '{\"holder\":{\"id\":\"M-7\"}}'\n")
    assert not works("M-1983")
    pd.write_text(down)
    assert works("M-7") and not works("M-1983")


@pytest.mark.parametrize("legacy", [
    {"PD_OWNER_SEAT": "growth-lead", "PD_OWNER_POD": "growth"},
    {"POD_INTERACTIVE_DEFAULT_SEAT": "growth-lead"},
    {"POD_INTERACTIVE_AS": "growth-lead", "PD_OWNER_SEAT": "growth-special"},
])
def test_a_role_keeps_its_login_inside_another_checkout(world, legacy):
    assignments(world)
    other = world / ".agent-email" / "other"
    other.mkdir()
    (other / "config.json").write_text(json.dumps({"repo_root": str(world / "another-repo")}))
    (world / "another-repo").mkdir()
    p = subprocess.run([PYTHON, str(world / "bin" / "gws"), "docs"], cwd=world / "another-repo",
                       env={"HOME": str(world), "PATH": os.environ["PATH"], **legacy}, capture_output=True)
    assert p.returncode == 0, p.stderr
    assert "gws-growth-lead-credentials.json" in (world / "env").read_text()


@pytest.mark.parametrize("env,map_changes", [
    (POD, None),
    (POD, {"workspace": "other"}),
    (POD, {"roles": {"growth-lead": "fc"}}),
    (POD, {"roles": {"growth-lead": "not-installed"}}),
    (POD, {"roles": {"growth-lead": "../prohibited"}}),
])
def test_a_broken_document_map_never_calls_google(world, env, map_changes):
    if map_changes is not None:
        assignments(world, **map_changes)
    p = run(world, "gws", "sheets", "spreadsheets", "batchUpdate", "--json", "UNIQUE_TEST_BODY_SHOULD_NEVER_LOG", **env)
    assert p.returncode == 78 and not (world / "called").exists()
    assert p.stderr and "UNIQUE_TEST_BODY_SHOULD_NEVER_LOG" not in p.stderr


def test_pod_does_not_change_other_routes_or_the_personal_default(world):
    assignments(world)
    for name, service, account, env in [
        ("gws", "gmail", "side", POD), ("gws", "calendar", "side", POD),
        ("gws", "docs", "side", {}), ("gws-chief", "docs", "chief", POD),
        ("gws-chief", "drive", "chief", POD), ("gws", "admin", "side", POD),
    ]:
        assert run(world, name, service, GWS_PROFILE="side", **env).returncode == 0
        assert f"gws-{account}-credentials.json" in (world / "env").read_text()
    assert run(world, "gws", "gmail", "+send", "--to", "x@example.net", **session(**POD)).returncode == 78


def test_google_failure_returns_without_trying_another_account(world):
    assignments(world)
    fake = world / "bin" / "real-gws"
    fake.write_text('#!/bin/sh\necho "$GOOGLE_WORKSPACE_CLI_CREDENTIALS_FILE" >> "$HOME/called"\n'
                    'echo "access denied" >&2\nexit 4\n')
    p = run(world, "gws", "docs", "documents", "get", **POD)
    assert p.returncode == 4 and p.stderr == "access denied\n"
    assert called(world) == str(world / "grants" / "gws-growth-lead-credentials.json")


RETRY_LOG = ".agent-email/logs/gws-owner-retry.log"


def google_results(world, seat_stdout, seat_exit, owner_stdout=b'{"result":"owner"}\n', owner_exit=0):
    assignments(world)
    (world / "seat-stdout").write_bytes(seat_stdout)
    (world / "owner-stdout").write_bytes(owner_stdout)
    (world / "bin" / "real-gws").write_text(
        '#!/bin/sh\nprintf "%s\\n" "$GOOGLE_WORKSPACE_CLI_CREDENTIALS_FILE" >> "$HOME/called"\n'
        'case "$GOOGLE_WORKSPACE_CLI_CREDENTIALS_FILE" in\n'
        f'    */gws-fc-credentials.json) cat "$HOME/owner-stdout"; exit {owner_exit};;\n'
        f'    *) cat "$HOME/seat-stdout"; exit {seat_exit};;\n'
        'esac\n')


def assert_google_calls(world, *accounts):
    assert called(world).splitlines() == [str(world / "grants" / f"gws-{account}-credentials.json")
                                          for account in accounts]


def test_pod_document_success_keeps_the_seat_output_byte_for_byte(world):
    stdout = b'{"result":"seat"}\r\n\x00\xff'
    google_results(world, stdout, 0)
    result = run(world, "gws", "sheets", "spreadsheets", "get", text=False, **POD)
    assert result.returncode == 0 and result.stdout == stdout and result.stderr == b""
    assert_google_calls(world, "growth-lead")


@pytest.mark.parametrize("args,code", [
    (("sheets", "spreadsheets", "get"), 403),
    (("drive", "files", "get"), 404),
    (("docs", "documents", "get"), 401),
])
def test_pod_document_refusal_retries_with_the_default_owner_grant(world, args, code):
    google_results(world, json.dumps({"error": {"code": code}}).encode(), 4)
    result = run(world, "gws", *args, "--params", '{"id":"private-document"}', GWS_PROFILE="side", **POD)
    assert result.returncode == 0 and result.stdout == '{"result":"owner"}\n'
    assert result.stderr == f"gws: growth-lead was refused ({code}); ran as fc.\n"
    assert_google_calls(world, "growth-lead", "fc")
    record = wait_for_record(world, RETRY_LOG)
    assert record is not None
    stamp, *fields = record.strip().split("\t")
    assert datetime.fromisoformat(stamp).utcoffset() is not None
    assert fields == ["growth-lead", "growth-lead", " ".join(args), str(code)]


def test_pod_document_write_refused_by_the_seat_runs_once_per_account(world):
    google_results(world, b'{"error":{"code":403}}\n', 4)
    result = run(world, "gws", "sheets", "spreadsheets", "batchUpdate", "--json", '{"requests":[]}', **POD)
    assert result.returncode == 0 and result.stdout == '{"result":"owner"}\n'
    assert_google_calls(world, "growth-lead", "fc")


@pytest.mark.parametrize("code", [500, 429])
def test_other_google_errors_return_the_seat_failure(world, code):
    stdout = json.dumps({"error": {"code": code}}).encode() + b"\r\n"
    google_results(world, stdout, 4)
    result = run(world, "gws", "sheets", "spreadsheets", "get", text=False, **POD)
    assert result.returncode == 4 and result.stdout == stdout and result.stderr == b""
    assert_google_calls(world, "growth-lead")


def test_both_accounts_refused_returns_both_outputs_and_the_seat_status(world):
    seat = b'{"error":{"code":403,"message":"seat refused"}}\n'
    owner = b'{"error":{"code":404,"message":"owner refused"}}\n'
    google_results(world, seat, 4, owner, 5)
    result = run(world, "gws", "sheets", "spreadsheets", "get", text=False, **POD)
    assert result.returncode == 4 and result.stdout == seat + owner
    assert result.stderr == b"gws: growth-lead and fc were both refused.\n"
    assert_google_calls(world, "growth-lead", "fc")


@pytest.mark.parametrize("owner_files", [[{"id": "owner-file"}], []])
def test_empty_drive_search_uses_the_owner_output_only_if_it_has_files(world, owner_files):
    seat = b'{"files":[],"kind":"drive#fileList"}\n'
    owner = json.dumps({"files": owner_files}).encode() + b"\n"
    google_results(world, seat, 0, owner)
    result = run(world, "gws", "drive", "files", "list", text=False, **POD)
    assert result.returncode == 0 and result.stdout == (owner if owner_files else seat)
    assert result.stderr == (b"gws: growth-lead found nothing; searched as fc.\n" if owner_files else b"")
    assert_google_calls(world, "growth-lead", "fc")


@pytest.mark.parametrize("name,account,env", [("gws-chief", "chief", POD), ("gws", "side", {"GWS_PROFILE": "side"})])
def test_named_and_non_pod_google_commands_do_not_retry(world, name, account, env):
    stdout = b'{"error":{"code":403}}\n'
    google_results(world, stdout, 4)
    result = run(world, name, "sheets", "spreadsheets", "get", text=False, **env)
    assert result.returncode == 4 and result.stdout == stdout and result.stderr == b""
    assert_google_calls(world, account)


def test_unwritable_owner_retry_log_does_not_change_the_result(world):
    google_results(world, b'{"error":{"code":403}}\n', 4)
    # A directory at the log file path makes the append fail even when tests run as root.
    (world / RETRY_LOG).mkdir(parents=True)
    result = run(world, "gws", "sheets", "spreadsheets", "get", **POD)
    assert result.returncode == 0 and result.stdout == '{"result":"owner"}\n'
    assert result.stderr == "gws: growth-lead was refused (403); ran as fc.\n"
    assert_google_calls(world, "growth-lead", "fc")


def test_secondary_workspace_keeps_its_existing_route_until_configured(world, monkeypatch):
    assignments(world)
    other = world / ".agent-email" / "other"
    other.mkdir()
    repo = world / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    (other / "config.json").write_text(json.dumps({
        "repo_root": str(repo), "default_account": "side", "owner_accounts": {"side": None},
        "grants_dir": str(world / "grants")}))
    env = dict(POD_INTERACTIVE_AS="growth-lead", POD_WORKSPACE_ROOT=str(repo), AGENT_EMAIL_HOME="")
    assert run(world, "gws", "sheets", **env).returncode == 0
    assert "gws-side-credentials.json" in (world / "env").read_text()
    (other / "gws-documents.json").write_text(json.dumps({
        "workspace": "other", "default": "chief", "roles": {}}))
    p = run(world, "gws", "--pod-documents", **env)
    assert json.loads(p.stdout)["account"] == "chief"


def test_pod_drive_helper_passes_arguments_through_unchanged(world):
    assignments(world)
    for args in (("about", "get"), ("files", "list"), ("files", "list", "--params", '{"q":"trashed=false"}'),
                 ("files", "copy", "--params", '{"fileId":"source"}'), ("+upload", "draft.pdf")):
        assert run(world, "gws", "drive", *args, **POD).returncode == 0
        assert called(world) == "drive " + " ".join(args)
        assert "gws-growth-lead-credentials.json" in (world / "env").read_text()


def test_interactive_settings_serve_only_as_an_identity_hint(world):
    assignments(world)
    env = dict(PD_GWS_HOME="example/growth-lead")
    assert json.loads(run(world, "gws", "--pod-documents", **env).stdout)["account"] == "growth-lead"
    assert json.loads(run(world, "gws", "--pod-documents", POD_INTERACTIVE_AS="growth-special",
                          **env).stdout)["account"] == "chief"


def test_document_check_requires_the_cli(world):
    assignments(world)
    (world / "bin" / "real-gws").unlink()
    assert run(world, "gws", "--pod-documents", **POD).returncode == 78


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


def test_seat_outside_its_folders_uses_the_workspace_of_its_pod_base_site(world):
    other, grants = world / ".agent-email" / "other", world / "other-grants"
    other.mkdir()
    grants.mkdir()
    (grants / "gws-side-credentials.json").write_text("{}")
    (other / "config.json").write_text(json.dumps({
        "workspaces": [str(world / "repo")], "default_account": "side", "owner_accounts": {"side": None},
        "grants_dir": str(grants), "pod_dashboard_url": "https://pods.other.test"}))
    (world / "elsewhere").mkdir()
    for site, expected in (("https://pods.other.test", grants), ("https://pods.main.test", world / "grants")):
        p = subprocess.run([PYTHON, str(world / "bin" / "gws-side"), "drive", "files", "list"], cwd=world / "elsewhere",
                           env={"HOME": str(world), "PATH": os.environ["PATH"], "POD_DASHBOARD_URL": site},
                           capture_output=True, text=True, stdin=subprocess.DEVNULL)
        assert p.returncode == 0, p.stderr
        assert str(expected / "gws-side-credentials.json") in (world / "env").read_text()


def closed(world, seconds):
    folder = world / ".agent-email" / "google-waits"
    folder.mkdir(exist_ok=True)
    (folder / "chief.json").write_text(json.dumps({"until": time.time() + seconds}))


@pytest.mark.parametrize("command", [("users", "messages", "list"), ("+send", "--to", "a@b.c")])
def test_a_mailbox_google_closed_is_not_asked_until_its_time(world, command):
    closed(world, 900)
    p = run(world, "gws-chief", "gmail", *command)
    assert p.returncode == 75 and "Google is limiting this mailbox" in p.stderr and not (world / "called").exists()
    assert run(world, "gws-chief", "drive", "files", "list").returncode == 0      # only mail waits
    closed(world, -1)
    assert run(world, "gws-chief", "gmail", *command).returncode == 0
    assert called(world).startswith("gmail")


@pytest.mark.parametrize("command", [("users", "messages", "list"), ("+send", "--to", "a@b.c")])
def test_a_refusal_is_passed_on_as_it_came_and_the_wait_is_kept(world, command):
    (world / "bin" / "real-gws").write_text(
        '#!/bin/sh\necho \'{"error":{"code":429}}\'\n'
        'echo "error[api]: User-rate limit exceeded.  Retry after 2026-12-27T00:13:43.381Z" >&2\nexit 1\n')
    p = run(world, "gws-chief", "gmail", *command)
    assert p.returncode == 1 and '"code":429' in p.stdout and "Retry after" in p.stderr
    assert wait_for_record(world).split() == ["hold", "chief", "1798330424.0"]
