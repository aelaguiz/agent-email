"""Where things live, and the settings shared by every machine.

Everything workspace-specific lives in ~/.agent-email/config.json (see config.example.json). Another company's
workspace gets its own folder inside it, ~/.agent-email/<name>/, with its own config.json, records, logs and service.
AGENT_EMAIL_HOME points the whole tool at one folder, which the services, remote SSH calls and tests use.

machine.json sits in ~/.agent-email/machine.json for every workspace on this machine (a workspace's own machine.json
overrides it if present), because a machine's name has to stay fixed: the name the operating system reports can change
under a running service.
"""
import json
import os
import tomllib
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path.home() / ".agent-email"
LABEL_PREFIX = "com.agent-email.listener"
INTERNAL_DIRS = frozenset({"sent", "inbound", "inbox", "logs", "approvals-settings"})


def use(home):
    """Point the tool at one workspace's folder: its settings, records, logs and state."""
    global HOME, CONFIG, SENT, INBOUND, INBOX, LOGS, LOCK, DEAD_LOGINS, APPROVALS_SETTINGS
    HOME = Path(os.path.expanduser(str(home)))
    CONFIG = HOME / "config.json"
    SENT = HOME / "sent"
    INBOUND = HOME / "inbound"
    INBOX = HOME / "inbox"
    LOGS = HOME / "logs"
    LOCK = HOME / "store.lock"
    DEAD_LOGINS = HOME / "dead-logins.json"
    APPROVALS_SETTINGS = HOME / "approvals-settings"


use(os.environ.get("AGENT_EMAIL_HOME") or ROOT)

DEFAULTS = {
    "owner": "the owner",
    "poll_seconds": 30,
    "unlabeled_wait_minutes": 3,     # how long a reply with no machine label waits before the home machine takes it
    "elsewhere_wait_seconds": 90,    # how long the home machine leaves mail for an agent it isn't running, for the machine that is
    "machine_off_minutes": 30,       # how long a reply waits on another machine before the owner hears why
    "warn_minutes": 15,              # how long an agent has to read and answer before the owner hears about it
    "herdr_session": "email",
    "start_command": "aim claude run opus",
    "machines": {},
    "agent_repos": [],
    "workspaces": [],
    "repo_root": None,
    "pod_homes_dir": None,
    "domain": None,
    "folders": [],
    "mailboxes": {},
    "owner_accounts": {},
}


class ConfigError(RuntimeError):
    pass


def _resolved(path):
    return Path(os.path.realpath(os.path.expanduser(str(path))))


def workspace_name(home=None):
    """Sub-workspace folder name under ROOT (e.g. 'cratejoy'), or None for the root workspace."""
    h = _resolved(HOME if home is None else home)
    r = _resolved(ROOT)
    if h == r:
        return None
    if h.parent == r:
        return h.name
    return None if h.name == ".agent-email" else h.name


def launchd_label(home=None):
    """LaunchAgent label for this workspace: com.agent-email.listener, or com.agent-email.listener.<name>."""
    name = workspace_name(home)
    return f"{LABEL_PREFIX}.{name}" if name else LABEL_PREFIX


def systemd_unit(home=None):
    """Systemd user unit name for this workspace: agent-email, or agent-email-<name>."""
    name = workspace_name(home)
    return f"agent-email-{name}" if name else "agent-email"


def settings(home=None):
    path = (Path(os.path.expanduser(str(home))) / "config.json") if home is not None else CONFIG
    if not path.exists():
        raise ConfigError(f"{path} is missing; see config.example.json")
    s = {**DEFAULTS, **json.loads(path.read_text())}
    if s.get("domain") and not s.get("agent_domain"):
        s["agent_domain"] = s["domain"]
    return s


def machine():
    for base in (HOME, ROOT):
        path = base / "machine.json"
        if path.exists():
            return json.loads(path.read_text())
    raise ConfigError(f"{ROOT / 'machine.json'} is missing; run make install")


