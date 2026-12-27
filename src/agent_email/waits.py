"""Leaving a mailbox alone when Google says to.

A mailbox that has been read or sent from too much is refused with a 429 that names a time, and asking again before then
starts the wait over. So the time goes on disk, one file per account, and everything here reads it before asking Google:
the listener, every command, and `gws-<account>`. It is kept for the whole machine rather than one workspace, because
two workspaces can hold the same login. The machine that was refused tells the others, or each would ask once more and
start the wait over for all of them.
"""
import json
import os
import re
import subprocess
import time
from datetime import datetime

from . import config, records

# The limit on sending has the same words with "(Mail sending)" after them, and reading still works then.
REFUSED = re.compile(r"Retry after (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)[.\d]*Z(?!\s*\(Mail sending\))")


def path(account):
    return config.ROOT / "google-waits" / f"{account}.json"


def until(account):
    """When this mailbox can be asked again, in seconds since 1970, or None when it can be asked now."""
    try:
        end = float(json.loads(path(account).read_text())["until"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return end if end > time.time() else None


def given(error):
    """The time in Google's refusal, to the next whole second, or None when it isn't one."""
    found = REFUSED.search(error)
    return datetime.fromisoformat(found[1] + "+00:00").timestamp() + 1 if found else None


def hold(account, end):
    """Two machines can be refused moments apart, and the later time is the one that counts."""
    if end > (until(account) or 0):
        records.write(path(account), {"until": end})


def tell_others(account, end):
    """Detached, because whoever was refused shouldn't wait on ten machines."""
    try:
        subprocess.Popen([os.path.expanduser("~/.local/bin/agent-email"), "hold", account, str(end)],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         env={**os.environ, "AGENT_EMAIL_HOME": str(config.HOME)}, start_new_session=True)
    except OSError:
        pass        # each machine still finds out by asking


def clock(end):
    return datetime.fromtimestamp(end).astimezone().strftime("%-I:%M %p %Z on %b %-d")
