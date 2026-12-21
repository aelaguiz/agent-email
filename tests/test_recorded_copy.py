import json
from types import SimpleNamespace

import pytest

import samples as s
from agent_email import cli, config, records
from test_listener import box, make, only_item, reply, sent, listener


@pytest.mark.parametrize("case", ["local", "remote", "unknown", "different-seat", "visible", "offline", "matched", "job", "other-owner", "direct", "early"])
def test_copies_require_an_exact_recorded_send(home, box, monkeypatch, capsys, case):
    monkeypatch.delenv("PD_OWNER_SEAT", raising=False)
    if case in ("job", "other-owner"):
        monkeypatch.setenv("PD_OWNER_SEAT", "desk" if case == "job" else "elsewhere")
    settings = json.loads(config.CONFIG.read_text())
    folder = str(home / "brain/desk")
    alias = "archive@example.com"
    settings["mailboxes"]["desk"] = {
        "folder": str(home / "brain/old"),
        "inbound_seat": {"folder": folder, "agent_id": "desk", "machine": "m5", "copy_via": alias}}
    settings["machines"] = {"m5": "sender"}
    config.CONFIG.write_text(json.dumps(settings))
    agent = make(home)
    outgoing = s.h(Message_ID="<unique@example.com>", To="support@outside.test")
    agent.fake.put("sent-id", outgoing)
    monkeypatch.setattr(cli, "Account", lambda *a: agent.fake)
    monkeypatch.setattr(cli, "me_here", lambda: {"session_id": "run", "cwd": "/other" if case in ("different-seat", "job") else folder})
    cli.cmd_record(SimpleNamespace(account="fc", kind="users drafts send",
                                   result=json.dumps({"message": {"id": "sent-id", "threadId": "external"}})))
    digest = records.load_sent("fc", "sent-id")["message_id_digest"]
    cli.cmd_recorded_copy(SimpleNamespace(mailbox="desk", digest=digest))
    verdict = capsys.readouterr().out.strip()
    assert verdict == ("no" if case in ("different-seat", "other-owner") else "yes")
    if case in ("remote", "offline"):
        agent.me = "other"
        def remote(args, **kwargs):
            assert args[-1].endswith("recorded-copy desk " + digest)
            if case == "offline":
                raise OSError
            return SimpleNamespace(returncode=0, stdout=verdict)
        monkeypatch.setattr(listener.subprocess, "run", remote)
    if case == "matched":
        sent("original")
        agent.fake.put("original", [], [listener.FROM_LABEL + "m5"], rfc="a@x")
    headers = [h for h in s.DEFAULT_SENDER if h["name"] != "To"]
    headers += s.h(Message_ID="<different@example.com>" if case == "unknown" else "<unique@example.com>",
                   To="support@outside.test", X_Gm_Original_To="other@example.com" if case == "visible" else alias)
    if case == "direct":
        headers = [h for h in headers if h["name"] != "X-Gm-Original-To"]
        box = next(b for b in agent.boxes if b["account"] == "desk")
        agent.accounts["desk"] = agent.fake
    if case == "early":
        record = records.load_sent("fc", "sent-id")
        records.sent_path("fc", "sent-id").unlink()
        agent.fake.put("copy-id", headers, ["INBOX"], age_minutes=0)
        agent.sweep_mailbox(box)
        assert not list(records.all_inbound()) and "copy-id" not in agent.settled
        records.write(records.sent_path("fc", "sent-id"), record)
    agent.fake.put("copy-id", headers if case in ("early", "direct") else reply("a@x", base=headers), ["INBOX"])
    agent.sweep_mailbox(box)
    if case in ("local", "remote", "job", "early", "direct"):
        assert not list(records.all_inbound()) and not agent.fake.added
        restarted = make(home)
        restarted.accounts[box["account"]] = agent.fake
        restarted.sweep_mailbox(box)
        assert not list(records.all_inbound())
    elif case == "matched":
        assert only_item()["reach"]["session_id"] == "s1"
    else:
        assert only_item()["agent_id"] == "chief"
