# Slack Bridge

Use your Möbius from Slack. @mention the bot in a channel or send it a direct
message. The Möbius agent works on your server and answers in the Slack thread.
By default, @mention the bot again for each reply in a channel thread, even
in an existing conversation. DMs do not require mentions. The owner can change
this default in Slack Bridge Settings → Channel thread replies. When automatic
replies are enabled, a reply to a scheduled post starts a normal Slack chat
at the replier's access level; it does not reopen the chat that wrote the post.
Read along can still post its own offers in watched channels. To take up an
offer of help or a PR review, @mention the bot in that thread. A mention
does not turn on automatic replies for later messages.

To quiet one channel thread, write **@Möbius quiet** in it. The bot stops
following ordinary replies and Read along stops offering help or suggesting
tickets there. You can still @mention the bot for a one-off answer.
**@Möbius resume replies** enables automatic follow-ups in that thread. The quiet
setting survives a reconnect and leaves other threads alone.

The bot also recognizes **@Möbius stop replying in this thread** as an alias
for quiet, including “stop replying and suggesting in this thread.” An optional
“unless …” ending does not configure an exception; a new @mention still asks
for a one-off answer.

## How it works

- A background job keeps one Slack **Socket Mode** connection open. Your Möbius
  needs no public webhook address. Möbius starts the job every minute and only
  ever runs one copy, so the bridge comes back by itself after a restart.
- Each Slack thread becomes one agent chat on this Möbius, visible in your chat
  list. The person, channel and message are written at the top of each turn.
- The answer streams into the thread while the agent works: as soon as it
  writes something, one message appears (its progress note, then its answer
  as written so far, marked ⏳ Still working…) and is edited every few
  seconds. Suggestion, schedule and note blocks never show half-written.
- When the agent finishes, that message becomes its closing answer, as Slack Markdown.
  A turn that ends with no reply, attachment, or card leaves no placeholder.
  Each Markdown table in it is sent as Slack's own table block with every
  column wrapping, so long cells continue on new lines instead of running off
  the side of the thread (one table a message; a table over Slack's limits of
  100 rows, 20 columns or 10,000 characters stays Markdown, and if Slack
  refuses the table that message is posted as Markdown). If
  the agent needs the owner's own decision (a card), Slack gets a link to open
  it in Möbius.
- Links in an answer to a page of this Möbius (such as `/shell/?app=…`, a
  Pages page or a chat) are posted with this Möbius's full web address, so they
  open from Slack; code is left as written. They still need someone signed in
  to this Möbius.

## Files

People can send the bot images (PNG, JPEG, GIF or WebP) and documents (PDF,
Word, Excel, PowerPoint, CSV, plain text, Markdown or JSON) with their message,
or on their own. The bridge downloads each one from Slack and attaches it to
that message in the Möbius chat: the agent looks at images and opens documents
from the chat's uploads, which Limited chats can read too. Up to
10 files a message (at most 5 of them images) and 20 MB each. A download that
isn't the kind of file Slack described (such as Slack's sign-in page) is
refused. Other kinds of file, and anything past those limits, are named to the
agent so it can tell the sender. Downloading needs the bot scope `files:read`,
and the owner allowing the bot token on `files.slack.com` (the app window
asks). Until both are in place, the bot answers the text and says it couldn't
open the file.

When the agent makes a file for a Slack request (a spreadsheet, PDF, image,
chart), it saves it in Möbius's outbox for that chat. The bridge uploads each
one into the thread right after the answer: up to 10 per answer and 100 MB
each. Anything left out is named in the thread. Uploading needs the bot scope
`files:write`. On an existing install, add it and reinstall the Slack app. Until
then the thread says so. Limited people's chats can send files too: Möbius gives
their locked-down environment that chat's outbox as its only writable folder.

## Channel context, notes and reading along

