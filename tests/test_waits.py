"""A mailbox Google has closed is left alone until the time Google gave, whichever program was refused."""
import io
import json
import time
import urllib.error
from datetime import datetime, timezone

import pytest

from agent_email import cli, config, google, listener, waits

BODY = ('{\n  "error": {\n    "code": 429,\n    "message": "User-rate limit exceeded.  Retry after %s%s",\n'
        '    "errors": [\n      {"reason": "rateLimitExceeded"}]}}')


def stamp(seconds):
    return datetime.fromtimestamp(time.time() + seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.381Z")


@pytest.fixture
def gmail(home, monkeypatch):
    """Google, refusing while `refusal` is set, and counting what it is asked."""
    class Gmail:
        asked, refusal, told = 0, None, []
    g = Gmail()
    g.told = []

    def urlopen(req, timeout):
        g.asked += 1
        if g.refusal:
            raise urllib.error.HTTPError(req.full_url, 429, "", {}, io.BytesIO(g.refusal.encode()))
        return io.BytesIO(b'{"emailAddress": "chief@example.com", "messages": []}')
    monkeypatch.setattr(google.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(google.Account, "token", lambda self: "t")
    monkeypatch.setattr(waits, "tell_others", lambda account, end: g.told.append((account, end)))
    return g


def test_one_refusal_and_nothing_asks_again_until_the_time_google_gave(gmail, monkeypatch):
    gmail.refusal = BODY % (stamp(900), "")
    with pytest.raises(google.GmailLimited):
        google.Account("chief").search("x")
    assert gmail.asked == 1 and [a for a, _ in gmail.told] == ["chief"]
    gmail.refusal = None
    for _ in range(3):      # a new Account each time, as after a restart
        with pytest.raises(google.GmailLimited):
            google.Account("chief").profile()
    assert gmail.asked == 1
    google.Account("side").profile()        # another mailbox is not affected
    assert gmail.asked == 2
    later = time.time() + 902
    monkeypatch.setattr(waits.time, "time", lambda: later)
    assert google.Account("chief").profile()["emailAddress"] == "chief@example.com"


def test_a_limit_on_sending_leaves_reading_alone(gmail):
    gmail.refusal = BODY % (stamp(900), " (Mail sending)")
    with pytest.raises(google.GmailError):
        google.Account("chief").call("POST", "messages/send", body={})
    gmail.refusal = None
    google.Account("chief").profile()


def test_the_later_of_two_refusals_counts_and_a_broken_file_stops_nothing(home):
    end = time.time() + 900
    waits.hold("chief", end)
    waits.hold("chief", end - 60)
    assert waits.until("chief") == end
    waits.path("chief").write_text("{")
    assert waits.until("chief") is None


def test_the_listener_asks_a_closed_mailbox_once_and_keeps_reading_the_others(gmail, monkeypatch, caplog):
    (config.ROOT / "machine.json").write_text(json.dumps({"name": "m5", "gws_bin": "/bin/true"}))
    gmail.refusal = BODY % (stamp(900), "")
    monkeypatch.setattr(listener.Listener, "check_logins", lambda self: None)
    first = listener.Listener()
    first.boxes = [b for b in first.boxes if b["account"] == "chief"]
    monkeypatch.setattr(listener.identity, "mailboxes", lambda s=None, boxes=first.boxes: boxes)
    first.sweep()
    first.sweep()
    listener.Listener().sweep()     # restarted
    assert gmail.asked == 1
    assert sum("Google is limiting chief" in r.message for r in caplog.records) == 2      # once by each listener


def test_doctor_says_google_is_limiting_us_and_not_that_a_login_failed(gmail, monkeypatch, capsys):
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **kw: type("Done", (), {"returncode": 0}))
    waits.hold("chief", time.time() + 900)
    with pytest.raises(SystemExit):
        cli.cmd_doctor(None)
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert last.startswith("PROBLEM: Google is limiting chief's mailbox") and "logins failing" not in last
    assert ": 429 " in last      # how Pod Base's own check tells a limit from a failed login


def test_the_machine_that_was_refused_tells_the_others_and_they_do_not_pass_it_on(home, monkeypatch):
    settings = json.loads(config.CONFIG.read_text())
    config.CONFIG.write_text(json.dumps({**settings, "machines": {"m5": "me@m5", "server": "me@server"}}))
    ran = []
    monkeypatch.setattr(cli.subprocess, "run", lambda command, **kw: ran.append(command))
    end = time.time() + 900
    cli.main(["hold", "chief", str(end)])
    assert waits.until("chief") == end
    assert [c[-2] for c in ran] == ["me@server"] and ran[0][-1].endswith(f"hold --here chief {end}")
    cli.main(["hold", "--here", "chief", str(end)])
    assert len(ran) == 1
