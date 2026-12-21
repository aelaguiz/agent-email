import io
import json
import os
from types import SimpleNamespace

import pytest

import samples as s
from agent_email import cli, config, deliver, identity, listener, records
from approvals import router, transcripts
from test_listener import FakeAccount, make, reply, sent


@pytest.fixture
def standing_seat(home, monkeypatch):
    monkeypatch.setattr(deliver, "_use_our_settings", lambda: None)
    folder = home / "standing/finance"
    folder.mkdir(parents=True)
    (home / "finance-link").symlink_to(folder)
    cfg = json.loads(config.CONFIG.read_text())
    cfg["machines"] = {"studio": "example@studio"}
    cfg["mailboxes"]["money"] = {
        "address": "ledger@example.com", "agent_id": "cfo-specialist",
        "folder": str(home / "brain/specialists/cfo"),
        "inbound_seat": {"agent_id": "finance-lead", "folder": str(home / "finance-link"), "machine": "studio",
                         "aliases": ["cfo-specialist"]},
    }
    config.CONFIG.write_text(json.dumps(cfg))
    return home, os.path.realpath(folder)


def addressed(to, delivered, original=None):
    base = [h for h in s.DEFAULT_SENDER if h["name"].lower() not in ("to", "delivered-to")]
    headers = base + s.h(To=to, Delivered_To=delivered)
    return headers + s.h(X_Gm_Original_To=original) if original else headers


def watch(home, machine, shared, dedicated):
    l = make(home, machine)
    l.accounts.update(chief=shared, money=dedicated, side=FakeAccount())
    l.next_login_check = float("inf")
    return l


def test_inbound_seat_routes_and_waits_across_listener_restart(standing_seat, monkeypatch):
    home, folder = standing_seat
    shared, dedicated = FakeAccount(), FakeAccount()
    ledger, chief = "ledger@example.com", "chief@example.com"
    dedicated.put("direct", addressed(ledger, ledger), ["INBOX"])
    dedicated.put("unmatched", reply("external@x", base=addressed(ledger, ledger)), ["INBOX"])
    shared.put("alias", addressed("owner@example.org", chief, ledger), ["INBOX"])
    shared.put("plus", addressed(chief, "chief+cfo-specialist@example.com"), ["INBOX"])
    shared.put("old-address", addressed("cfo-specialist@example.com", chief), ["INBOX"])
    monkeypatch.setattr(transcripts, "live_sessions", lambda runtime: [(10, "retired", str(home / "brain/specialists/cfo"))]
                        if runtime == "codex" else [])
    watch(home, "m5", shared, dedicated).sweep()
    assert not list(records.all_inbound())

    calls = []
    monkeypatch.setattr(deliver, "start_session", lambda *a: pytest.fail("started another session"))
    monkeypatch.setattr(deliver, "ensure_herdr", lambda *a: pytest.fail("started Herdr"))
    monkeypatch.setattr(router, "find_pane_for_pid", lambda pid: ("existing", "w1:p2") if pid == 22 else None)

    def tell(reach, notice, ref, **kwargs):
        assert kwargs["resume"] is False
        assert (reach["cwd"], reach["session_id"], reach["herdr_pane"]) == (folder, "standing", "w1:p2")
        assert f"agent-email read {ref}" in notice
        calls.append(ref)
        return router.Result("delivered", "mocked")

    monkeypatch.setattr(router, "deliver", tell)
    first = watch(home, "studio", shared, dedicated)
    assert {box["account"] for box in first.watched()} == {"chief", "money"}
    first.sweep()
    expected = {"EM-direct", "EM-unmatched", "EM-alias", "EM-plus", "EM-old-address"}
    assert {item["ref"] for item in records.all_inbound()} == expected
    assert records.load_inbound("EM-unmatched")["kind"] == "unmatched"
    for item in records.all_inbound():
        assert (item["agent_id"], item["folder"], item["inbound_seat_machine"]) == ("finance-lead", folder, "studio")
    first.deliver_one("EM-direct")
    assert not calls and records.load_inbound("EM-direct")["notified_at"] is None
    records.update_inbound("EM-direct", next_try=records.iso())

    def live(runtime):
        return [(22, "standing", str(home / "finance-link"))] if runtime == "codex" else []

    monkeypatch.setattr(transcripts, "live_sessions", live)
    restarted = watch(home, "studio", shared, dedicated)
    restarted.sweep()
    while not restarted.queue.empty():
        restarted.deliver_one(restarted.queue.get_nowait())
    assert set(calls) == expected and len(calls) == len(expected)
    last = watch(home, "studio", shared, dedicated)
    last.sweep()
    assert last.queue.empty()
    assert len(dedicated.added + shared.added) == len(expected)


