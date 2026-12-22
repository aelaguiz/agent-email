"""Who is in a role now, read from Pod Base, and that agent's session on this machine.

Mail is for a role, by its address (`area-cfo`), or for one agent, by its number (`M-3146`). Pod Base says who is in a
role each time it matters, and nothing here keeps a copy of the answer. An agent started by Pod Base carries its own
number, its role's address and its company's site in its environment, so the session that holds them is that agent.
"""
import json
import os
import re
import subprocess

from approvals import router, transcripts

from . import config

RUNTIMES = ("claude", "codex", "agy")
AGENT = re.compile(r"M-\d+")


class Unreadable(RuntimeError):
    """Pod Base didn't answer, so nobody knows who is in the role yet."""


def _env(s):
    site = s.get("pod_dashboard_url")
    return {**os.environ, "POD_DASHBOARD_URL": site} if site else None


def _pd_role(s, *name):
    """What `pd role` answers, or None when it refused."""
    try:
        done = subprocess.run(["pd", "role", *name, "--json"], capture_output=True, text=True, timeout=30, env=_env(s))
        return None if done.returncode else json.loads(done.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def role(name, s=None):
    """This role's address and name and the number of the agent in it, or None when no role has this address."""
    s = s or config.settings()
    if found := _pd_role(s, name):
        return {"address": found["address"], "name": found["name"], "member": (found["holder"] or {}).get("id")}
    if _pd_role(s) is None:   # it answers nothing at all, so this name may well be a role
        raise Unreadable(f"couldn't read who is in {name} from Pod Base")
    return None


def holder(name, s=None):
    """The number of the agent this name reaches now, or None when nobody is in the role."""
    if AGENT.fullmatch(name):
        return name
    found = role(name, s)
    return found and found["member"]


def sessions(s=None):
    """Every agent of this company with a session here: {member: [(runtime, session id, pid, folder)]}."""
    site = ((s or config.settings()).get("pod_dashboard_url") or "").rstrip("/")
    out = {}
    for runtime in RUNTIMES:
        for pid, sid, cwd in transcripts.live_sessions(runtime):
            env = transcripts.process_values(pid, ("PD_OWNER_MEMBER", "POD_DASHBOARD_URL"))
            member = env.get("PD_OWNER_MEMBER")
            if member and (env.get("POD_DASHBOARD_URL") or "").rstrip("/") == site:
                out.setdefault(member, []).append((runtime, sid, pid, cwd))
    return out


def reach(member, s=None):
    """How to type into this agent's one session here, or why that can't be done yet."""
    found = sessions(s).get(member, [])
    if len(found) != 1:
        return None, f"{member} has {'several sessions' if found else 'no session'} on this machine"
    runtime, sid, pid, cwd = found[0]
    if not (location := router.find_pane_for_pid(pid)):
        return None, f"couldn't find {member}'s tab"
    herdr_session, pane = location
    return {"member": member, "runtime": runtime, "session_id": sid, "cwd": cwd, "herdr_session": herdr_session,
            "herdr_pane": pane}, None
