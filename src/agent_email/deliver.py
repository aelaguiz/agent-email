"""Telling a session it has email. Finding, resuming and typing into a session is approvals' code, which has already
been through real use: a pod member is told in its tab, whatever session runs there, and never resumed or started
anywhere else. This adds what approvals never needs: starting a new session for an agent that isn't a pod member."""
import os
import re
import shlex
import time

import approvals.config
from approvals import pods, router, transcripts

from . import config, records

READY_SECONDS = 180
CONFIRM_SECONDS = 90
TRUST_PROMPT = "Yes, I trust this folder"
RUNTIMES = ("claude", "codex", "agy")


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
    """A reply to an email a session sent, or an agent with one running session: approvals' delivery does it all."""
    _use_our_settings()
    if resume:
        ensure_herdr(herdr_session())
    reach = dict(item["reach"])
    reach["host"] = approvals.config.hostname()      # ownership is already settled, so this is always this machine
    reach["tab_label"] = "email"
    return router.deliver(reach, notice, item["ref"], request_id=item.get("sent_id") or item["ref"],
                          needle=f"agent-email read {item['ref']}", resume=resume)


def running_session(folder):
    """The one session running in this folder as (runtime, session_id), or None if there are none or several.
    Checks Claude first so an interactive Codex or Antigravity session in a Claude agent's folder never hides it."""
    target = os.path.realpath(folder)
    claude = list(dict.fromkeys(sid for _, sid, cwd in transcripts.live_sessions("claude")
                                if cwd and os.path.realpath(cwd) == target))
    if claude:
        return ("claude", claude[0]) if len(claude) == 1 else None
    found = {}
    for runtime in ("codex", "agy"):
        for _, sid, cwd in transcripts.live_sessions(runtime):
            if cwd and os.path.realpath(cwd) == target and sid not in found:
                found[sid] = runtime
    if len(found) != 1:
        return None
    sid, runtime = next(iter(found.items()))
    return runtime, sid


def accept_trust(h, pane):
    h.call("pane", "send-keys", pane, "Down", "Enter")


def start_session(item, notice, sleep=time.sleep, clock=time.monotonic):
    """A new session in the agent's folder, opened in its own workspace, with the notice as its first message."""
    _use_our_settings()
    session = herdr_session()
    ensure_herdr(session)
    h = router.Herdr(session)
    folder = item["folder"]
    label = f"email-{item.get('agent_id') or 'agent'}"[:40]
    pane, tab, workspace = h.new_workspace(folder, label)
    env_prefix = f"AGENT_EMAIL_HOME={shlex.quote(str(config.HOME))} " if config.workspace_name() is not None else ""
    command = f"cd {shlex.quote(folder)} && {env_prefix}AGENT_ID={shlex.quote(item.get('agent_id') or '')} {config.settings()['start_command']}"
    h.run_cmd(pane, command)
    start = clock()
    while clock() - start < READY_SECONDS:
        sleep(3)
        screen = h.read(pane, 15)
        if TRUST_PROMPT in screen:      # a folder in the owner's config, on an account that hasn't opened it before
            accept_trust(h, pane)
            continue
        sid = router._claude_sid_in_pane(h, pane)
        if sid and "bypass permissions" in screen:
            break
    else:
        h.close(pane)
        return router.Result("retry", "the new session didn't come up")
    # Saved before the notice goes in, so a retry uses this session rather than starting another.
    records.update_inbound(item["ref"], reach={
        "agent": item.get("agent_id"), "runtime": "claude", "session_id": sid, "cwd": folder, "herdr_session": session,
        "herdr_workspace": workspace, "herdr_tab": tab, "herdr_pane": pane})
    sleep(2)
    h.send(pane, notice)
    start = clock()
    while clock() - start < CONFIRM_SECONDS:
        if transcripts.contains(transcripts.transcript("claude", sid), item["ref"]):
            return router.Result("delivered", "seen in the transcript")
        sleep(3)
    return router.Result("retry", "sent, but not seen in the transcript yet")


def tell_inbound_seat(item, notice):
    if config.machine()["name"] != item["inbound_seat_machine"]:
        return router.Result("waiting", "its standing seat takes mail on another machine")
    ref, folder = item["ref"], item["folder"]
    if (reach := item.get("reach")) and router.already_delivered(reach, ref, needle=f"agent-email read {ref}"):
        return router.Result("delivered", "already in the transcript")
    if folder != os.path.realpath(folder) or not os.path.isdir(folder):
        return router.Result("waiting", "its standing seat folder is unavailable")
    sessions = {(runtime, sid, pid) for runtime in RUNTIMES for pid, sid, cwd in transcripts.live_sessions(runtime)
                if cwd and os.path.realpath(cwd) == folder}
    if len(sessions) != 1:
        return router.Result("waiting", "its standing seat does not have one running session")
    runtime, sid, pid = sessions.pop()
    if not (location := router.find_pane_for_pid(pid)):
        return router.Result("waiting", "couldn't find its standing seat's pane")
    hs, pane = location
    reach = {"agent": item["agent_id"], "runtime": runtime, "session_id": sid, "cwd": folder,
             "herdr_session": hs, "herdr_pane": pane}
    records.update_inbound(ref, reach=reach)
    return tell_session({**item, "reach": reach}, notice, resume=False)


def deliver(item, notice):
    if item.get("inbound_seat_machine"):
        return tell_inbound_seat(item, notice)
    if item.get("reach"):
        return tell_session(item, notice)
    try:
        copies = pods.in_folder(item["folder"])
    except pods.Unreadable as e:
        return router.Result("retry", f"couldn't read who runs in its tab: {e}")
    if copies is not None:
        # A pod member's new email goes to the member in its tab, its first copy if it has several, and waits while
        # nothing runs there: a session started anywhere else would be a second copy of it.
        if not copies:
            return router.Result("waiting", "nothing is running in its tab")
        member_folder = os.path.basename(item["folder"].rstrip("/"))
        first = next((c for c in copies if c[0].get("copy") == member_folder), None)
        if first is None and any(re.fullmatch(rf"{re.escape(member_folder)}-\d+", c[0].get("copy") or "") for c in copies):
            return router.Result("waiting", "first copy is not running in its tab")
        seat, runtime, sid, pid = first or copies[0]
        hs, pane = router.find_pane_for_pid(pid) or (None, None)
        if not pane:
            return router.Result("retry", "couldn't find the pane its tab holds")
        records.update_inbound(item["ref"], reach={"agent": item.get("agent_id"), "runtime": runtime, "session_id": sid,
                                                   "cwd": item["folder"], "herdr_session": hs, "herdr_pane": pane,
                                                   "seat": dict(seat, herdr_session=hs)})
        return tell_session({**item, "reach": records.load_inbound(item["ref"])["reach"]}, notice)
    found = running_session(item["folder"])
    if found:
        runtime, sid = found
        records.update_inbound(item["ref"], reach={"agent": item.get("agent_id"), "runtime": runtime, "session_id": sid,
                                                   "cwd": item["folder"]})
        item = {**item, "reach": records.load_inbound(item["ref"])["reach"]}
        return tell_session(item, notice)
    return start_session(item, notice)