def test_a_correspondent_thread_keeps_its_original_reach_and_outbound_identity(standing_seat, monkeypatch):
    home, _ = standing_seat
    shared, dedicated = FakeAccount(), FakeAccount()
    shared.put("sent1", [], [listener.FROM_LABEL + "m5"], rfc="sent@x")
    shared.put("reply1", reply("sent@x", base=addressed("ledger@example.com", "chief@example.com")), ["INBOX"])
    sent("sent1", session="original")
    l = watch(home, "m5", shared, dedicated)
    l.sweep()
    item = records.load_inbound("EM-reply1")
    assert item["kind"] == "reply" and item["reach"]["session_id"] == "original"
    assert "inbound_seat_machine" not in item
    monkeypatch.setattr(deliver, "tell_session", lambda item, notice: router.Result("delivered", item["reach"]["session_id"]))
    l.deliver_one("EM-reply1")
    assert records.load_inbound("EM-reply1")["notified_at"]

    (home / "grants/gws-money-credentials.json").write_text("{}")
    assert identity.mailbox_for("cfo-specialist", str(home / "brain"))[:2] == ("money", "ledger@example.com")
    assert identity.mailbox_for("finance-lead", str(home / "standing/finance"))[:2] == ("chief", "chief@example.com")


@pytest.mark.parametrize("name", ("cfo-specialist", "finance-lead"))
def test_handoff_to_an_absent_standing_seat_keeps_the_source_from_replaying(standing_seat, monkeypatch, name):
    home, folder = standing_seat
    shared, dedicated = FakeAccount(), FakeAccount()
    shared.put("sent2", [], [listener.FROM_LABEL + "m5"], rfc="sent2@x")
    shared.put("reply2", reply("sent2@x"), ["INBOX"])
    sent("sent2")
    watch(home, "m5", shared, dedicated).sweep()
    assert records.load_inbound("EM-reply2")["kind"] == "reply"
    remote_inbound = home / "remote-inbound"

    def ssh(cmd, **kw):
        assert cmd[-2] == "example@studio" and cmd[-1].endswith("adopt")
        with monkeypatch.context() as remote:
            remote.setattr(config, "machine", lambda: {"name": "studio"})
            remote.setattr(config, "INBOUND", remote_inbound)
            remote.setattr(cli.sys, "stdin", io.StringIO(kw["input"]))
            cli.cmd_adopt(None)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(cli.subprocess, "run", ssh)
    cli.cmd_handoff(SimpleNamespace(ref="EM-reply2", agent=name))
    watch(home, "m5", shared, dedicated).sweep()
    assert records.load_inbound("EM-reply2") is None
    monkeypatch.setattr(config, "INBOUND", remote_inbound)
    adopted = records.load_inbound("EM-reply2")
    assert (adopted["agent_id"], adopted["folder"], adopted["inbound_seat_machine"]) == ("finance-lead", folder, "studio")
    assert adopted["kind"] == "handoff" and not adopted["reach"] and not adopted["notified_at"]


def test_home_notices_when_the_assigned_machine_stops(standing_seat, monkeypatch):
    home, _ = standing_seat
    dedicated = FakeAccount()
    address = "ledger@example.com"
    dedicated.put("waiting", addressed(address, address), ["INBOX"], age_minutes=600)
    notes = []
    monkeypatch.setattr(listener, "system_email", lambda item, text: notes.append(text))
    for _ in range(2):
        watch(home, "m5", FakeAccount(), dedicated).sweep()
    assert len(notes) == 1 and "studio" in notes[0]
    assert not list(records.all_inbound())
