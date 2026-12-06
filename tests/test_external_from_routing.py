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


def test_external_to_without_from_fails_closed(capsys) -> None:
    s = {"owner_addresses": ["owner@example.com"]}
    with pytest.raises(SystemExit) as exc:
        cli.check_external_from_routing(_args(to="vendor@external.io"), s, "owner@example.com")
    assert exc.value.code == 2
    assert "Refused: external email to vendor@external.io" in capsys.readouterr().err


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


def test_external_with_matching_pd_route_succeeds() -> None:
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
        stdout=json.dumps({"default_from_email": "partnerships@example.com"}),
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
        stdout=json.dumps({"default_from_email": "partnerships@example.com"}),
        stderr="",
    )
    with mock.patch.object(cli.subprocess, "run", return_value=fake_done):
        res = cli.check_external_from_routing(
            _args(
                to="partner@outside.com",
                from_address="founder@example.com",
                route_topic="vendor partnership",
                override_reason="Amir explicitly requested sending from founder alias in D-7167",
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
