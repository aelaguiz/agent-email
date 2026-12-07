"""Unit tests for fail-closed --from routing check on external sends (I-1360 / PL-1498 M2 Step 2.2)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest import mock

import pytest

from agent_email import cli


def _args(**overrides):
    defaults = {
        "to": None,
        "cc": None,
        "from_address": None,
        "route_topic": None,
        "override_reason": None,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_internal_owner_send_needs_no_explicit_from() -> None:
    s = {"owner_addresses": ["owner@example.com"]}
    res = cli.check_external_from_routing(_args(to="owner@example.com"), s, "owner@example.com")
    assert res is None


def _live_route_payload(
    *,
    external_from: str | None = "partnerships@example.com",
    primary_default: str | None = "partnerships@example.com",
    fallback_default: str | None = "owner@example.com",
    escalated: bool = False,
    query: str = "vendor partnership",
) -> dict:
    return {
        "query": query,
        "lane": "external_correspondence",
        "used_fallback": False,
        "matches": [
            {
                "id": "HR-5",
                "lane": "external_correspondence",
                "title": "External partner correspondence",
                "primary_member": "M-7",
                "primary_name": "Alex",
                "primary_availability": "away" if escalated else "available",
                "primary_profile": {
                    "id": "M-7",
                    "name": "Alex",
                    "default_from_email": primary_default,
                },
                "fallback_member": "M-1",
                "fallback_name": "Owner",
                "fallback_profile": (
                    {
                        "id": "M-1",
                        "name": "Owner",
                        "default_from_email": fallback_default,
                    }
                    if fallback_default is not None
                    else None
                ),
                "effective_member": "M-1" if escalated else "M-7",
                "escalated_for_availability": escalated,
                "surface": "email",
                "external_from_address": external_from,
                "score": 12.5,
            }
        ],
        "principals": [],
    }


def test_external_to_without_from_fails_closed(capsys) -> None:
    s = {"owner_addresses": ["owner@example.com"]}
    with pytest.raises(SystemExit) as exc:
        cli.check_external_from_routing(_args(to="vendor@external.io"), s, "owner@example.com")
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "Refused: external email to vendor@external.io" in err
    assert "--lane external_correspondence" in err


def test_external_cc_without_from_fails_closed(capsys) -> None:
    s = {"owner_addresses": ["owner@example.com"]}
    with pytest.raises(SystemExit) as exc:
        cli.check_external_from_routing(
            _args(to="owner@example.com", cc=["partner@outside.com"]),
            s,
            "owner@example.com",
        )
    assert exc.value.code == 2
    assert "partner@outside.com" in capsys.readouterr().err


def test_external_with_live_pd_route_schema_and_exact_cli_args() -> None:
    s = {"owner_addresses": ["owner@example.com"]}
    fake_done = SimpleNamespace(
        returncode=0,
        stdout=json.dumps(_live_route_payload(external_from="partnerships@example.com")),
        stderr="",
    )
    with mock.patch.object(cli.subprocess, "run", return_value=fake_done) as run_mock:
        res = cli.check_external_from_routing(
            _args(
                to="partner@outside.com",
                from_address="partnerships@example.com",
                route_topic="vendor partnership",
            ),
            s,
            "owner@example.com",
        )
    assert res == "partnerships@example.com"
    run_mock.assert_called_once_with(
        ["pd", "route", "vendor partnership", "--lane", "external_correspondence", "--json"],
        capture_output=True,
        text=True,
        timeout=5,
    )


def test_live_pd_route_falls_back_to_primary_profile_default_from_email() -> None:
    s = {"owner_addresses": ["owner@example.com"]}
    fake_done = SimpleNamespace(
        returncode=0,
        stdout=json.dumps(
            _live_route_payload(
                external_from=None,
                primary_default="ops@example.com",
                fallback_default="owner@example.com",
            )
        ),
        stderr="",
    )
    with mock.patch.object(cli.subprocess, "run", return_value=fake_done):
        res = cli.check_external_from_routing(
            _args(
                to="vendor@outside.com",
                from_address="ops@example.com",
                route_topic="vendor ops",
            ),
            s,
            "owner@example.com",
        )
    assert res == "ops@example.com"


def test_live_pd_route_uses_fallback_profile_when_escalated_for_availability() -> None:
    s = {"owner_addresses": ["owner@example.com"]}
    fake_done = SimpleNamespace(
        returncode=0,
        stdout=json.dumps(
            _live_route_payload(
                external_from=None,
                primary_default="ops@example.com",
                fallback_default="owner@example.com",
                escalated=True,
            )
        ),
        stderr="",
    )
    with mock.patch.object(cli.subprocess, "run", return_value=fake_done):
        res = cli.check_external_from_routing(
            _args(
                to="vendor@outside.com",
                from_address="owner@example.com",
                route_topic="vendor ops",
            ),
            s,
            "owner@example.com",
        )
    assert res == "owner@example.com"


def test_live_pd_route_fails_closed_when_primary_has_no_from_and_not_escalated(capsys) -> None:
    s = {"owner_addresses": ["owner@example.com"]}
    fake_done = SimpleNamespace(
        returncode=0,
        stdout=json.dumps(
            _live_route_payload(
                external_from=None,
                primary_default=None,
                fallback_default="owner@example.com",
                escalated=False,
            )
        ),
        stderr="",
    )
    with mock.patch.object(cli.subprocess, "run", return_value=fake_done):
        with pytest.raises(SystemExit) as exc:
            cli.check_external_from_routing(
                _args(
                    to="vendor@outside.com",
                    from_address="owner@example.com",
                    route_topic="routine technical support",
                ),
                s,
                "owner@example.com",
            )
    assert exc.value.code == 2
    assert "could not verify --from" in capsys.readouterr().err


def test_live_pd_route_fails_closed_when_matches_empty(capsys) -> None:
    s = {"owner_addresses": ["owner@example.com"]}
    fake_done = SimpleNamespace(
        returncode=0,
        stdout=json.dumps({"query": "unknown", "lane": "external_correspondence", "matches": []}),
        stderr="",
    )
    with mock.patch.object(cli.subprocess, "run", return_value=fake_done):
        with pytest.raises(SystemExit) as exc:
            cli.check_external_from_routing(
                _args(
                    to="vendor@outside.com",
                    from_address="owner@example.com",
                    route_topic="unknown",
                ),
                s,
                "owner@example.com",
            )
    assert exc.value.code == 2
    assert "no external_from_address or default_from_email" in capsys.readouterr().err


def test_external_with_matching_legacy_pd_route_succeeds() -> None:
    s = {"owner_addresses": ["owner@example.com"]}
    fake_done = SimpleNamespace(
        returncode=0,
        stdout=json.dumps({"default_from_email": "partnerships@example.com"}),
        stderr="",
    )
    with mock.patch.object(cli.subprocess, "run", return_value=fake_done):
        res = cli.check_external_from_routing(
            _args(
                to="partner@outside.com",
                from_address="partnerships@example.com",
                route_topic="vendor partnership",
            ),
            s,
            "owner@example.com",
        )
    assert res == "partnerships@example.com"


def test_external_with_mismatched_pd_route_fails_closed_without_override(capsys) -> None:
    s = {"owner_addresses": ["owner@example.com"]}
    fake_done = SimpleNamespace(
        returncode=0,
        stdout=json.dumps(_live_route_payload(external_from="partnerships@example.com")),
        stderr="",
    )
    with mock.patch.object(cli.subprocess, "run", return_value=fake_done):
        with pytest.raises(SystemExit) as exc:
            cli.check_external_from_routing(
                _args(
                    to="partner@outside.com",
                    from_address="wrong@example.com",
                    route_topic="vendor partnership",
                ),
                s,
                "owner@example.com",
            )
    assert exc.value.code == 2
    assert "does not match `pd route`" in capsys.readouterr().err


def test_external_with_mismatched_pd_route_allows_explicit_override(capsys) -> None:
    s = {"owner_addresses": ["owner@example.com"]}
    fake_done = SimpleNamespace(
        returncode=0,
        stdout=json.dumps(_live_route_payload(external_from="partnerships@example.com")),
        stderr="",
    )
    with mock.patch.object(cli.subprocess, "run", return_value=fake_done):
        res = cli.check_external_from_routing(
            _args(
                to="partner@outside.com",
                from_address="founder@example.com",
                route_topic="vendor partnership",
                override_reason="Owner explicitly approved sending from founder alias",
            ),
            s,
            "owner@example.com",
        )
    assert res == "founder@example.com"
    assert "overrides `pd route`" in capsys.readouterr().err


def test_external_fails_closed_when_pd_route_errors_without_override(capsys) -> None:
    s = {"owner_addresses": ["owner@example.com"]}
    fake_done = SimpleNamespace(returncode=1, stdout="", stderr="unknown command: route")
    with mock.patch.object(cli.subprocess, "run", return_value=fake_done):
        with pytest.raises(SystemExit) as exc:
            cli.check_external_from_routing(
                _args(
                    to="partner@outside.com",
                    from_address="partnerships@example.com",
                    route_topic="vendor partnership",
                ),
                s,
                "owner@example.com",
            )
    assert exc.value.code == 2
    assert "could not verify --from" in capsys.readouterr().err
