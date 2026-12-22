import json

from agent_email import config, identity


def test_a_role_with_no_mailbox_sends_from_its_folders(home):
    assert identity.mailbox_for("growth-lead", str(home / "brain"))[:2] == ("chief", "chief@example.com")


def test_a_role_sends_from_the_mailbox_that_names_it(home):
    path = config.ROOT / "config.json"
    s = json.loads(path.read_text())
    s["mailboxes"]["money"] = {"address": "ledger@example.com", "role": "cfo"}
    path.write_text(json.dumps(s))
    (home / "grants" / "gws-money-credentials.json").write_text("{}")
    assert identity.mailbox_for("cfo", str(home / "brain"))[:2] == ("money", "ledger@example.com")
    assert identity.mailbox_for("cfo", str(home / "brain"), member="M-3")[0] == "money"
    assert identity.mailbox_for("cfo", str(home / "brain"), member="M-9")[0] == "chief"
    assert identity.role_for_address("ledger@example.com", s) == "cfo"


def test_the_longest_folder_wins(home):
    assert identity.mailbox_for(None, str(home))[2] == "owner@gmail.com"
    assert identity.mailbox_for(None, str(home / "brain"))[2] == "owner@example.org"


def test_the_owners_own_account_is_never_an_agents_mailbox(home):
    assert identity.mailbox_for("side-lead", str(home / "brain"))[0] == "chief"


def test_an_owner_account_uses_its_agent_address(home):
    (home / "cj").mkdir()
    assert identity.mailbox_for(None, str(home / "cj")) == ("side", "owner+agent@example.net", "owner@example.net")


def test_only_the_configured_mailboxes_are_watched(home):
    boxes = {b["account"]: b for b in identity.mailboxes()}
    assert set(boxes) == {"chief", "side"}
    assert boxes["side"]["own_mailbox"]


def test_an_address_names_its_role(home):
    s = config.settings()
    assert identity.role_for_address("Growth-Lead@example.com", s) == "growth-lead"
    assert identity.role_for_address("chief+cfo@example.com", s) == "cfo"
    assert identity.role_for_address("chief@example.com", s) == "chief-of-staff"
    assert identity.role_for_address("growth-lead@elsewhere.com", s) is None
    assert identity.role_for_address("chief+nobody@example.com", s) is None
