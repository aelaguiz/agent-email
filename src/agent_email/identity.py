"""Which agent this is, which mailbox it sends from, and which role an address belongs to."""
import os
import shlex
import subprocess
from pathlib import Path

from . import config, roles

IDENTITY_ENV = (
    "APPROVALS_FROM", "AGENT_ID",
    "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
)


def _agy_ancestor_model_effort():
    """(--model, --effort) from an ancestor `agy` process if launched with them, else (None, None)."""
    pid = os.getppid()
    for _ in range(8):
        if pid <= 1:
            break
        try:
            out = subprocess.run(["ps", "-o", "ppid=,command=", "-p", str(pid)],
                                 capture_output=True, text=True, timeout=2).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            break
        if not out:
            break
        ppid_s, _, cmd = out.partition(" ")
        try:
            args = shlex.split(cmd)
        except ValueError:
            args = cmd.split()
        if args and os.path.basename(args[0]) == "agy":
            model = effort = None
            i = 1
            while i < len(args):
                tok = args[i]
                if tok == "--model" and i + 1 < len(args):
                    model, i = args[i + 1], i + 2
                elif tok.startswith("--model="):
                    model, i = tok.split("=", 1)[1], i + 1
                elif tok == "--effort" and i + 1 < len(args):
                    effort, i = args[i + 1], i + 2
                elif tok.startswith("--effort="):
                    effort, i = tok.split("=", 1)[1], i + 1
                else:
                    i += 1
            return model, effort
        try:
            pid = int(ppid_s)
        except ValueError:
            break
    return None, None


def session():
    """How to reach the calling session, read from its own environment. Approvals' delivery code uses these fields."""
    env = os.environ
    if env.get("CLAUDE_CODE_SESSION_ID"):
        runtime, sid = "claude", env["CLAUDE_CODE_SESSION_ID"]
    elif env.get("CODEX_THREAD_ID"):
        runtime, sid = "codex", env["CODEX_THREAD_ID"]
    elif env.get("ANTIGRAVITY_CONVERSATION_ID"):
        runtime, sid = "agy", env["ANTIGRAVITY_CONVERSATION_ID"]
    else:
        runtime, sid = None, None
    out = {
        "agent": env.get("GIT_AUTHOR_NAME") or env.get("AGENT_ID") or Path.cwd().name,
        "role": env.get("PD_OWNER_SEAT"),          # the address of the role Pod Base started it in, and its own number
        "member": env.get("PD_OWNER_MEMBER"),
        "runtime": runtime,
        "session_id": sid,
        "cwd": os.getcwd(),
        "herdr_session": env.get("HERDR_SESSION"),
        "herdr_workspace": env.get("HERDR_WORKSPACE_ID"),
        "herdr_tab": env.get("HERDR_TAB_ID"),
        "herdr_pane": env.get("HERDR_PANE_ID"),
    }
    if runtime in ("codex", "agy"):
        saved_env = {k: env[k] for k in IDENTITY_ENV if env.get(k)}
        if saved_env:
            out["env"] = saved_env
        shim = os.path.expanduser("~/.local/share/agent-identity/bin")
        path_entries = (env.get("PATH") or "").split(os.pathsep)
        if any(os.path.realpath(os.path.expanduser(p)) == os.path.realpath(shim) for p in path_entries if p):
            out["agent_identity_bin"] = True
        if runtime == "agy":
            model, effort = _agy_ancestor_model_effort()
            if model:
                out["model"] = model
            if effort:
                out["effort"] = effort
    return out


def folder_rule(cwd, s):
    """The longest configured folder holding this working folder."""
    here = Path(os.path.realpath(cwd))
    best, length = None, -1
    for rule in s["folders"]:
        f = Path(os.path.realpath(os.path.expanduser(rule["path"])))
        if (here == f or f in here.parents) and len(f.parts) > length:
            best, length = rule, len(f.parts)
    if best is None:
        raise config.ConfigError(f"no folder rule covers {here}")
    return best


def has_mailbox(account, s):
    """Only the configured mailboxes and the owner's own accounts have Gmail. An agent's own Google login is a login only:
    Google routes mail for its address into a shared mailbox, and it sends from there."""
    return account in s["mailboxes"] or account in s["owner_accounts"]


def mailbox_for(role, cwd, s=None, *, member=None):
    """(account, address, where his email goes). An agent sends from its role's own mailbox when the role has one and it
    is in the role now, and otherwise from its folder's shared mailbox under its own name."""
    s = s or config.settings()
    rule = folder_rule(cwd, s)
    account = next((a for a, box in s["mailboxes"].items() if role and box["role"] == role
                    and a not in s["owner_accounts"] and config.grant_path(a, s).exists()), rule["account"])
    if account != rule["account"] and member:
        try:
            inside = roles.holder(role, s) == member
        except roles.Unreadable:
            inside = False
        if not inside:
            account = rule["account"]
    return account, address_of(account, s), rule["to"]


def address_of(account, s):
    box = s["mailboxes"].get(account) or {}
    return box.get("address") or f"{account}@{s['agent_domain']}"


def mailboxes(s=None):
    """Every mailbox the system watches, each with the role its mail is for. Roles' own addresses have none."""
    s = s or config.settings()
    return [{"account": account, "address": address_of(account, s), "own_mailbox": bool(box.get("own_mailbox")),
             "role": box["role"], "copy_via": (box.get("copy_via") or "").lower()}
            for account, box in s["mailboxes"].items()]


def role_for_address(address, s):
    """The role an address names: a mailbox's own address, <role>@<agent_domain>, which Google routes into a shared
    mailbox, or a plus address on one, chief+<role>@. None when it names none."""
    address = (address or "").strip().lower()
    local, _, domain = address.partition("@")
    base, _, tag = local.partition("+")
    boxes = {box["address"].lower(): box["role"] for box in mailboxes(s)}
    if tag and f"{base}@{domain}" in boxes:
        name = tag
    elif address in boxes:
        return boxes[address]
    elif domain == s["agent_domain"].lower():
        name = local
    else:
        return None
    found = name and roles.role(name, s)
    return found["address"] if found else None
