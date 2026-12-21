# How agent-email works

## The pieces

| Piece | What it does | Where |
| --- | --- | --- |
| `bin/gws-account` | The one Google command. Linked as `gws` and `gws-<account>`. Logs in from a grant file, adds the agent's name to the sender, and starts a send record | `~/.local/share/agent-email/` |
| `agent-email` | Agents send, read and reply. Also records sends, and runs the listener | `~/.local/bin/` |
| Listener | Watches mailboxes, checks the sender, works out which machine owns each email, and tells sessions to read | launchd or systemd service, one per machine |
| Skill | Teaches agents to send and to hold a conversation by email | `skills/agent-email/` |

Each machine keeps its own records in `~/.agent-email/`. Gmail is the only thing machines share.

## Sending

**The purpose.** `agent-email send` and `reply` require the agent to say what the owner will do with the email (`--for asked`, `read` or `problem`). Without `--for`, they print the choices and exit 2 without sending. `--for yes` and `--for nothing` likewise exit 2, explaining where the ask or update belongs instead. The choice is not recorded.

**The shape.** `agent-email send` and `reply` always send HTML, built by `compose.py` from the agent's light Markdown (or its own HTML): an optional label saying what kind of email it is, the body, and a sign-off with the sender's name. Plain text never goes out, because Gmail re-wraps it at about 69 characters on the way, so on a phone every line breaks twice (seen November 11, 2026 on every plain-text agent email in the owner's inbox). Lines inside a paragraph or list item are joined, a link alone on its line becomes a button, and the subject is collapsed to one line.

A send (`gmail +send`, `+reply`, `+reply-all`, `+forward`, `users messages send`, `users drafts send`) runs as a child so `gws-account` can record the Gmail ID. Pod document commands also run as children so the wrapper can check their results. Other commands that pass the wrapper's checks, including drafts and dry runs, go straight to `gws` via `exec`.

After a send, it starts `agent-email record` detached. That writes a send record with what approvals' delivery code needs: runtime, session id, working folder and Herdr pane, all read from the session's own environment. It then adds the label `agent-email/from-<machine>` to the sent email. The email has already gone by then, so nothing here can fail a send. A label that fails is flagged in the record, and the listener retries it.

A send with no session behind it, such as a script run by a scheduler, gets a record but no label.

**The sender line.** Inside an agent session, Gmail helpers on an owner account require an explicit `--from`, including drafts and dry runs. Mail addressed explicitly and solely to the owner may omit it. When an agent sends without `--from`, `gws-account` uses the name the session commits under to add `--from "<agent name> <mailbox>"` on shared mailboxes if the name is specific to the agent. For mail going solely to the owner, it can use the agent address configured on the owner account so the listener can receive the reply.

## Which machine owns a reply

Every listener reaches the same answer from what's in Gmail, so exactly one acts:

1. Take `In-Reply-To`, then `References` from its end, since that header lists the oldest message first. This finds the email he actually answered, and survives a changed subject, which splits the Gmail thread but keeps the headers.
2. Look each id up in the mailbox with `rfc822msgid:`. The nearest message with an `agent-email/from-<machine>` label names the owner.
3. That machine's send record names the session.

Where no message has a label, the reply waits 3 minutes and then goes to the mailbox's own agent, which is told it didn't send the email. That agent's mail, and a new email with no reply headers at all, belongs to the agent it's addressed to, on the machine where that agent is running: see [New mail](#new-mail).

**A machine that's off delays a reply; it never reroutes it.** A session can only resume on the machine it ran on, and another agent reading "Merge 9029" would have no idea what it refers to. After 30 minutes the home machine tells the owner the reply is waiting and why. Nothing ages out: the search runs from a fixed `start_time`, not a rolling window, so a reply is picked up however long its machine was off.

## The sweep

Every 30 seconds each listener runs one Gmail search per mailbox for mail from the owner's addresses that isn't yet read by an agent or held back. The home machine watches every mailbox. Others watch the mailboxes they have send records for, and those of the agents running on them right now: the agent's own, and the shared one that takes plus addresses for its folder. Outsiders' mail never comes back from this search unless it claims an owner address. The owner's own mailboxes are never searched, except for a configured plus address.

The list of mailboxes is read again at every sweep, so a login added or removed while the listener runs is watched or dropped without a restart. A mailbox that fails is logged and skipped. Nothing about one mailbox may stop the sweep, because delivery comes after it: on the night of November 6 a login removed while the listener ran stopped every sweep at its mailbox, and for nine hours nothing on that machine was delivered.

When a machine owns a reply, it writes the reply's record to disk first, then adds the `agent-email/received` label, then queues it. A restart finds pending records and queues them again.

## Telling the session

The input box gets one short fixed line, however long the email is:

```
[Email] Sam replied to "Project status". Read it: agent-email read EM-1a14d0ee
```

The email's own text never goes there. Typing long text into a terminal is fragile, and attachments can't go that way at all. The agent reads the email itself, which also proves it opened it.

Finding the session is approvals' `router.deliver`, imported rather than copied. **A pod member is its tab** (approvals' `pods.py`, which reads the pods' own `./pod list`): the send record keeps which pod and which copy's tab the sending session ran in, and a reply goes to whatever session runs in that tab now, whoever started it again (its pod, a move to another account, a fresh session typed in by hand, a new tab). With nothing running in its tab the reply waits, retried as a failure is and noted to the owner after three tries, and nothing is resumed or started: a session opened anywhere else would be a second copy of the member, outside its tab. A second copy of its role and a chat opened in its folder share its folder and get none of its replies. `agent-email read` and `inbox` in the session in its tab show what its earlier sessions were sent. It checks the transcript first, so a restart can't send twice. It looks for the session in its recorded pane and then in every pane, types the line, and confirms it in the transcript. Any other closed session is resumed in a new Herdr tab (`aim claude resume`, `aim codex resume-fresh` or `agy --conversation`). For Claude it also skips a session stopped at a usage limit and follows moved copies and continuations. Codex and Antigravity sessions get the open and closed cases.

A failure retries after 5 minutes, then hourly after three failures, with one note to the owner.

If a session already has a notice it hasn't acted on, a second reply doesn't send another: one `agent-email read` shows everything waiting for that session.

**A session that isn't a pod member, started again with none of the old one's history,** isn't a moved copy or a continuation, so delivery can't tell it is the same agent, and a reply to the old session's email would resume the old session beside it. A pod restored from a save starts every member that way (November 8, 2026). So whatever restarts the agent runs `agent-email repoint <old> <new>` on the machine where the new session runs: every send record there naming the old session, and every reply it hasn't been told of yet, then names the new one (its folder and pane read from the running session), with the old id in `earlier_ids`. It refuses when the new session isn't running there or the old one still is. psbrain's `./pod restore` still runs it for each restored member, beside approvals' `approvals repoint`; for a pod member it finds nothing to do that the tab hasn't already.

## New mail

A new email is an instruction to an agent, so it goes where that agent is working. Agents run on different machines, and sending all their new mail to the home machine started a second copy of the agent there, without the work the first one had open.

**The machine where the agent is running takes it straight away.** "Running" means a Claude session on that machine whose working folder is the agent's folder: one of the folders in an agent repository's `.agent-identities.json`, or a configured mailbox's. A session in the user's home directory never counts, because a machine without the agent's repository uses that directory in place of the agent's folder. The machine writes the record and adds the `agent-email/received` label, as for any reply it owns.

**Where the agent is running nowhere, the home machine takes it,** 90 seconds on (`elsewhere_wait_seconds`), unless the label shows that another machine took it. That gives every listener three passes to see the email.

Either way, a pod member's new email goes to the member in its tab, its first copy's if several run, and waits while nothing runs there. Any other agent's goes to the one Claude session in the agent's folder on that machine, if there is exactly one. Otherwise a new session starts there, in a workspace of its own labeled `email-<agent>`, and its id is saved before the notice goes in, so a retry doesn't start a second one.

Two machines running the same agent at once could both take the same email if they look within the same few seconds. Each checks the label first, which closes most of that gap.

### Standing seats

A mailbox can set `inbound_seat` to route new mail and replies without a known sender to a standing agent. This setting lives inside the mailbox entry:

```json
{
  "inbound_seat": {
    "agent_id": "finance-lead",
    "folder": "~/standing/finance",
    "machine": "server",
    "aliases": ["finance-specialist"],
    "copy_via": "archive@example.org"
  }
}
```

The assigned machine watches the dedicated mailbox and the shared mailbox selected by its existing folder rule. It takes new and unmatched mail for the seat even when the session is closed. Mail to the seat's old name or its plus address reaches the same seat. The shared mailbox can identify those recipients from `X-Gm-Original-To`.

The notice waits until exactly one session is running from the configured folder in a Herdr pane. Delivery uses the folder's real path and the process already running there. It never starts or resumes a session for a standing seat. Replies with a known sender still go to the session that sent their email. Sending accounts and grants still come from the existing sender settings.

### Copies of recorded sends

A standing seat can specify `copy_via`, an alias that forwards copies to its shared mailbox. This setting gives the seat no mail addressed to the alias. For new or unmatched mail through that alias or directly to the seat, the listener gives the detached recorder the first minute to save the send. It asks the configured machine whether the Message-ID digest matches an owner-account send recorded by that seat. The launcher’s seat name follows the session across directory changes. Only records without a seat name use the sending folder. The lookup sends only the mailbox key and digest. A match skips the copy. A missing record, missing header or unavailable machine leaves the usual route intact. Replies with a known sender keep that sender. The recorder saves the digest from metadata it already reads after sending. Older records have no digest. The home listener uses the usual waiting notice if the assigned machine stops picking up seat mail.

## One shared mailbox

Only the configured mailboxes have Gmail. An agent's own Google login is a login only, so nobody pays for an inbox it doesn't read, and a new agent needs no setup here. It sends from its folder's mailbox under its own name. Google routes mail for its address (`<agent>@<agent_domain>`) into a shared mailbox, and the listener gives each email to the agent it was sent to, reading that from `X-Gm-Original-To`, which Google adds when it reroutes, and from the To line, which it leaves alone. A reply to an email an agent sent from its own address, before this, has no machine label in the shared mailbox, so it reaches that agent the same way. `gws-<account> gmail` refuses with a pointer to `agent-email`, because Google's own error doesn't say where the mail went. The login check asks such an account for a token rather than a mailbox profile. Settings are read again every pass, so a change reaches a running listener within one pass.

## An email that reached the wrong agent

He sometimes writes to the shared mailbox, or to one agent, about another's work. `agent-email handoff EM-... <agent>` makes it that agent's email: on the machine where that agent is running (asked over ssh), or the home machine if it runs nowhere, the email's record is written again for that agent and delivered like new mail, and the old record goes. The agent reads it as its own, and its answer goes in his thread, so his next reply comes back to it.

For a standing seat, handoff accepts its current name or any configured alias and sends the record to its assigned machine even when the session is closed.

## Answering

When it answers a message from the owner, `agent-email reply` stays in the thread and keeps everyone on the email it answers, as a reply-all does: the owner's address first, then that email's other To recipients in To and its Cc's in Cc, read from the email itself when the agent answers. The agent's own addresses come off: the mailbox it sends from, and the address his email reached it at, such as a plus address. So he decides who hears an answer by how he writes. A reply-all on a thread with several people gets an answer to all of them, and a reply to the agent alone gets an answer to him alone. `agent-email read` names whoever else is on his email, so the agent knows who it is writing for.

An agent can also reply to a sent ref from `agent-email sent`, which lists its 20 most recent sends from this machine across sessions. The reply uses the original mailbox, keeps the original To and Cc recipients except the address in the original From header, and is recorded as a send from the current session so the owner's answer comes back to that session.

Another agent's mailbox on the thread gets the answer like anyone else, and nothing follows from it, because only mail from the owner reaches a session. Notes from the system go only to him.

## How we know it's you

The sessions this reaches run with full permissions, so `src/agent_email/sender.py` is the line between the owner and everyone on the internet.

A From line proves nothing, and domains with no DMARC policy get forged mail delivered. A passing signature from the owner's domain isn't enough either: a Google Group re-signs a stranger's mail with that domain and keeps the stranger's From line, so forged mail sent to a public group address arrives looking signed.

An email counts only if all of this holds:

- Its From is exactly one address, and it's one of `owner_addresses`.
- Google's own `Authentication-Results`, the topmost one, shows SPF passing for an envelope sender that is exactly one of those addresses. A group's envelope is `group+bounce@...`, so group mail fails here. A sender can write its own copy of that header, but Google's is added above it.
- That header shows a passing DKIM signature from the From address's own domain, or from the Google signing domain of one of the owner's domains.
- It has no mailing-list headers.
- It isn't an auto-reply, so a vacation responder never reaches an agent.

A plus address on the owner's own mailbox has no such header, because the mail never leaves it. The proof there is Gmail's Sent label on his own account.

Mail that fails is ignored and logged. If it claims to be the owner, he gets one note at his real address, so a real email of his that was misjudged can't vanish in silence.

Forwarded text inside his email isn't his. `agent-email read` marks where it starts and says to treat it as information, and the skill teaches why.

The check stops outsiders, not the owner's own agents, which hold his grants and could send as him.

## Keeping the owner informed

Silence reads as handled, so silence has to mean that. The agent's own answer is the receipt, and there are no delivery emails. He hears from the system only when something's wrong:

- an agent hasn't opened his email, or hasn't answered, 15 minutes on;
- delivery failed three times;
- a machine has been off with his reply for 30 minutes;
- mail claiming to be him failed the check;
- a login stopped working: the home machine checks every account once an hour.

## Logins

Each account has a grant file, and `gws-<account>` uses it with a token cache in `~/.config/gws-agents/<account>/`. It never touches the keychain, which is locked over ssh and from scheduled jobs. An account with no grant refuses to run rather than falling through to another identity, and a path that never exists stops gws falling back to the machine's gcloud login.

A company's own workspace (`~/.agent-email/<company>/`) is chosen by `AGENT_EMAIL_HOME`, else by the folder the command runs in. A pod seat often works in a folder that belongs to no company, such as its own scratch folder; it still carries the Pod Base site it was launched for in `POD_DASHBOARD_URL`, so when no folder matches, the workspace whose `pod_dashboard_url` names that site is used. Without that, a second company's seat working in scratch got the main workspace's settings and could neither read its own mailbox nor send from it.

For bare `gws sheets`, `slides`, `docs` and `drive`, the pod launcher passes `PD_GWS_WORKSPACE`, `PD_GWS_SEAT`, `PD_GWS_ROLE` and `PD_GWS_VERSION=1`. The wrapper reads `gws-documents.json` next to the workspace's `config.json` on every call. An exact seat entry wins over its base role, and an optional `default` names the account for any seat the map doesn't list. Existing sessions can use their interactive or owner seat and desktop sessions can use `PD_GWS_HOME=<workspace>/<seat>`. Optional aliases map older names to seats. The CLI receives the original arguments.

```json
{"version":"1","workspace":"example","roles":{"growth-lead":"chief"},"aliases":{"old-name":"growth-lead"}}
```

If a pod document command fails with JSON error code 401, 403 or 404, the wrapper runs the same arguments once with the workspace's default owner grant, if it exists. An empty `gws drive files list` also triggers an owner search. If that search fails or finds zero files, the wrapper returns the seat's empty result. If both accounts fail on a refused command, it prints both responses and returns the seat's exit code. When the owner retry supplies the result, the wrapper reports the account on stderr and appends a best-effort entry to `~/.agent-email/logs/gws-owner-retry.log`.

`gws auth login` is refused through these commands. A new grant is made and exported separately (see the README).
