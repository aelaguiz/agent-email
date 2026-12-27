# How agent-email works

## The pieces

| Piece | What it does | Where |
| --- | --- | --- |
| `bin/gws-account` | The one Google command. Linked as `gws` and `gws-<account>`. Logs in from a grant file, adds the agent's name to the sender, and starts a send record | `~/.local/share/agent-email/` |
| `agent-email` | Agents send, read and reply. Also records sends, and runs the listener | `~/.local/bin/` |
| Listener | Watches mailboxes, checks the sender, works out which machine owns each email, and tells sessions to read | launchd or systemd service, one per machine |
| Skill | Teaches agents to send and to hold a conversation by email | `skills/agent-email/` |

Each machine keeps its own records in `~/.agent-email/`. Gmail is the only thing machines share, apart from a few short messages over ssh: an email passed to the machine its agent runs on, and [a mailbox Google has closed](#when-google-closes-a-mailbox).

## Sending

**The purpose.** `agent-email send` and `reply` require the agent to say what the owner will do with the email (`--for asked`, `read` or `problem`). Without `--for`, they print the choices and exit 2 without sending. `--for yes` and `--for nothing` likewise exit 2, explaining where the ask or update belongs instead. The choice is not recorded.

**The shape.** `agent-email send` and `reply` always send HTML, built by `compose.py` from the agent's light Markdown (or its own HTML): an optional label saying what kind of email it is, the body, and a sign-off with the sender's name. Plain text never goes out, because Gmail re-wraps it at about 69 characters on the way, so on a phone every line breaks twice (seen November 11, 2026 on every plain-text agent email in the owner's inbox). Lines inside a paragraph or list item are joined, a link alone on its line becomes a button, and the subject is collapsed to one line.

A send (`gmail +send`, `+reply`, `+reply-all`, `+forward`, `users messages send`, `users drafts send`) runs as a child so `gws-account` can record the Gmail ID. Pod document commands also run as children so the wrapper can check their results. So does any other Gmail command that asks Google something, so the wrapper can see a refusal. Everything else that passes the wrapper's checks, including dry runs and `+watch`, goes straight to `gws` via `exec`.

After a send, it starts `agent-email record` detached. That writes a send record with what approvals' delivery code needs: runtime, session id, working folder and Herdr pane, all read from the session's own environment. It then adds the label `agent-email/from-<machine>` to the sent email. The email has already gone by then, so nothing here can fail a send. A label that fails is flagged in the record, and the listener retries it.

A send with no session behind it, such as a script run by a scheduler, gets a record but no label.

**The sender line.** Inside an agent session, Gmail helpers on an owner account require an explicit `--from`, including drafts and dry runs. Mail addressed explicitly and solely to the owner may omit it. When an agent sends without `--from`, `gws-account` uses the name the session commits under to add `--from "<agent name> <mailbox>"` on shared mailboxes if the name is specific to the agent. For mail going solely to the owner, it can use the agent address configured on the owner account so the listener can receive the reply.

## Which machine owns a reply

Every listener reaches the same answer from what's in Gmail, so exactly one acts:

1. Take `In-Reply-To`, then `References` from its end, since that header lists the oldest message first. This finds the email he actually answered, and survives a changed subject, which splits the Gmail thread but keeps the headers.
2. Look each id up in the mailbox with `rfc822msgid:`. The nearest message with an `agent-email/from-<machine>` label names the owner.
3. That machine's send record names the session.

Where no message has a label, the reply waits 3 minutes and then goes to the role its address or mailbox belongs to, whose agent is told it didn't send the email. That mail, and a new email with no reply headers at all, belongs to the machine where that role's agent is running: see [Mail belongs to a role](#mail-belongs-to-a-role).

**A machine that's off delays a reply; it never reroutes it.** Only that machine's record says who sent the email he answered. After 30 minutes the home machine tells the owner the reply is waiting and why. Nothing ages out: the search runs from a fixed `start_time`, not a rolling window, so a reply is picked up however long its machine was off.

## The sweep

Every 30 seconds each listener runs one Gmail search per mailbox for mail from the owner's addresses that isn't yet read by an agent or held back. The home machine and any machine with one of the company's agents running on it watch every mailbox, since mail for any role can come into a shared one. Others watch the mailboxes they have send records for. Outsiders' mail never comes back from this search unless it claims an owner address. The owner's own mailboxes are never searched, except for a configured plus address.

The list of mailboxes is read again at every sweep, so a login added or removed while the listener runs is watched or dropped without a restart. A mailbox that fails is logged and skipped. Nothing about one mailbox may stop the sweep, because delivery comes after it: on the night of November 6 a login removed while the listener ran stopped every sweep at its mailbox, and for nine hours nothing on that machine was delivered.

When a machine owns a reply, it writes the reply's record to disk first, then adds the `agent-email/received` label, then queues it. A restart finds pending records and queues them again.

## When Google closes a mailbox

A mailbox that is downloaded or used too much is refused with a 429 that says `Retry after <time>`, usually 15 minutes on, and asking sooner starts that wait over. The limit is the mailbox's, shared by every program on every machine. On December 26, 2026 one other program used up a day's downloads, and eleven listeners asking every 30 seconds helped keep the mailbox closed.

So the time Google gives is kept in `~/.agent-email/google-waits/<account>.json`, and everything here reads it before asking: the listener, every `agent-email` command and `gws-<account> gmail` (which exits 75 and says when to try again). Being on disk, it survives a restart. It is for the whole machine, since two workspaces can hold the same login. The machine that was refused also tells every machine in `machines` over ssh (`agent-email hold`), because if each waited from its own refusal, the last one to ask would keep starting the wait over for the rest. A machine that can't be reached finds out by asking once.

Other mailboxes, and Drive, Docs and Sheets, carry on. Mail keeps arriving at Google meanwhile and is picked up on the first pass afterward. A limit on sending alone, which Google marks `(Mail sending)`, stops nothing else. `agent-email doctor` and `accounts` say Google is limiting the mailbox, not that a login failed. Deleting the file ends a wait early on that machine.

## Telling the session

The input box gets one short fixed line, however long the email is:

```
[Email] Sam replied to "Project status". Read it: agent-email read EM-1a14d0ee
```

The email's own text never goes there. Typing long text into a terminal is fragile, and attachments can't go that way at all. The agent reads the email itself, which also proves it opened it.

Typing into a session is approvals' `router.deliver`, imported rather than copied. It checks the transcript first, so a restart can't send twice, types the line, and confirms it in the transcript.

Who gets it is Pod Base's to say. A send record keeps the role the email was sent from and the agent that sent it. A reply goes to whoever is in that role now, and an email no role sent goes back to the agent that sent it. That agent's session is the one on this machine that Pod Base started with its number (`PD_OWNER_MEMBER`) for this company's site. It is told there and nowhere else: with no session running the reply waits, retried as a failure is and noted to the owner after three tries, and nothing is resumed or started, since that would be a second copy of the agent. `agent-email read` and `inbox` show what was sent to the role or to the agent's earlier sessions.

A session Pod Base didn't start, such as one the owner opened himself, is found by its session id, in its recorded pane and then in every pane. A closed one is resumed in a new Herdr tab (`aim claude resume`, `aim codex resume-fresh` or `agy --conversation`). For Claude it also skips a session stopped at a usage limit and follows moved copies and continuations. Codex and Antigravity sessions get the open and closed cases.

A failure retries after 5 minutes, then hourly after three failures, with one note to the owner.

If a session already has a notice it hasn't acted on, a second reply doesn't send another: one `agent-email read` shows everything waiting for that session.

**A session of the owner's, started again with none of the old one's history,** isn't a moved copy or a continuation, so delivery can't tell it is the same work, and a reply to the old session's email would resume the old session beside it. Whatever restarts it runs `agent-email repoint <old> <new>` on the machine where the new session runs: every send record there naming the old session, and every reply it hasn't been told of yet, then names the new one, with the old id in `earlier_ids`. It refuses when the new session isn't running there or the old one still is. An agent Pod Base starts needs none.

## Mail belongs to a role

A mailbox entry names a role by its address in Pod Base, and nothing here says who is in it. An email names its role by where it was sent: a role's own mailbox, `<role>@<agent_domain>`, or a plus address on a shared mailbox. Mail that names none is for the mailbox's own role. When it arrives, the listener asks Pod Base who is in that role (`pd role <address>`), so when a new agent takes a role its mail follows with nothing changed here.

**The machine where that agent is running takes it straight away.** It writes the record and adds the `agent-email/received` label, as for any reply it owns.

**Where the agent is running nowhere, or nobody is in the role, the home machine takes it,** 90 seconds on (`elsewhere_wait_seconds`), unless the label shows that another machine took it, and holds it. Each try asks Pod Base again. When the agent turns up on another machine the email is passed there over ssh. The owner hears once, after three tries, that it is still waiting and why.

With Pod Base not answering, nobody is guessed at: the email stays in the mailbox and the next sweep asks again.

### Copies of recorded sends

A role's mailbox can specify `copy_via`, an alias that forwards copies to the shared mailbox. This setting gives the role no mail addressed to the alias. For new or unmatched mail through that alias or directly to the role, the listener gives the detached recorder the first minute to save the send. It then asks each machine whether the Message-ID digest matches an owner-account send it recorded for that role, whichever agent was in it. The lookup sends only the role and the digest. A match skips the copy. A missing record, missing header or unavailable machine leaves the usual route intact. Replies with a known sender keep that sender. The recorder saves the digest from metadata it already reads after sending. Older records have no digest.

## One shared mailbox

Only the configured mailboxes have Gmail. Any other role's Google login is a login only, so nobody pays for an inbox it doesn't read, and a new role needs no setup here. It sends from its folder's mailbox under its own name. Google routes mail for its address (`<role>@<agent_domain>`) into a shared mailbox, and the listener gives each email to the role it was sent to, reading that from `X-Gm-Original-To`, which Google adds when it reroutes, and from the To line, which it leaves alone. `gws-<account> gmail` refuses with a pointer to `agent-email`, because Google's own error doesn't say where the mail went. The login check asks such an account for a token rather than a mailbox profile. Settings are read again every pass, so a change reaches a running listener within one pass.

## An email that reached the wrong agent

He sometimes writes to the shared mailbox, or to one role, about another's work. `agent-email handoff EM-... <role>` makes it that role's email: on the machine where its agent is running (asked over ssh), or here, waiting, if it runs nowhere, the email's record is written again and delivered like new mail, and the old record goes. The agent reads it as its own, and its answer goes in his thread, so his next reply comes back to that role. One agent's number (`M-...`) in place of a role reaches that agent only.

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

A company's own workspace (`~/.agent-email/<company>/`) is chosen by `AGENT_EMAIL_HOME`, else by the folder the command runs in. An agent often works in a folder that belongs to no company, such as its own scratch folder; it still carries the Pod Base site it was launched for in `POD_DASHBOARD_URL`, so when no folder matches, the workspace whose `pod_dashboard_url` names that site is used. Without that, a second company's agent working in scratch got the main workspace's settings and could neither read its own mailbox nor send from it.

For bare `gws sheets`, `slides`, `docs` and `drive`, the login is the role's. The launcher gives each session its role's address (`PD_OWNER_SEAT`) and its company (`PD_GWS_WORKSPACE`), and the wrapper reads `gws-documents.json` next to the workspace's `config.json` on every call. `roles` holds the roles with a login of their own and `default` is everyone else's. A role's login and its own mailbox work only for the agent Pod Base says is in the role now. A session a person opened as a role carries it in `POD_INTERACTIVE_AS` or `PD_GWS_HOME=<workspace>/<role>`. The CLI receives the original arguments.

```json
{"workspace":"example","default":"chief","roles":{"cfo":"money"}}
```

If a pod document command fails with JSON error code 401, 403 or 404, the wrapper runs the same arguments once with the workspace's default owner grant, if it exists. An empty `gws drive files list` also triggers an owner search. If that search fails or finds zero files, the wrapper returns the first empty result. If both accounts fail on a refused command, it prints both responses and returns the first exit code. When the owner retry supplies the result, the wrapper reports the account on stderr and appends a best-effort entry to `~/.agent-email/logs/gws-owner-retry.log`.

`gws auth login` is refused through these commands. A new grant is made and exported separately (see the README).