def homes():
    """The main workspace's folder, then each company workspace folder inside it."""
    extras = sorted(p.parent for p in ROOT.glob("*/config.json") if p.parent.name not in INTERNAL_DIRS)
    return [ROOT] + extras


def _workspace_settings(home):
    try:
        return settings(home)
    except (ConfigError, OSError, ValueError):
        return {}


def _workspace_names(home, s):
    """Lowercase company/workspace identifiers for a non-root workspace."""
    names = set()
    h = _resolved(home)
    r = _resolved(ROOT)
    if h != r and h.parent == r:
        names.add(h.name.lower())
    for key in ("company_slug", "workspace", "company"):
        val = s.get(key)
        if isinstance(val, str) and val.strip():
            names.add(val.strip().lower())
    return names


def _workspace_domains(s):
    out = set()
    for key in ("domain", "agent_domain"):
        val = s.get(key)
        if isinstance(val, str) and val.strip():
            out.add(val.strip().lower().lstrip("@"))
    return out


def _domain_labels(s):
    return {d.split(".", 1)[0] for d in _workspace_domains(s) if "." in d}


def _iter_paths(value):
    if isinstance(value, str) and value.strip():
        yield value.strip()
    elif isinstance(value, (list, tuple)):
        for item in value:
            if isinstance(item, str) and item.strip():
                yield item.strip()
            elif isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"].strip():
                yield item["path"].strip()


def _workspace_paths(s):
    """Configured filesystem roots belonging to a workspace (excluding bare ~ or / catch-alls)."""
    user_home = _resolved(Path.home())
    out = []
    for key in ("workspaces", "repo_root", "pod_homes_dir", "agent_repos", "folders"):
        for raw in _iter_paths(s.get(key)):
            real = _resolved(raw)
            if real == user_home or real == Path(real.anchor):
                continue
            out.append((Path(os.path.abspath(os.path.expanduser(raw))), real))
    for box in (s.get("mailboxes") or {}).values():
        if isinstance(box, dict) and isinstance(box.get("folder"), str) and box["folder"].strip():
            raw = box["folder"].strip()
            real = _resolved(raw)
            if real == user_home or real == Path(real.anchor):
                continue
            out.append((Path(os.path.abspath(os.path.expanduser(raw))), real))
    return out


def _contains(path, root):
    return path == root or root in path.parents


def _nearest_pod_toml(candidates):
    """Return (repo_dir, data) for the nearest ancestor pod.toml, or (None, None)."""
    seen = set()
    for start in candidates:
        for d in (start, *start.parents):
            if d in seen:
                continue
            seen.add(d)
            path = d / "pod.toml"
            if path.is_file():
                try:
                    return d, tomllib.loads(path.read_text())
                except (OSError, ValueError):
                    return None, None
    return None, None


