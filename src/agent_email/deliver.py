"""Telling an agent it has email. Pod Base says who is in the role the email is for, and that agent is told in its own
tab, on the machine where it runs. Finding, resuming and typing into a session is approvals' code, which has already
been through real use."""
import json
import subprocess

import approvals.config
from approvals import router

from . import config, records, roles


def _use_our_settings():
    """Approvals reads its default Herdr session from its own config folder. Point it at ours."""
    folder = config.APPROVALS_SETTINGS
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.json").write_text('{"default_herdr_session": "%s"}' % herdr_session())
    approvals.config.use(folder)


def herdr_session():
    return config.machine().get("herdr_session") or config.settings()["herdr_session"]


def ensure_herdr(session):
    """A headless Herdr server for sessions this tool starts or resumes: approvals' own, which its delivery uses too."""
    router.ensure_herdr(session)


def tell_session(item, notice, *, resume=True):
    """Type the notice into a session: approvals' delivery does it all."""
    _use_our_settings()
    if resume:
        ensure_herdr(herdr_session())
    reach = dict(item["reach"])
    reach["host"] = approvals.config.hostname()      # ownership is already settled, so this is always this machine
    reach["tab_label"] = "email"
    return router.deliver(reach, notice, item["ref"], request_id=item.get("sent_id") or item["ref"],
                          needle=f"agent-email read {item['ref']}", resume=resume)


def recipient(item, s):
    """(name, the role's record if it is one, the agent it reaches now). A reply goes to the role its email was sent
    from, so whoever is in it now gets it; an email no role sent goes back to the agent or the session that sent it."""
    reach = item.get("reach") or {}
    name = item.get("to") or reach.get("role")
    if name and not roles.AGENT.fullmatch(name):
        found = roles.role(name, s)
        if found or item.get("to"):
            return name, found, found and found["member"]
    return name, None, item.get("to") or reach.get("member")


def deliver(item, notice):
    s = config.settings()
    try:
        name, role, member = recipient(item, s)
    except roles.Unreadable as e:
        return router.Result("retry", str(e))
    if not member and not role and item.get("reach"):
        return tell_session(item, notice)
    if not member:
        return router.Result("waiting", f"nobody is in {name} now")
    ref = item["ref"]
    if (earlier := item.get("reach")) and router.already_delivered(earlier, ref, needle=f"agent-email read {ref}"):
        return router.Result("delivered", "already in the transcript")
    reach, why = roles.reach(member, s)
    if not reach:
        if machine := pass_on(item, member, s):
            return router.Result("moved", f"{member} runs on {machine}")
        return router.Result("waiting", why)
    reach.update(role=role and role["address"], agent=(role or {}).get("name") or member)
    records.update_inbound(ref, reach=reach)
    # A Pod Base agent is only ever told in its own tab: a session started anywhere else would be a second copy of it.
    return tell_session({**item, "reach": reach}, notice, resume=False)


def pass_on(item, member, s):
    """Give an email to the machine where its agent runs, by name, or None when it runs on none of the others."""
    from .cli import remote_command
    here = config.machine()["name"]
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
    for name, route in s["machines"].items():
        if name == here:
            continue
        found = subprocess.run([*ssh, route, remote_command("running", member)], capture_output=True, text=True)
        if found.stdout.strip() != "yes":
            continue
        sent = subprocess.run([*ssh, route, remote_command("adopt")], input=json.dumps(item), capture_output=True, text=True)
        if sent.returncode == 0:
            records.inbound_path(item["ref"]).unlink(missing_ok=True)
            return name
    return None
