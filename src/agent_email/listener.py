"""`agent-email listen`: watch the mailboxes, work out which machine owns each email from the owner, and tell the right
session to read it.

Each machine runs one of these and Gmail is all they share. A reply belongs to the machine named by the label on the
email it answers, so every listener reaches the same answer and only one acts. New mail belongs to the machine where its
agent is running. Whatever this machine owns goes on disk before anything else happens, so a restart picks up where it
stopped.
"""
import json
import logging
import logging.handlers
import os
import queue
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from email.utils import getaddresses

from approvals import transcripts

from . import config, deliver, identity, records, sender
from .google import Account, GmailError

log = logging.getLogger("agent-email")

FROM_LABEL = "agent-email/from-"
RECEIVED, READ, HELD, NOTED = "agent-email/received", "agent-email/read", "agent-email/held", "agent-email/noted"
FAILURE_NOTE_AFTER = 3
LOGIN_CHECK_SECONDS = 3600


def search_query(mailbox, s):
    owners = " OR ".join(s["owner_addresses"])
    start = int(datetime.fromisoformat(s["start_time"]).timestamp())
    q = f"in:inbox from:({owners}) -label:agent-email-read -label:agent-email-held after:{start}"
    return q + f" to:{mailbox['address']}" if mailbox["own_mailbox"] else q


def message_ids(headers):
    """The conversation, nearest first: the email he answered, then References from its end, which lists oldest first."""
    ids = []
    for token in [sender.value(headers, "in-reply-to") or ""] + list(reversed((sender.value(headers, "references") or "").split())):
        for one in token.split():
            if one not in ids:
                ids.append(one)
    return ids


def find_owner(account, headers):
    """(machine, Gmail id of the email he answered), or (None, None) if nothing in the conversation has a machine label."""
    for rfc_id in message_ids(headers):
        parent = account.by_message_id(rfc_id)
        if not parent:
            continue
        for name in account.label_names(parent.get("labelIds", [])):
            if name.startswith(FROM_LABEL):
                return name[len(FROM_LABEL):], parent["id"]
    return None, None


def age_minutes(msg):
    sent = datetime.fromtimestamp(int(msg["internalDate"]) / 1000, timezone.utc)
    return (records.now() - sent).total_seconds() / 60


def clean_subject(subject):
    return " ".join((subject or "(no subject)").split())[:80]


def notice_for(item, s):
    owner, subject, ref = s["owner"], clean_subject(item.get("subject")), item["ref"]
    if item["kind"] == "new":
        return f'[Email] {owner} wrote to you about "{subject}". Read it: agent-email read {ref}'
    if item["kind"] == "handoff":
        return (f'[Email] {owner} wrote about "{subject}" to another agent, which handed it to you. '
                f"Read it and the conversation: agent-email read {ref} --full")
    if item["kind"] == "unmatched":
        return (f'[Email] {owner} replied to "{subject}", an email this session did not send. '
                f"Read it and the conversation: agent-email read {ref} --full")
    return f'[Email] {owner} replied to "{subject}". Read it: agent-email read {ref}'


def _system_env():
    return {**os.environ, "AGENT_EMAIL_SYSTEM": "1", "AGENT_EMAIL_HOME": str(config.HOME)}


def new_email(account, to, subject, text):
    subprocess.run([os.path.expanduser(f"~/.local/bin/gws-{account}"), "gmail", "+send", "--to", to, "--subject", subject,
                    "--body", text], env=_system_env(), capture_output=True, timeout=60, check=True)


def system_email(item, text):
    """A note to the owner in the thread, from the same mailbox. Run through gws so it looks like any other email."""
    subprocess.run([os.path.expanduser(f"~/.local/bin/gws-{item['account']}"), "gmail", "+reply", "--message-id", item["gmail_id"],
                    "--to", item["reply_to"], "--body", text], env=_system_env(), capture_output=True, timeout=60, check=True)