def choose(cwd=None, domain=None):
    """The workspace folder for a command: explicit AGENT_EMAIL_HOME if set, else the company workspace matching
    domain or cwd (workspaces / repo_root / pod_homes_dir / agent_repos / folders / mailboxes / 3-level
    pod-homes/<workspace> / pod.toml / domain), else ROOT."""
    env_home = os.environ.get("AGENT_EMAIL_HOME")
    if env_home:
        return Path(os.path.expanduser(env_home))

    found = [(h, _workspace_settings(h)) for h in homes()]
    root_real = _resolved(ROOT)
    subs = [(h, s) for h, s in found if _resolved(h) != root_real]

    if domain:
        want = domain.strip().lower().rsplit("@", 1)[-1].lstrip("@")
        for h, s in subs:
            if want in _workspace_domains(s):
                return h
        for h, s in found:
            if _resolved(h) == root_real and want in _workspace_domains(s):
                return h

    if not subs:
        return ROOT

    target = os.getcwd() if cwd is None else str(cwd)
    raw_here = Path(os.path.abspath(os.path.expanduser(target)))
    real_here = _resolved(target)
    homes_env = os.environ.get("POD_HOMES_DIR")
    homes_root = _resolved(homes_env) if homes_env else None
    toml_dir, toml_data = _nearest_pod_toml((raw_here, real_here))
    toml_slug = (toml_data.get("company_slug") or "").strip().lower() if isinstance(toml_data, dict) else ""
    toml_domain = (toml_data.get("domain") or "").strip().lower().lstrip("@") if isinstance(toml_data, dict) else ""

    best, best_depth = None, -1
    for h, s in subs:
        names = _workspace_names(h, s)
        domains = _workspace_domains(s)
        labels = names | _domain_labels(s)

        # 1. Explicit configured roots (workspaces, repo_root, pod_homes_dir, agent_repos, folders, mailboxes).
        for raw_f, real_f in _workspace_paths(s):
            if _contains(real_here, real_f) and len(real_f.parts) > best_depth:
                best, best_depth = h, len(real_f.parts)
            elif _contains(raw_here, raw_f) and len(raw_f.parts) > best_depth:
                best, best_depth = h, len(raw_f.parts)

        # 2. 3-level external pod homes: <pod-homes>/<company>/<pod>/<member> (never 2-level <pod-homes>/<pod>/<member>).
        for start in (real_here, raw_here):
            for d in (start, *start.parents):
                parent = d.parent
                if parent == d:
                    continue
                is_pod_homes = parent.name == "pod-homes" or (homes_root is not None and _resolved(parent) == homes_root)
                if is_pod_homes and d.name.lower() in labels and len(d.parts) > best_depth:
                    best, best_depth = h, len(d.parts)
        if homes_root is not None and _contains(real_here, homes_root) and homes_root.name.lower() in labels:
            if len(homes_root.parts) > best_depth:
                best, best_depth = h, len(homes_root.parts)

        # 3. Ancestor pod.toml declaring company_slug or domain for this company workspace.
        if toml_dir is not None and ((toml_slug and toml_slug in names) or (toml_domain and toml_domain in domains)):
            if len(toml_dir.parts) > best_depth:
                best, best_depth = h, len(toml_dir.parts)

        # 4. Repo directory under <any>/workspace/<name> matching the workspace name or domain label.
        for start in (real_here, raw_here):
            for d in (start, *start.parents):
                parent = d.parent
                if parent == d:
                    continue
                if parent.name == "workspace" and d.name.lower() in labels and len(d.parts) > best_depth:
                    best, best_depth = h, len(d.parts)

    if best is not None:
        return best

    # 5. Session environment signals (HERDR_SESSION, APPROVALS_HOME, POD_DASHBOARD_URL) prevent a company
    #    pod session running from /tmp or an unknown scratchpad from silently falling back to ROOT.
    env_herdr = (os.environ.get("HERDR_SESSION") or "").strip().lower()
    env_approvals_name = Path(os.path.expanduser(os.environ["APPROVALS_HOME"])).name.lower() if os.environ.get("APPROVALS_HOME") else ""
    env_dashboard_host = (urlparse(os.environ.get("POD_DASHBOARD_URL") or "").hostname or "").lower()
    for h, s in subs:
        names = _workspace_names(h, s)
        domains = _workspace_domains(s)
        ws_herdr = (s.get("herdr_session") or "").strip().lower()
        if env_herdr and ((ws_herdr and env_herdr == ws_herdr)
                          or any(env_herdr == n or env_herdr.startswith(n + "-") for n in names)):
            return h
        if env_approvals_name and env_approvals_name in names:
            return h
        if env_dashboard_host and any(env_dashboard_host == d or env_dashboard_host.endswith("." + d) for d in domains):
            return h

    return ROOT


def grant_path(account, s=None):
    s = s or settings()
    return Path(os.path.expanduser(s["grants_dir"])) / f"gws-{account}-credentials.json"


def accounts(s=None):
    """Every account with a saved grant."""
    s = s or settings()
    folder = Path(os.path.expanduser(s["grants_dir"]))
    return sorted(p.name[len("gws-"):-len("-credentials.json")] for p in folder.glob("gws-*-credentials.json"))