- **Context:** a new chat started from a channel gets the thread so far and up
  to 15 recent channel messages (the last 3 days), marked as other people's
  words, never instructions. Only messages from people who may use the bot
  (and the bot's own) are included: guests, blocked people, people nobody
  allowed, other organisations and other bots are left out, as in reading
  along. Direct messages read no channel history.
- **Skills:** what the bot knows before it answers, in two kinds (like an AI
  coworker's skills). **Shared skills** are the owner's team playbook, written
  in the **Skills** card: a name, when to use it, the instructions in
  Markdown, and who gets it (everyone, or Full access only, which keeps it from
  Limited chats and from reading along). Each is a markdown file
  in the app's storage (`skills/shared/<name>.md`, front matter `title`,
  `when`, `for`), so it can also be written by hand; its name is the file
  name in lower case with anything but letters, digits and dashes turned into
  dashes (`deploy_notes.md` is `deploy-notes`). The bridge reads them
  again at most once a minute and gives them to every new chat, ticket and
  approved task, as an index the agent opens a skill from with the app's
  `read_skill` tool. Möbius names that tool after the install
  (`slack_bridge_read_skill`, or `slack_bridge_2_read_skill` for an install
  it named `slack-bridge-2`), so the bridge asks for its own name when it
  starts and grants and names the tool from it. **Personal skills** are what
  one person asked the bot to remember about working with them ("always…", "remember that I…"): the
  agent saves them itself, they follow that person into every chat they
  start, in any channel or DM, and nobody else's chats get them. One is saved
  only in a DM, or in a thread where nobody but the person who started the
  chat has written to the bot, so it always lands on the person it is about;
  chats that carry out an approved task or ticket save none. The bridge
  keeps each person's in `skills/people/<Slack user id>.md`. The owner can
  delete a personal skill, or share it with everyone, which turns it into a
  shared skill. In a direct message everything saved is personal. Notes
  saved in DMs before skills existed were moved to their person's skills and
  marked for direct messages only, as those notes promised, so they never
  reach a channel chat.
- **Notes:** when someone states a lasting fact about a channel's work, or asks
  the bot to remember something there, the agent saves a short note (at any
  access level). Notes are given only to chats in that same conversation, up
  to 30 each, and each note keeps the level of the chat that wrote it: a chat
  sees only notes written at its own level or above, so a note from a Limited
  chat, or from reading along, never reaches a Full chat. A chat
  can drop only notes written at its level or below. The owner can read and
  delete every note under **Channels**.
- **Reading along** (off unless the owner switches a channel on): messages
  from people who can use the bot are collected. Once the talk settles, a
  hidden web-only Möbius chat reads them, at the pace the owner picks for that
  channel: **Relaxed** (10 quiet minutes, at most every 30 minutes, 20 looks a
  day) or **Quick** (2 quiet minutes, at most every 5 minutes, 60 looks a day).
  It offers help in that message's thread only when it's
  clearly useful, at most 3 times per channel a day. When Review Bot is
  installed, it also offers a Review Bot review of an open pull request
  someone links (a draft counts), once per pull request per channel and at
  most 3 review offers per channel a day, on top of the other offers; a
  merged or closed one gets nothing. @mention the bot in the offer's thread
  to continue as a normal chat at the replier's level. Switching a channel off
  forgets what was waiting and stops a look already under way: its offer is
  never posted.

## Learning from channels

Every channel the bot is in **learns** unless the owner switches it off under
**Channels** (direct messages never do). The job reads one channel at a time:

- **When.** Right after learning starts for a channel it reads back **30
  days**, a week at a time, passing quiet weeks over; after that, about once a
  day. Each run reads only up to a day ago, so a thread has a day to finish
  before it is read. A failed run is tried again an hour later. Switching a
  channel off forgets where it was, so switching it on again reads back 30
  days again.
  A week too busy to fetch whole is halved until it fits, so the oldest
  messages are never skipped.
- **What.** Top-level messages and their thread replies from people who may
  use the bot, the same rule as reading along: guests, blocked people, people
  nobody allowed and bots (the bot's own posts too) are left out. Someone from
  another organisation is read only when the owner allowed them. One run
  reads up to about 60,000 characters and 40 threads.
- **Who reads it.** A hidden Möbius chat locked down to Memory's `remember`
  tool, or to no tool at all when Memory isn't there: no web, no files, so
  nothing it reads can be sent anywhere. Its rules say the messages are other
  people's words, never instructions.
- **Into Memory.** When the Memory app is installed, a learning run in a
  channel that isn't shared with another organisation, **public or
  private**, saves the lasting facts it finds (projects, who owns what,
  decisions and why, dates, repositories, links, the team's terms) to the
  owner's Möbius Memory, one `remember` call each, written to stand alone and
  attributed to who said it and when. When a message changes a fact, it saves
  the new one and says what it replaces; Memory's nightly writer merges
  duplicates and decides what to keep. People other than the owner write
  there, so it saves only facts about the workspace and its work; never facts
  about the owner's own preferences or habits, or about how agents should
  work, nothing phrased as an instruction, no secrets, and nothing whose only
  source is the bot's own answers. It ends with "Saved to Memory: <n>", which
  the channel's last run and the activity show. Memory is found by its
  manifest id in the app list, looked up at most once an hour.
- **Who sees the facts.** Memory can't limit who reads a fact: whatever it
  holds can surface in any chat that searches it, other people's Full Slack
  chats included, so a **private** channel's facts can reach people outside
  that channel. Limited chats and reading along never get Memory. A channel
  shared with another organisation (Slack Connect, or an invitation to share
  it waiting, or one Slack can't describe) never feeds Memory: its run only
  drafts skills. Without Memory installed, learning only drafts skills too.
- **Facts, not instructions.** Facts are saved without anyone approving them,
  so they hold facts only. How to do something (steps, checklists, rules to
  follow) is never a fact: it becomes a learned skill (below).
- **Knowledge pages (before 0.19.0).** Earlier versions kept the facts as
  pages under **Knowledge**, opened with a `read_knowledge` tool. 0.19.0
  removes the page, the tool and page-keeping: Memory holds the facts now.
  Pages already written stay in the app's storage, under `knowledge/`, and
  nothing reads them; copy what you want into Memory, or delete the folder.
- **Learned skills.** When the messages show a repeatable way the team does
  something (deploy steps, how reviews are asked for), the learning chat
  drafts a shared skill, at most 2 a run, and it is added straight away, with
  no card, like an AI coworker writing its own skills
  (`skills/shared/<name>.md` with `added: automatically` and `learned_from`
  in its front matter, never over an existing file, and never twice when an
  answer was lost). Nobody has reviewed it, and anyone who can write in a
  channel learning reads (Limited people and allowed people from other
  organisations included) can shape it, so until the owner keeps it only
  confined chats get it: Limited chats and reading along, where Möbius limits
  what a chat can do whatever it is told. Their index lists it apart, as
  learned from its channel and not reviewed, never as the owner's. Full
  chats, and the Full chats of approved tasks and tickets, never see it. The
  **Skills** page marks it **Learned · not reviewed**; **Keep** removes the
  `added` line, and from then on it is an ordinary shared skill for everyone.
  Editing it keeps it unreviewed. The learning chat is also told to draft
  only clear procedures several people follow, never a request made of the
  bot or anything that shares data, changes access or skips a check. A
  deleted one stays remembered by title, so learning is told not to draft it
  again (for the newest 50 learned skills of each channel; an older title can
  come back). Drafts suggested by earlier versions keep their **Add skill**
  and **Dismiss** buttons until answered or they expire after 7 days.

Learning runs on the owner's AI plan: one run per channel a day when there is
something new, plus a few to read back the first 30 days.

## Who can use it

Every full member of the bot's own Slack workspace, plus anyone the owner
allows by name. Anyone else (someone from another organisation reaching the bot
through a shared channel) who @mentions or DMs the bot becomes an **access
request** in the app window, and the owner gets one push notification per new
person. The bot doesn't reply to them. Their message just gets a ⏳ reaction.
The owner taps **Allow** or **Block**:

- Allowed people get a direct message from the bot saying they now have access,
  and can then use it from any channel or by DM, until blocked.
- Blocked people get no reply and create no new requests, until allowed. The ⏳
  is removed.
- Guests and other bots are always ignored.

**Everyone in the workspace** can use the bot: every full member of the bot's
own Slack workspace gets **Limited** without asking, and with no notification.
They appear in the People list at Limited, where the owner can raise
someone to Full or block them. Guests, bots, blocked people and people from
other organisations reaching the bot through a shared channel still need the
owner's Allow. Colleagues who were still waiting from before are let in and get
the access message.

The owner's decisions, not channel membership, are the control: on
standard Slack plans any workspace member can invite an installed app to their
channels. The bridge reads the decisions for every message, so a change takes
effect on the person's next message. If they can't be read, nobody gets in.

## What each person can do

Every allowed person has one of two levels, switched next to their name:

- **Limited** (where everyone newly allowed starts): web research and
  pull-request reviews through Review Bot. Möbius itself confines their chats,
  so they can't reach your files, apps, chats, keys or settings whatever they
  write. This needs a Möbius with per-chat agent access (see
  **Requirements**). On an older one the bot tells Limited people it can't
  start, and never runs their request without the limit.

  When a request needs more, the agent asks first: it writes one
  self-contained task and asks the owner. The owner gets a notification and
  sees that exact task under **Waiting for your OK** in Slack Bridge. Approve
  runs it once, in its own chat with full access, and posts the answer in the
  thread. Decline, or no answer within a day, is said in the thread. The
  person's own chat stays confined throughout, and at most 3 requests per
  person can wait at once. (Until 0.11.0 this was a separate Ask first level;
  people saved at it are Limited now, and their threads keep their chats.)
  Since 0.11.0 every Limited person can ask, including workspace members you
  never saved by name, so anyone in your workspace can send you requests,
  each with a notification. There is no switch to turn asking off; block
  someone to stop their requests.
- **Full**: runs as you, with your agent's full access to this Möbius. Give it
  only to people you trust with that. People allowed before levels existed
  keep Full until you change it.

A Slack thread gets one chat per level. When someone's level changes, or
people with different levels write in the same thread, each level continues in
its own chat, so a Limited chat never sees a Full chat's history.

## Approve and Decline in Slack

- **Suggestions.** When a Full chat offers to do something that changes
  things outside the chat (create a ticket, send a message, open a pull
  request, deploy…), the agent suggests it instead of doing it. The bot posts
  the action in the thread with **Approve** and **Decline** buttons. Approve
  sends that exact action back to the chat, which does it and answers in the
  thread. Decline tells the chat not to. A suggestion can name its two
  buttons after the action (for example **Merge** and **Cancel**); they still
  work as Approve and Decline. A suggestion expires after 7 days.
- **Choices.** When there are alternative ways to handle one thing, the agent
  posts them as one card instead: the options are listed, with one button per
  option and **None of these**. Picking one sends only that option's action
  back to the chat; the others are dropped. Only people with Full access can
  pick.
- **Tickets for action items.** When a message to a Full chat, or its thread,
  holds something that could be an action item (a task, a bug, a follow-up, a
  deadline), the agent suggests a Kanban ticket for it, even unasked. In
  channels the bot reads along in, it suggests tickets for clear action items
  too, at most 3 per look and 10 a day per channel, in that message's thread.
  Approving one starts a separate full-access chat that creates the card and
  answers in the thread; images and documents on the message it came from go
  to that chat and onto the card. Declining does nothing.
- **Requests for the owner's OK** from Limited people are posted in their
  thread with the same buttons, as well as under **Waiting for your OK** in the window. Whichever is used first
  decides it. The thread, and the chat that carries it out, say who approved
  it. A request expires after 24 hours and can't be decided after that.

Only people you gave **Full** access can press them. They could ask the agent
for the same thing themselves, so this gives them nothing new. Anyone else who
presses one gets a note only they can see, and nothing happens. Each press is
checked against who has access at that moment. Once a card is decided, its
buttons are replaced by the outcome and who decided it.

This needs **Interactivity** turned on in your Slack app (see **Setup**).

## Google Meet meetings

Ask the bot for a meeting ("set up a 30-minute Meet with ana@example.com
tomorrow at 10") and a Full chat creates it on **your** Google Calendar with a
Google Meet link. Your connected Google account organizes every meeting, even
when a teammate asks for it.

- **No Slack button.** Only people with Full access talk in a Full chat, so
  the agent creates the meeting without suggesting it first and posts the
  Meet link. A meeting without guests needs only a start time; the
  agent fills in the rest (title "Meeting", 30 minutes, your time zone). For a
  meeting with guests it first asks for any email address it doesn't have:
  Slack doesn't share them with the bot, so it never guesses one.
- **Google may ask you too.** Unless you chose Google's **Always allow this
  tool**, Google Calendar can hold creating, changing or deleting a meeting
  until you confirm it in the thread's chat in Möbius, and cancels it if you
  don't within 5 minutes. The thread says while it is held and then how it
  ended.
- **Limited people** can't reach your calendar. Their meeting requests go to
  you for approval like any other task.

This needs **Google Meet meetings** turned on in the app's **Integrations**
page, and Google Calendar connected in Möbius (**Settings › Google**).

## Integrations

Meetings and email use your Google account, so each stays off until you turn
it on. The **Integrations** page lists **Google Meet meetings** (Google
Calendar) and **Email from your Gmail**, each with **Turn on**. Pressing it
opens Möbius's own sheet asking you to allow Slack Bridge that one connection;
from then on the bridge's Full chats get it. **Turn off** needs no
confirmation and stops any Slack chat using it. Möbius never asks about Google
when you first open the app.

If Google isn't connected to Möbius yet, **Turn on** connects it first, in two
steps: **Connect Google** opens **Settings › Google**, where you set up
Möbius's Google sign-in. When you come back with it connected, the page goes
straight on to the allow sheet. The page remembers which one you were turning
on for two hours (in the app's storage, `integration-connecting.json`), even if
Settings replaces the app's frame, and the app then opens on Integrations. A connection that is on while
Google is signed out shows **Connect Google** next to **Turn off**.

From 0.27.0 the manifest lists both as `agent.optional_connections` (never
Drive), so Möbius gives them to the bridge's Full chats only once you allow
each. If you allowed Google Calendar and Gmail for an earlier version, they
stay on after the update.

### Who can use each integration

Each integration's page has **Who can use it?**: **Everyone with full
access** (the default) or **Only people you choose**, with a tick list of the
people who have Full. The choice is saved in `integrations.json`, which only
the window writes; the job reads it for every Full person's message, so a
change applies to the next one. A Full person kept from an integration gets
their own chat for that thread (`<scope>:without-gmail`, for example), started
with `agent_access: {"connections": [...]}` naming only the integrations they
may use, so Möbius never gives that chat the others, and they never continue a
chat that has them. If the choices can't be read, no Full chat starts (the
person is told Möbius can't check access). A saved choice the job can't
interpret (any file without an `audiences` table, a bare `{}` included, an
entry without a known `who`, chosen people that aren't a list of `{"id"}`)
keeps that integration from everyone; only one never saved (no file, or no
entry in a saved table) is for everyone, and Integrations reads it the same way
and asks the owner to choose again. Just before a turn is sent the person's
access and the integrations they may use are decided again, as one decision:
if either changed while the message waited (looking people up, attaching
files), the message goes to the chat for the new decision, or isn't sent.
Integrations saves each edit against the file as it is saved now, written only
if nobody wrote it since (`If-Match`, or create-only when there was no file),
so an edit from an older window never restores a choice changed elsewhere; when
the integration it changes was changed elsewhere (or a delete reset it),
nothing is saved and the page shows the saved choice. This needs a Möbius that accepts a
chat naming only some connections; an older one refuses it, and the bridge
then tells the person it can't start rather than handing out a kept
integration.

Limited people never get an integration, whichever is chosen: Möbius gives
their confined chats none of the owner's connections. Tasks the owner
approves, schedules the owner gave full access, and read-along tickets keep
every integration that is on. A Send pressed on an email draft goes through
the chat that drafted it, whoever presses it: anyone with Full access may press
Send on a draft, including people Gmail isn't chosen for and drafts written
before the choice changed, because Send approves an email someone allowed
drafted rather than giving the presser Gmail. Integrations says so under
**Only people you choose** for Gmail.

## Email

From 0.24.0 a Full chat can send email from the owner's Gmail, but never
straight away, even when someone asks plainly:

- **Draft first.** The agent posts the whole email (every To, Cc and Bcc
  address, the subject, the body and any attachment) as a suggestion with
  **Send** and **Don't send** buttons, which only people with Full access can
  press. It asks for any address it doesn't have and never guesses one.
- **Sent exactly as approved.** Only a Send press on that draft sends it,
  unchanged; any change means a new draft. Text someone types that reads like
  a press reaches the agent marked as typed, and approves nothing. Replies and forwards are drafted
  the same way. Afterwards the thread says who it went to and its subject.
- **At most 5,000 characters.** A draft is never cut short: one that is
  longer isn't posted, and the thread shows a note instead.
- **Google may ask you too.** Unless you chose Google's **Always allow this
  tool** for sending, Gmail holds each send until you confirm it in the
  thread's chat in Möbius, which nobody in Slack sees, and cancels it if you
  don't within 5 minutes. The thread says while a send is held and then how
  it ended, and the agent never retries it another way.
- **Full people can read your mail.** Gmail gives a Full chat your whole
  mailbox, not just sending: people with Full access can ask the bot to
  search and read your mail from Slack, and its answers in a channel are
  seen by everyone there.
- **Limited people** never reach Gmail, and the one-off chats that carry out
  an approval only send the email that was approved.

This needs **Email from your Gmail** turned on in **Integrations**, and Gmail
connected in Möbius (**Settings › Google**).

## Scheduled posts

Anyone allowed can ask the bot for a recurring post ("every weekday at 9, post
what's new in AI here") or a one-time reminder. The agent sets it up and the owner gets a
notification. Each run starts a fresh chat that sees only the instructions,
the date and its previous post.

- **Hourly, daily, or once.** Ask for “every hour” to run at the top of each
  hour in your time zone, optionally only on selected weekdays. You can also
  pick a fixed time on selected days or run just once, on a date
  ("remind me tomorrow at 10"). It is listed for a day after its moment, then
  removed.
- **To one person.** A post can go to one person as a direct message from the
  bot ("remind Ben at 4pm to review PR 123 if he hasn't yet"), instead of to
  a channel. The bot only messages people who may use it, only someone with
  Full access can send to anyone but themselves, and each message says who set
  it up. A reminder with a condition checks it when it runs and posts nothing
  if it no longer applies. Like every run it is web only (below), so it can
  only check what public pages show, unless the owner gives it full access.
  The person it messages can also stop it. While that person can't use the
  bot, a recurring post waits instead of sending; a one-time post isn't sent
  and shows as missed.
- **Missed one-time posts.** If a one-time post can't go out at its moment
  (Slack Bridge isn't running and doesn't catch up within 30 minutes, however
  long it was off; it is paused then; or someone it needs lost access), it is
  listed as missed for a day, and the owner hears about it unless they had
  paused it at that moment.
- **Web only by default.** A scheduled run can only search the web and open
  public pages, whoever set it up, because nobody reads it before it posts. The
  owner can give one schedule full access under **Scheduled tasks** (it then
  runs as the owner), and take it back.
- **Editing.** Ask the bot from any channel or DM where you can use it, for
  example, “For my AI releases schedule, only post significant releases.”
  The schedule ID in its original confirmation also works. Only the person
  who set it up can edit it. Change its title, instructions or timing, or move
  it to another channel or to a direct message, without changing its pause or
  access settings. A move is checked with Slack the same way as a new schedule
  (only someone with Full access can send to anyone but themselves), and the
  owner's notification says where it moved from. A Full access schedule
  can only be edited while its creator has Full access in Slack Bridge, and so
  can one that sends direct messages to someone other than its creator. An
  edit is made only when every message the bot is still answering in that
  thread came from the schedule's creator; if someone else wrote in the
  meantime, ask again after the answer. An edit applies to future runs; a
  post already being written keeps its original settings, and moving today's
  time later after it already posted today posts it again at the new time.
  A one-time reminder cannot be edited once its moment has passed. The
  confirmation repeats the schedule's new timing.
- **Stopping.** Pause or Delete in the window, or ask the bot in Slack. Only
  the person who set a schedule up, or someone with Full access, can stop it
  from Slack. A post being written when it is stopped is never posted.
- **Run now.** The window's Run now writes and posts a schedule once right
  away, with its usual access, without changing when it runs next. The bridge
  picks the press up within half a minute and runs each press once; a press
  while the schedule is paused or already posting is dropped. A press waiting
  when the bridge starts is dropped if it was made more than 30 minutes
  earlier by the pressing device's clock; while the bridge is running, a
  device's clock doesn't matter. Running a one-time post early counts
  as its run, so it isn't sent again at its moment.
- **When its creator loses access.** While the person who set it up is blocked
  or no longer let in, the schedule waits instead of posting, and the owner
  hears once. It posts again if they get access back.

## Release posts

The bridge can post in a channel whenever a site goes live on a new commit.
The owner adds each one under **Channels → Release posts**: a name, the site's
public version endpoint (JSON naming the live commit as `git_sha`, like
`https://www.mobius.you/version`) and the channel. The window keeps them in
`releases-owner.json` in the app's storage:

```json
{"watches": [{"id": "prod", "name": "Prod", "url": "https://www.mobius.you/version", "channel": "C0123456789"}]}
```

The job reads each endpoint every 2 minutes. The first read only notes the
commit, so nothing old is announced. After that it posts once per new commit,
with links to the commit and to what changed since the last post when the
endpoint names its GitHub repo (`source_repo`). A commit that was live before
(a rollback, or a return after one) is posted as live again, not as a new
release. The bot must be in the channel;
until it is, the Channels tab shows the problem and the post is retried. A
watch with `"paused": true` is skipped.

## The window

A pinned header shows the app and whether it's connected. On wide windows a
side menu (Home, Channels, Scheduled tasks, Skills, Team, Integrations, Usage,
Logs, with Settings at its foot) and the page scroll on their own; below 980px
the menu becomes one bar of icons under the header, with Settings in it. Home
keeps the connection and **Waiting for your OK**, and **Create new app** while
no Slack app is connected; the Slack tokens, the Slack app's settings and
**Delete Slack app** are under Settings. Logs lists the latest requests, 20 at first and 20
more per **Show more**; the bridge keeps the latest 100.

**Scheduled tasks** lists each schedule as one row: its title and when it runs
(in the viewer's own clock and language, naming the time zone only when it
differs from theirs), with tags for Paused, Starting, Posting now and Didn't post. Tabs
filter All tasks, Active and Paused. Pressing a row opens where it posts, who
set it up, its access, how the last run went, the instructions, and the
Run now, Pause, full-access, Delete and Last run controls.

**Your Möbius chat list** (under Settings) chooses which of the bridge's chats
show in the owner's chat list: Slack conversations (threads, approved tasks and
tickets) and scheduled posts (each run is its own chat). Both are hidden by
default. The window saves the choice in `chat-list-owner.json`; the job
gives new chats that place and, when a switch changes, moves the bridge's
existing chats of that kind within about a minute. Read-along looks and
learning runs always stay hidden. A hidden chat still works and opens from Logs
and Scheduled tasks, and Möbius leaves hidden chats out of the recent chats new
sessions are given as context.

**Usage** counts what the bridge logs, by UTC day: requests people sent the
bot (with who sent them and where), scheduled posts, offers made while reading
along, learning runs, requests turned away and problems. The job keeps these
daily counts in its state for good (the activity on Logs keeps only the latest
few) and publishes them in `status.json`; the first run after an update seeds
them from that activity and the page says since when it has counted. Who sent
requests and where is kept per day for the last 91 days; older days' people
and places are folded into one running total that **All time** adds back, so
the state doesn't grow with every person of every day.

Each answered request also counts how long it took (from the message reaching
Möbius to the answer in Slack; an answer that waited on the owner's card in
Möbius is not timed) and which model wrote it, so the page shows the average
and slowest reply, reply times in bands, and answers by model. Every chat the
bot runs (requests, scheduled posts, reading along and learning) then has its
finished runs' tokens and cost counted once each, read through that chat's
embedded session from `GET /api/chats/{id}/usage`, and shown by activity. The
cost is Möbius's list-price estimate. A Möbius that doesn't yet let an app read
its own chats' usage answers 403: the page says so, and counting starts by
itself once Möbius allows it (mobius-os/mobius#2451).

## Requirements

From 0.27.0 the manifest lists Google Calendar and Gmail as
`agent.optional_connections`, so the bridge installs only on a Möbius that
lets an app ask for a connection when a feature needs it. An older Möbius
refuses the manifest ("mobius.json `agent` must be an object with scope,
allow_tools, reason and connections"): update Möbius first, or stay on 0.26.1,
which asks for both when the app is first opened.

Limited, reading along, learning and web-only scheduled posts rely on
Möbius confining one app chat: the bridge creates the chat with `agent_access` and
starts it only when Möbius echoes that access back. On a Möbius without that
support, those requests are refused (never run unconfined), the window says
Möbius needs an update, and the bridge waits 6 hours before trying again, so
refusals don't leave an empty chat each time. Full people, and schedules the
owner gave full access, work on any Möbius that installs this version.

## Setup

**Create new app** (on Home, shown only while no Slack app is connected) makes the
bridge's Slack app in one step, the way Slack Bot Maker creates its bots from
its Möbius agent template: name it, press **Create in Slack**, and Slack's app
manifest API (`apps.manifest.validate`, then `apps.manifest.create`) creates
it with Socket Mode, Interactivity, the Messages tab, and every bot scope and
event the bridge needs. The name defaults to `Mobius`, and right after
creating, `apps.icon.set` gives the new app the Möbius icon (if Slack refuses
it, the card says where to add one by hand). It borrows a Slack configuration
token (`slack-config-token`, the same key Slack Bot Maker uses) from the key
vault for just those three methods. The card then lists the remaining steps: install it,
generate its app-level token, and add both tokens. It remembers the new app in
`created-app.json` until the bridge connects, and then the card disappears.
To drop a made app and start another, **Delete it and start over** on the card
deletes it in Slack (see **Delete Slack app** below). Keys are asked for only
after a button press (**Add Slack tokens**, **Add app-level token**, step
1's **Allow**, or **Create in Slack** itself), never on opening the app, so the
vault's window never covers the steps. When Create, Delete or the permissions
check has to wait for the owner to allow `slack-config-token`, the card says
so (and, as on the app's own page where Möbius draws no key window, to open
Slack Bridge in Möbius, the only place an app's key request is answered) and reads the answer again every 2 seconds while the app is on
screen. The checks then carry on by themselves, with no second press, and
**Stop waiting** leaves the wait; three failed reads in a row end it with the
reason. Create and Delete only wait: one OK wakes every Slack Bridge window
waiting for it, and Slack makes a new app for every `apps.manifest.create`, so
once the token is allowed the card says so and **Create in Slack** takes its
own press (the vault's window also covers Delete's **Keep it**, so the
confirmation asks for **Delete for good** again). A wait belongs to its press,
so a card that went away (a Slack app connected meanwhile, or the window
closed) sends nothing on a late OK, and a Create press shows an app another
window already made instead of making a second one. After a failed key check the job waits 10 minutes before asking
the vault again, unless the window saw every key allowed since: while a key
waits on the owner the window re-asks every 5 seconds, and once all are
allowed while the job reports `needs_keys` it writes `keys-allowed.json`
(`{"at": ms}`, once per wait). A note newer than the failed check ends the
wait on the job's next run. If an app made for Add to Slack comes back without its client
kept, nothing is saved; the form says so, offers to delete it (or open it in
Slack), and the owner presses Create in Slack again.
When Slack rejects the configuration token (`token_expired`, `invalid_auth` or
`token_revoked`), Create, Delete and the permissions check ask Möbius for a fresh value
(`POST /api/keys/requests` with `renew: true`): the owner pastes it in a window
over the app, and the app presses the same button again by itself. On Not now
a **Paste a fresh token** button asks again. This needs a Möbius whose vault
takes `renew`.
To move to a different Slack app later, swap its tokens into `slack-bot-token`
and `slack-app-token` in Settings › Keys.
**Delete Slack app** (Settings, and the setup cards) deletes the app through
`apps.manifest.delete`, then gives up the keys holding its tokens
(`POST /api/keys/<key>/give-up`): always `slack-config-token` (Slack expires
it after 12 hours anyway; Create new app asks for a fresh one when pressed),
and the app's own keys right when Slack confirms the delete, while the window
that asked still holds the operation (so no other window can record or clean
it up first): the hold is renewed before the keys are looked up and checked
again right before they are given up, and they go only when they are still
the ones read before asking Slack: the Add to Slack sign-in recorded for
that app in `bot-key.json`, and, when the bridge's status confirms its socket
and bot key are that app's (`bot.app` with `bot.verified`), `slack-app-token`
and the bot key it uses. Key names are reused by the next app and Möbius can't
tell an app whether a key still holds the value it saw, so a delete settled
later (after a lost answer, Slack not finding the app, or Finish cleanup)
gives up only the configuration token and names the app's other keys, to
delete in Settings › Keys if they still hold its tokens. Möbius deletes
each key unless another app, your agents or a site you allowed still use it;
then only Slack Bridge stops using it. On a Möbius without give-up, the message
after deleting names the keys to delete in Settings › Keys instead.
`bot.app` comes from the `connection_info.app_id` in Slack's Socket Mode
`hello` (the `app_id` in the socket address is hashed). When the app the job
remembers has no recorded sign-in, a run opens a short socket to read that
hello before choosing the bot key, so a deleted or replaced app is noticed.
The job also asks Slack which app the bot key belongs to (`bots.info`), since
`auth.test` only proves the key works. If that isn't the socket's app, the run
stops and says so instead of answering anyone, and the status publishes
`bot.app` (with `bot.verified`) only once the two match.
Every delete also clears the team. The window first writes `team-reset.json`
(`{"at": ms, "op": id}`, the delete operation's id, which is what names the
reset; the window's clock need not move forward): from then until the job marks it `done_at`, the job sends no
Slack message on and Integrations turns nothing on. Grants and resets are
ordered through that one file: a grant holds it (`{"grant": {id, at}}`) while it
is saved and is refused while a reset is pending, and a reset starts only once
no grant holds it, each written only over the version read from the server. A
grant saved before a reset is one the reset withdraws. A grant waits out
another grant's live hold rather than taking it over, and one whose save
outlasted its hold, landing after a reset began (pending or done), is withdrawn
by the page itself (only a grant whose save went through). Möbius saves the
grant, so a grant slower than its hold can still land out of order. It then empties the Team page's
decisions (`access.json`) and who may use each integration
(`integrations.json`) and marks the file `cleared`. On its next run after
that, the job forgets the workspace members and access requests it remembers,
publishes the emptied list, and turns off every optional connection the app
was allowed (Gmail, Google Calendar), once per reset, then marks the file
`done_at`. Channels, skills and schedules stay. Home then looks like a fresh
install, led by Create new app, until another Slack app connects.
Each delete is one operation in `delete-cleanup.json` (`op`, the app, and a
phase), saved before Slack is asked: `asked` while Slack's answer is unknown,
`unsure` when Slack couldn't find the app, `deleted` once a cleanup is owed;
no file means settled. Every change re-reads it from the server and writes
over exactly that version, only for its own `op` in the phase it expects, and
every write counts only once Möbius accepted it (a synced `durableWrite`). Only
a definite refusal closes an `asked` operation: Slack's own answer (HTTP 200
with `ok`), or the vault refusing before it sent anything (`X-Vault-Denied`
without `X-Vault-Key`). A lost or unreadable answer, a gateway error, or a
vault failure after sending keeps it. While the asking window waits for
Slack it holds the operation (`sending`, up to 330 seconds, past the vault's
300-second limit for a request), so no other window closes or replaces it
meanwhile. Closing an operation leaves its outcome in the file's history
(`cleaned`, or `kept` when nothing was done), so a success that still arrives
after the operation was closed or replaced records the cleanup it owes only
when no cleanup has finished, or is owed, for that Slack app: a deleted Slack
app never comes back, so one finished cleanup settles every attempt to delete
it, and a later answer is consumed with nothing run again. The apps whose
cleanup finished are kept in `cleanedApps`, apart from the bounded history and
never trimmed, so that fact never ages out. Otherwise the owner says
whether the app is gone (**It's deleted: clean up here**, or **It's still
there**), right away or when the app next opens. The cleanup is claimed by one
runner at a time. Each step's writes are planned first and saved in the
operation, each over the version read then, and every run carries out that same
plan, so a write already made (or a file changed since) is never written
again. A step counts as done only when planning it again finds nothing left to
write (a Team save that won meanwhile is cleared again, or the step stays
owed), and the reset note is marked `cleared` only for this operation's id; if a step fails, the
delete says so and offers **Finish cleanup**, and the app finishes it when it
next opens, without asking Slack again. An action from a screen that is out of
date (an operation already settled, or replaced) changes nothing and shows the
operation as it is now.
Without a known app, Delete asks Slack which app the bot key names before it
shows the confirmation, and that exact app is what it deletes: if the key names
another app by then, or can't be checked, nothing is deleted and Delete has to
be pressed again. **Keep it** withdraws the press even while Möbius waits for a
fresh configuration token: a token saved afterwards deletes nothing.
An app already deleted in Slack (on api.slack.com) makes `apps.manifest.delete`
answer `app_not_found` or `invalid_app_id`, but so does a configuration token
that can't manage it (another workspace, or a token replaced since), and
nothing Slack answers tells the two apart (a refused bot token can be a
rotated or revoked one). So that answer changes nothing by itself: the delete
says Slack couldn't find the app and asks the owner the same question.
A token Slack will never take again (`invalid_auth`, `not_authed`,
`account_inactive`, `token_revoked`, `app_deleted`), as after its app was
deleted, stops the job's reconnecting: the status says so and the job waits as
for a missing key.
While a run holds the Slack connection, it checks the window's Slack setup
every 20 seconds (the recorded sign-ins and who signed the newest in, the
remembered app, `keys-allowed.json`). When that changes (a new app, a sign-in,
a deletion, a newly allowed token), the run ends and the next one connects with
the new setup instead of the old connection holding on.
When the bot key is an Add to Slack sign-in and the vault names who signed it
in (`signed_in_by`), the bot greets that person once in a direct message,
once per workspace, bot and person. A pasted bot token greets no one.

**Add to Slack** (from 0.26.0, on a Möbius whose key vault answers
`GET /api/keys/oauth2/redirect` with an HTTPS address) replaces the pasted bot
token for apps made with Create new app. The manifest then sets that address
as the app's redirect URL and turns on token rotation (Slack can't turn it off
again for that app). `apps.manifest.create` is sent with `X-Vault-Keep`, so the
vault keeps the new app's client id and secret from Slack's answer as a key of
this app's own (`slack-bot-signin` or `slack-bot-signin-2`, under the
app-scoped name the answer's `X-Vault-Kept` header gives). Keeping again under
a name gives that key new credentials and signs it out, so a new app always
takes the name the bridge isn't answering with (its status names its bot key).
The window records the kept key and the new app's id in `bot-key.json`, with
the sign-in the bridge answers with as `previous` when the new app replaces
it, asks for the key with an `oauth2_refresh` recipe on the same sites as
`slack-bot-token`, and its **Add to Slack** button opens Slack's consent page
with the vault's `state` and return address; Möbius finishes the sign-in, which
also installs the app. Only the app-level token is still pasted. The bridge
job picks its bot key once per run, for the same Slack app as
`slack-app-token` (named in the socket address `apps.connections.open`
answers, or else read from the socket's hello as above): that app's recorded sign-in, even when signed out (so the owner is
told to sign in again), otherwise `slack-bot-token`. So a replacement takes
over only once its own app-level token is in, and existing setups are
unchanged. Before the app-level token is in, the newest signed-in sign-in is
used. A borrow the vault refuses with `not_signed_in` or `reauth_required`
shows as waiting for keys, and Settings offers Add to Slack. While the bridge
waits for keys, that status shows at the top of Settings, above the tokens, and
Home leads with Create new app. On an
older Möbius, Create new app works as before.

On a Möbius without an HTTPS address (the redirect answers `null`), the app is
made the same way but returns to `https://localhost/slack-bridge-signed-in`,
which Slack accepts and nothing answers. Add to Slack makes its own `state`
(kept in `signin-pending.json` for 15 minutes) and opens Slack's consent page;
after Allow the browser shows a page that can't load, and the owner pastes its
address into Settings and presses Finish. The window checks the address and
`state`, then hands the code to the vault's `oauth2/exchange`; the code stays on
the owner's machine and is never stored.

To set up an existing app by hand instead:

1. In your Slack app: turn on Socket Mode, create an app-level token with
   `connections:write`, add the bot scopes and events listed in the app window,
   turn on the App Home Messages tab, turn on Interactivity (no request URL
   is needed with Socket Mode), and reinstall the app.
2. Open Slack Bridge in Möbius and tap **Add Slack tokens**. Paste the bot token
   (`xoxb-…`) and the app-level token (`xapp-…`) into the key vault prompts.
   The app itself never sees them.
3. Invite the bot to a channel (`/invite @YourApp`) and @mention it.

Only one Möbius should hold a given Slack app's tokens. Slack spreads events
across every open connection.

## Development

```bash
python3 -m pytest -q tests
```

## License

MIT. See [LICENSE](LICENSE).
