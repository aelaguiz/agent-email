import json
from types import SimpleNamespace

import pytest

import samples as s
from agent_email import cli, config, records
from test_listener import box, make, only_item, reply, sent, listener


@pytest.mark.parametrize("case", ["local", "remote", "unknown", "visible", "offline", "matched", "other-role", "direct", "early"])
def test_copies_require_an_exact_recorded_send(home, box, monkeypatch, capsys, case):
    settings = json.loads(config.CONFIG.read_text())
    alias = "archive@example.com"
    settings["mailboxes"]["desk"] = {"role": "cfo", "copy_via": alias}
    settings["machines"] = {"m5": "sender"}
    config.CONFIG.write_text(json.dumps(settings))
    agent = make(home)
    outgoing = s.h(Message_ID="<unique@example.com>", To="support@outside.test")
    agent.fake.put("sent-id", outgoing)
    monkeypatch.setattr(cli, "Account", lambda *a: agent.fake)
    monkeypatch.setattr(cli.identity, "session", lambda: {"session_id": "run", "role": "growth-lead" if case == "other-role" else "cfo"})
    cli.cmd_record(SimpleNamespace(account="fc", kind="users drafts send",
                                   result=json.dumps({"message": {"id": "sent-id", "threadId": "external"}})))
    digest = records.load_sent("fc", "sent-id")["message_id_digest"]
    cli.cmd_recorded_copy(SimpleNamespace(role="cfo", digest=digest))
    verdict = capsys.readouterr().out.strip()
    assert verdict == ("no" if case == "other-role" else "yes")
    if case in ("remote", "offline"):
        agent.me = "other"
        monkeypatch.setattr(records, "recorded_copy", lambda *a: False)
        def remote(args, **kwargs):
            assert args[-1].endswith("recorded-copy cfo " + digest)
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
    if case in ("local", "remote", "early", "direct"):
        assert not list(records.all_inbound()) and not agent.fake.added
        restarted = make(home, "other" if case == "remote" else "m5")
        restarted.accounts[box["account"]] = agent.fake
        restarted.sweep_mailbox(box)
        assert not list(records.all_inbound())
    elif case == "matched":
        assert only_item()["reach"]["session_id"] == "s1"
    else:
        assert only_item()["to"] == ("cfo" if case == "direct" else "chief-of-staff")