class Listener:
    def __init__(self):
        self.s = config.settings()
        self.me = config.machine()["name"]
        self.home = self.s["home_machine"] == self.me
        self.accounts = {}
        self.boxes = identity.mailboxes(self.s)
        self.inbound_seats = identity.inbound_seats(self.s)
        self.running, self.running_accounts = set(), set()   # agents with a session here, and the mailboxes they use
        self.settled = set()         # emails this process has nothing more to do with
        self.queue = queue.Queue()
        self.queued = set()
        self.next_login_check = 0
        self.stop = threading.Event()

    def account(self, name):
        if name not in self.accounts:
            self.accounts[name] = Account(name, self.s)
        return self.accounts[name]

    def agents_running_here(self):
        """Agent folders with a session running on this machine, and every mailbox mail for those agents comes
        into: the agent's own, and the shared one for its folder, which takes plus addresses."""
        known = identity.known_folders(self.s)
        folders = {os.path.realpath(cwd) for runtime in deliver.RUNTIMES
                   for _, _, cwd in transcripts.live_sessions(runtime)
                   if cwd and os.path.realpath(cwd) in known}
        accounts = set()
        for f in folders:
            try:
                accounts |= {identity.mailbox_for(known[f], f, self.s)[0], identity.folder_rule(f, self.s)["account"]}
            except config.ConfigError:
                pass
        return folders, accounts

    def watched(self):
        if self.home:
            return self.boxes
        mine = {r["account"] for r in records.all_sent()} | self.running_accounts
        for account, seat in self.inbound_seats.items():
            if seat["machine"] == self.me:
                mine.update((account, seat["shared_account"]))
        return [b for b in self.boxes if b["account"] in mine or os.path.realpath(b["folder"]) in self.running]

    # ----- finding mail -----

    def sweep(self):
        # Settings and mailboxes are read again each pass, so a change made while this runs takes effect without a
        # restart. On November 9 a change read only at start sent the owner's reply to one agent to another.
        try:
            settings = config.settings()
            boxes = identity.mailboxes(settings)
            seats = identity.inbound_seats(settings)
        except (config.ConfigError, ValueError):
            log.exception("config.json unreadable; keeping the settings already loaded")
        else:
            self.s, self.boxes, self.inbound_seats = settings, boxes, seats
        self.running, self.running_accounts = self.agents_running_here()
        for box in self.watched():
            try:
                self.sweep_mailbox(box)
            except GmailError as e:
                log.warning("%s: %s", box["address"], e)
            except Exception:       # one mailbox's trouble must never hold up the rest, or delivery after them
                log.exception("%s: couldn't check it", box["address"])
        self.relabel()
        self.queue_pending()
        self.warnings()
        self.check_logins()

    def sweep_mailbox(self, box):
        account = self.account(box["account"])
        for gmail_id in account.search(search_query(box, self.s)):
            if gmail_id not in self.settled and not records.load_inbound(records.ref_for(gmail_id)):
                self.consider(box, account, gmail_id)

    def consider(self, box, account, gmail_id):
        msg = account.metadata(gmail_id)
        headers = msg["payload"]["headers"]
        verdict = sender.check(headers, msg.get("labelIds"), self.s["owner_addresses"], box["own_mailbox"])
        if not verdict.ok:
            log.info("%s %s: not counted, %s", box["address"], gmail_id, verdict.reason)
            self.settled.add(gmail_id)
            if verdict.claims_owner and self.home:
                self.hold(box, account, msg, verdict)
            return
        if RECEIVED in account.label_names(msg.get("labelIds", [])):
            self.settled.add(gmail_id)  # already taken, possibly handed to another machine
            return
        refs = message_ids(headers)
        if not refs:
            self.for_agent(box, account, msg, "new", after_minutes=0)
            return
        owner, parent = find_owner(account, headers)
        if owner == self.me:
            self.take(box, msg, "reply", parent=parent)
        elif owner is None:
            self.for_agent(box, account, msg, "unmatched", after_minutes=self.s["unlabeled_wait_minutes"])
        elif self.home:
            self.check_waiting(box, account, msg, owner)
        else:
            self.settled.add(gmail_id)

    def recorded_copy(self, box, headers, recipient_seat, age):
        """An alias can receive both genuine blind copies and copies of the seat's own sends."""
        via = (sender.value(headers, "x-gm-original-to") or "").strip().lower()
        digest = sender.message_id_digest(headers)
        if not digest:
            return False
        for name, seat in self.inbound_seats.items():
            alias = seat.get("copy_via", "").lower()
            if not alias or (seat != recipient_seat and (box["account"] != seat["shared_account"] or via != alias)):
                continue
            # The detached send recorder may still be saving this Message-ID.
            if age < 1:
                return None
            if seat["machine"] == self.me:
                return records.recorded_copy(digest, seat, self.s)
            from .cli import remote_command
            try:
                result = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                                         self.s["machines"][seat["machine"]],
                                         remote_command("recorded-copy", name, digest)],
                                        capture_output=True, text=True, timeout=10)
                return result.returncode == 0 and result.stdout.strip() == "yes"
            except (OSError, subprocess.TimeoutExpired):
                log.warning("Could not verify outgoing copy on %s", seat["machine"])
        return False

    def for_agent(self, box, account, msg, kind, after_minutes):
        """New mail, and a reply to an email no session sent, go to the agent it's addressed to, on the machine where that
        agent is running. Where it runs nowhere, the home machine gives the others time to take it, then starts a session."""
        age = age_minutes(msg)
        if age < after_minutes:
            return
        recipient = self.addressee(box, msg, include_inbound_seat=True)
        _, folder, seat = recipient
        copy = self.recorded_copy(box, msg["payload"]["headers"], seat, age)
        if copy is None:
            return
        if copy:
            self.settled.add(msg["id"])
            return
        if seat:
            if seat["machine"] == self.me:
                self.take(box, msg, kind, parent=None, recipient=recipient)
            elif self.home:
                self.check_waiting(box, account, msg, seat["machine"])
            else:
                self.settled.add(msg["id"])
        elif os.path.realpath(folder) in self.running:
            self.take(box, msg, kind, parent=None, recipient=recipient)
        elif not self.home:
            self.settled.add(msg["id"])
        elif age >= after_minutes + self.s["elsewhere_wait_seconds"] / 60:
            self.take(box, msg, kind, parent=None, recipient=recipient)

    def addressee(self, box, msg, *, include_inbound_seat=False):
        """(agent id, folder, optional standing seat) from the original recipients, then the delivery address."""
        headers = msg["payload"]["headers"]
        seats = self.inbound_seats if include_inbound_seat else {}
        sent_to = [a for _, a in getaddresses([sender.value(headers, name) or "" for name in ("x-gm-original-to", "to")])]
        for address in sent_to:
            seat = identity.inbound_seat_for_address(address, box, seats, self.s)
            if seat:
                return seat["agent_id"], seat["folder"], seat
            found = identity.agent_for_address(address, self.s)
            if found:
                return *found, None
        delivered_to = sender.value(headers, "delivered-to") or box["address"]
        seat = identity.inbound_seat_for_address(delivered_to, box, seats, self.s)
        agent_id, folder = identity.agent_from_address(delivered_to, box, self.s)
        if seat is None and agent_id == box["agent_id"]:
            seat = seats.get(box["account"])
        return (seat["agent_id"], seat["folder"], seat) if seat else (agent_id, folder, None)

    def hold(self, box, account, msg, verdict):
        """An email claiming to be the owner that failed the check. He hears once, at his real address, so a real email
        of his that we misjudged can't vanish in silence."""
        subject = sender.value(msg["payload"]["headers"], "subject")
        log.warning("%s %s: held back: %s", box["address"], msg["id"], verdict.reason)
        try:
            account.add_label(msg["id"], HELD)
            item = {"account": box["account"], "gmail_id": msg["id"], "reply_to": self.s["owner_addresses"][0]}
            system_email(item, f'An email claiming to be from you, "{clean_subject(subject)}", {verdict.reason}, so no agent '
                               f"was given it. If it was really you, write again from your usual address.")
        except Exception:
            log.exception("couldn't send the held-back note")

    def check_waiting(self, box, account, msg, owner):
        """A reply another machine owns. If that machine hasn't picked it up, the owner should hear why it's waiting."""
        if age_minutes(msg) < self.s["machine_off_minutes"]:
            return
        names = account.label_names(msg.get("labelIds", []))
        if RECEIVED in names or NOTED in names:
            self.settled.add(msg["id"])
            return
        headers = msg["payload"]["headers"]
        try:
            account.add_label(msg["id"], NOTED)
            item = {"account": box["account"], "gmail_id": msg["id"], "reply_to": sender.from_address(headers)}
            system_email(item, f"Your reply is waiting because the {owner} machine isn't picking up its mail. "
                               f"It will reach the agent when that machine is back.")
        except Exception:
            log.exception("couldn't send the waiting note")
        self.settled.add(msg["id"])

    def take(self, box, msg, kind, parent, recipient=None):
        headers = msg["payload"]["headers"]
        ref = records.ref_for(msg["id"])
        agent_id, folder, seat = recipient or self.addressee(box, msg)
        sent = records.load_sent(box["account"], parent) if parent else None
        item = {
            "ref": ref, "gmail_id": msg["id"], "thread_id": msg["threadId"], "kind": kind,
            "account": box["account"], "mailbox": box["address"], "subject": sender.value(headers, "subject"),
            "reply_to": sender.from_address(headers), "agent_id": agent_id, "folder": folder,
            "sent_id": parent, "reach": (sent or {}).get("reach"), "received_at": records.iso(),
            "attempts": 0, "next_try": records.iso(), "notified_at": None, "read_at": None, "answered_at": None,
            "warned": False,
        }
        if seat:
            item["inbound_seat_machine"] = seat["machine"]
        if kind == "reply" and not sent:
            item["kind"] = "unmatched"
        records.save_inbound(item)
        log.info("%s: %s for %s", ref, item["kind"], agent_id)
        try:
            self.account(box["account"]).add_label(msg["id"], RECEIVED)
        except GmailError as e:
            log.warning("%s: couldn't label it: %s", ref, e)

    # ----- telling the session -----

    def queue_pending(self):
        now = records.now()
        for item in records.all_inbound():
            if item["notified_at"] or item["read_at"] or item["ref"] in self.queued:
                continue
            if records.parse(item["next_try"]) <= now:
                self.queued.add(item["ref"])
                self.queue.put(item["ref"])

    def already_told(self, item):
        """True when this session has an unread email it was already told about: one read shows both."""
        sid = (item.get("reach") or {}).get("session_id")
        if not sid:
            return False
        return any(o["ref"] != item["ref"] and o["notified_at"] and not o["read_at"]
                   and (o.get("reach") or {}).get("session_id") == sid for o in records.all_inbound())

    def worker(self):
        while not self.stop.is_set():
            try:
                ref = self.queue.get(timeout=1)
            except queue.Empty:
                continue
            try:
                self.deliver_one(ref)
            except Exception as e:
                log.exception("%s: delivery failed", ref)
                self.after_failure(ref, f"delivery failed: {e}")
            finally:
                self.queued.discard(ref)

    def record_moves(self, moves, new_reach):
        """Follow a session move (such as `aim codex resume-fresh` minting a new thread id) across sent and waiting
        inbound records so retries and later replies reach the new session instead of cloning the old one again."""
        moved_ids = {old: new for old, new in moves if old and new and old != new}
        if not moved_ids:
            return

        def final_id(sid):
            seen = {sid}
            cur = moved_ids[sid]
            while cur in moved_ids and cur not in seen:
                seen.add(cur)
                cur = moved_ids[cur]
            return cur

        def updated(reach, old, new):
            ids = [i for i in reach.get("earlier_ids") or [] if i not in (old, new)] + [old]
            return {**reach, **{k: v for k, v in new_reach.items()
                                if k in ("herdr_session", "herdr_pane", "herdr_workspace", "herdr_tab") and v is not None},
                    "session_id": new, "earlier_ids": ids}

        with records.locked():
            if config.SENT.is_dir():
                for path in config.SENT.glob("*/*.json"):
                    rec = json.loads(path.read_text())
                    sid = (rec.get("reach") or {}).get("session_id")
                    if sid in moved_ids:
                        records.write(path, {**rec, "reach": updated(rec["reach"], sid, final_id(sid))})
            for item in records.all_inbound():
                sid = (item.get("reach") or {}).get("session_id")
                if not item["notified_at"] and not item["read_at"] and sid in moved_ids:
                    records.write(records.inbound_path(item["ref"]),
                                  {**item, "reach": updated(item["reach"], sid, final_id(sid))})

    def deliver_one(self, ref):
        item = records.load_inbound(ref)
        if item["notified_at"]:
            return
        if not item.get("inbound_seat_machine") and self.already_told(item):
            records.update_inbound(ref, notified_at=records.iso())
            log.info("%s: covered by an earlier notice", ref)
            return
        result = deliver.deliver(item, notice_for(item, self.s))
        log.info("%s: %s (%s)", ref, result.status, result.reason)
        changes = {}
        merged = None
        if result.reach or result.moves:
            cur = records.load_inbound(ref).get("reach") or {}
            merged = {**cur, **result.reach}
            if result.moves:
                ids = list(merged.get("earlier_ids") or [])
                for old, _ in result.moves:
                    if old and old != merged.get("session_id") and old not in ids:
                        ids.append(old)
                merged["earlier_ids"] = ids
            changes["reach"] = merged
        if result.status == "delivered":
            changes["notified_at"] = records.iso()
        if changes:
            records.update_inbound(ref, **changes)
        if result.moves and merged:
            self.record_moves(result.moves, merged)
        if result.status != "delivered":
            self.after_failure(ref, result.reason)

    def after_failure(self, ref, reason):
        item = records.load_inbound(ref)
        attempts = item["attempts"] + 1
        minutes = 5 if attempts < FAILURE_NOTE_AFTER else 60
        records.update_inbound(ref, attempts=attempts, last_error=reason,
                               next_try=records.iso(records.now() + timedelta(minutes=minutes)))
        if attempts == FAILURE_NOTE_AFTER:
            self.note(item, f"Your reply hasn't reached {self.who(item)} yet: {reason}. Still trying hourly.")

    @staticmethod
    def who(item):
        return (item.get("reach") or {}).get("agent") or item.get("agent_id") or "the agent"

    def note(self, item, text):
        try:
            system_email(item, text)
        except Exception:
            log.exception("%s: couldn't send a note", item["ref"])

    # ----- keeping the owner informed -----

    def warnings(self):
        limit = self.s["warn_minutes"]
        for item in records.all_inbound():
            if item["warned"] or item["answered_at"] or not item["notified_at"]:
                continue
            if not item["read_at"] and records.minutes_since(item["notified_at"]) >= limit:
                text = f"Your email reached {self.who(item)} {limit} minutes ago, but it hasn't opened it yet."
            elif item["read_at"] and records.minutes_since(item["read_at"]) >= limit:
                text = f"{self.who(item)} read your email {limit} minutes ago but hasn't answered yet."
            else:
                continue
            records.update_inbound(item["ref"], warned=True)
            self.note(item, text)

    def check_logins(self):
        """Once an hour on the home machine. A grant Google has revoked stops every agent using that account, and
        nothing else would say so. The owner hears once per login, and again only if it breaks again after a fix."""
        if not self.home or time.monotonic() < self.next_login_check:
            return
        self.next_login_check = time.monotonic() + LOGIN_CHECK_SECONDS
        dead = []
        for name in config.accounts(self.s):
            try:
                if identity.has_mailbox(name, self.s):
                    self.account(name).profile()
                else:
                    self.account(name).token()      # no Gmail to ask, so the login itself is the check
            except GmailError as e:
                if "invalid_grant" in str(e):
                    dead.append(name)
        path = config.DEAD_LOGINS
        told = set(json.loads(path.read_text())) if path.exists() else set()
        fresh = [n for n in dead if n not in told]
        records.write(path, dead)
        if fresh:
            alive = [b["account"] for b in self.boxes if b["account"] not in dead]
            log.warning("logins stopped working: %s", ", ".join(fresh))
            try:
                new_email(alive[0], self.s["owner_addresses"][0], "A Google login stopped working",
                          f"These Google logins stopped working, so agents can't use them: {', '.join(fresh)}. "
                          f"A password change usually does this. The fix is a new grant: see 'A new login' in the "
                          f"agent-email README.")
            except Exception:
                log.exception("couldn't send the login note")

    def relabel(self):
        """Machine labels that failed when the email was sent, scoped to watched mailboxes."""
        watched = {box["account"] for box in self.boxes}
        for rec in records.all_sent():
            if not rec.get("label_pending"):
                continue
            try:
                if rec["account"] not in watched:
                    continue
                self.account(rec["account"]).add_label(rec["gmail_id"], FROM_LABEL + self.me)
                rec["label_pending"] = False
                records.write(records.sent_path(rec["account"], rec["gmail_id"]), rec)
            except GmailError as e:
                log.warning("%s: label still failing: %s", rec.get("gmail_id"), e)
            except Exception:       # one bad label must never block queue_pending()
                log.exception("%s: label still failing", rec.get("gmail_id"))

    # ----- run -----

    def loop(self):
        while not self.stop.is_set():
            try:
                self.sweep()
            except Exception:
                log.exception("sweep failed")
            self.stop.wait(self.s["poll_seconds"])

    def run(self):
        log.info("listening on %s (%s): %d mailboxes", self.me, config.launchd_label(), len(self.watched()))
        threading.Thread(target=self.worker, daemon=True).start()
        self.loop()


def main():
    if os.environ.get("AGENT_EMAIL_HOME"):
        config.use(os.environ["AGENT_EMAIL_HOME"])
    config.LOGS.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(config.LOGS / "listener.log", maxBytes=5_000_000, backupCount=3)
    logging.basicConfig(level=logging.INFO, handlers=[handler, logging.StreamHandler()],
                        format="%(asctime)s %(levelname)s %(message)s")
    Listener().run()
