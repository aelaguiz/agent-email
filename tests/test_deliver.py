"""Who an email is told to: whoever Pod Base says is in the role, in that agent's own tab."""
from types import SimpleNamespace

import pytest

from agent_email import config, deliver, records, roles
from approvals import router


@pytest.fixture
def told(home, monkeypatch):
    calls = []
    monkeypatch.setattr(deliver, "tell_session", lambda item, notice, resume=True: calls.append((item["reach"], resume))
                        or router.Result("delivered"))
    monkeypatch.setattr(router, "already_delivered", lambda *a, **kw: False)
    monkeypatch.setattr(roles, "reach", lambda member, s=None: ({"member": member, "session_id": f"s-{member}"}, None)
                        if member in calls_here else (None, f"{member} has no session on this machine"))
    return calls


calls_here = {"M-1", "M-2", "M-9"}


def email(**over):
    item = {"ref": "EM-1", "to": None, "reach": None, **over}
    records.save_inbound(item)
    return item


def in_role(monkeypatch, member):
    monkeypatch.setattr(roles, "role", lambda name, s=None: {"address": name, "name": "Growth lead", "member": member})


def test_mail_for_a_role_is_told_to_whoever_is_in_it_and_never_opens_a_session(told):
    assert deliver.deliver(email(to="growth-lead"), "notice").status == "delivered"
    assert told[0][0]["member"] == "M-2" and told[0][1] is False
    assert records.load_inbound("EM-1")["reach"]["role"] == "growth-lead"


def test_a_reply_to_a_roles_email_reaches_the_agent_in_that_role_now(told, monkeypatch):
    in_role(monkeypatch, "M-9")
    deliver.deliver(email(reach={"role": "growth-lead", "member": "M-2", "session_id": "gone"}), "notice")
    assert told[0][0]["session_id"] == "s-M-9"


def test_mail_for_a_vacant_role_waits(told, monkeypatch):
    in_role(monkeypatch, None)
    got = deliver.deliver(email(reach={"role": "growth-lead", "member": "M-2", "session_id": "old"}), "notice")
    assert got.status == "waiting" and "growth-lead" in got.reason and not told


def test_a_reply_to_an_email_no_role_sent_goes_back_to_its_session(told):
    deliver.deliver(email(reach={"role": None, "member": None, "session_id": "s1"}), "notice")
    assert told == [({"role": None, "member": None, "session_id": "s1"}, True)]


def test_mail_follows_an_agent_to_the_machine_it_runs_on(told, home, monkeypatch):
    monkeypatch.setattr(config, "settings", lambda: {"machines": {"m5": "me@m5", "studio": "me@studio"}})
    in_role(monkeypatch, "M-7")
    sent = []

    def ssh(cmd, **kw):
        sent.append(cmd[-1])
        return SimpleNamespace(returncode=0, stdout="yes\n" if "running" in cmd[-1] else "", stderr="")
    monkeypatch.setattr(deliver.subprocess, "run", ssh)
    assert deliver.deliver(email(to="growth-lead"), "notice").status == "moved"
    assert [c.split("agent-email ")[-1] for c in sent] == ["running M-7", "adopt"]
    assert records.load_inbound("EM-1") is None and not told
