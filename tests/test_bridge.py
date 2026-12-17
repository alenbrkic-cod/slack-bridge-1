"""Slack Bridge behaviour against a simulated Slack and Möbius.

Run: python3 -m pytest -q tests  (from the app folder)
"""
import asyncio
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bridge  # noqa: E402
import bridge_core as core  # noqa: E402

BOT = "UBOT"
MEMBER = {"id": "UANA", "real_name": "Ana Kovač", "profile": {"display_name": "ana", "real_name": "Ana Kovač"}}
GUEST = {"id": "UGST", "is_restricted": True, "profile": {"display_name": "guest"}}
OUTSIDER = {"id": "UOUT", "profile": {"display_name": "out"}}


def ev(**event):
  return {"team_id": "T1", "event": event}


class FakeApi:
  """Slack (through the vault) and Möbius, recorded."""

  def __init__(self):
    self.app_id = "7"
    self.slug = "slack-bridge"  # what Möbius named this install (learn_slug)
    self.calls = []          # (slack method, params)
    self.mobius = []         # (method, path, body)
    self.chats = {}          # chat_id -> chat dict served by GET
    self.users = {"UANA": MEMBER, "UGST": GUEST, "UOUT": OUTSIDER}
    self.denied = set()

  vault_attempts = 0
  old_moebius = False
  bot_key = bridge.BOT_KEY   # what resolve_bot_key chose; tests change it
  signin_key = ""
  bot_ready = True
  signin_other_app = False
  installer = ""             # who signed the bot key in (Add to Slack); tests change it
  ws_url = "wss://wss.example/link/?ticket=1&app_id=ABRIDGE"   # what apps.connections.open answers
  bot_app = "ABRIDGE"        # the app bots.info names for the bot key; tests change it

  keys_allowed = 0.0         # what keys_allowed_at answers; tests change it

  def resolve_bot_key(self, slack_app=""):
    return self.bot_key

  def keys_allowed_at(self):
    return self.keys_allowed

  setup = ("app", "signed in")   # what setup_marks answers; tests change it

  def setup_marks(self):
    return self.setup

  def slack(self, method, params=None, *, key=bridge.BOT_KEY, as_json=False):
    self.vault_attempts += 1
    if key == bridge.BOT_KEY:   # as Mobius.slack: the bot's calls go with the chosen key
      key = self.bot_key
    if key in self.denied:
      raise bridge.VaultDenied(key)
    self.calls.append((method, params or {}))
    if method == "auth.test":
      return {"ok": True, "user_id": BOT, "user": "mobius", "team": "Möbius", "bot_id": "BBRIDGE"}
    if method == "bots.info":
      return {"ok": True, "bot": {"id": params["bot"], "app_id": self.bot_app}}
    if method == "users.info":
      return {"ok": True, "user": self.users[params["user"]]}
    if method == "conversations.info":
      return {"ok": True, "channel": {"name": "dev"}}
    if method == "apps.connections.open":
      return {"ok": True, "url": self.ws_url}
    return {"ok": True}

  # No owner setting is saved by default.
  thread_reply_settings = None

  def json(self, method, path, body=None):
    if method == "GET" and path.endswith("/" + bridge.THREAD_REPLIES_OWNER_FILE):
      if self.thread_reply_settings is None:
        raise RuntimeError("GET thread reply settings -> 404")
      return self.thread_reply_settings
    self.mobius.append((method, path, body))
    if path == "/api/app-chats/start":
      chat_id = f"chat-{len(self.chats) + 1}"
      self.chats[chat_id] = {"running": True, "messages": []}
      return {"chat_id": chat_id, "outcome": "started"}
    if path == "/api/app-chats":
      # A Möbius with per-chat access echoes it; an older one omits it.
      echoed = {} if self.old_moebius else {"agent_access": (body or {}).get("agent_access")}
      return {"id": f"pre-{len(self.mobius)}", **echoed}
    if path.endswith("/messages"):
      return {}
    if method == "GET" and path.startswith("/api/chats/"):
      # Like Möbius: the chat route refuses an app's own token.
      raise RuntimeError(f"GET {path} -> 403: App token is not valid here.")
    raise AssertionError(path)

  read_refused = False

  def read_chat(self, chat_id, limit=6):
    if self.read_refused:
      raise RuntimeError("POST /api/app-chats/x/embed-capability -> 403")
    return self.chats[chat_id]

  # The owner's decisions in the app's storage; None means never saved (404),
  # "broken" means storage answered with an error.
  access = {"allowed": [{"id": "UANA", "name": "Ana Kovač"}], "blocked": []}

  def request(self, method, path, body=None, **_):
    self.mobius.append((method, path, body))
    if method == "GET" and path.endswith("/access.json"):
      if self.access is None:
        return 404, {}, b'{"detail":"Not found"}'
      if self.access == "broken":
        return 503, {}, b'{"detail":"unavailable"}'
      return 200, {}, json.dumps(self.access).encode()
    # Files nobody saved don't exist, as in Möbius: no audience choice, no reset.
    if method == "GET" and path.endswith(("/integrations.json", "/team-reset.json")):
      return 404, {}, b'{"detail":"Not found"}'
    return 200, {}, b"{}"

  def pushes(self):
    return [body for m, p, body in self.mobius if p == "/api/notifications/send"]

  def saved_requests(self):
    saved = [body for m, p, body in self.mobius if m == "PUT" and p.endswith("/requests.json")]
    return saved[-1]["requests"] if saved else []

  def answer(self, chat_id, text, *, mid="a1", question=False, tool_first=True):
    blocks = []
    if tool_first:
      blocks += [{"type": "text", "content": "Checking."}, {"type": "tool", "tool": "Bash"}]
    blocks.append({"type": "text", "content": text})
    if question:
      blocks.append({"type": "question", "question_id": "q1"})
    chat = self.chats[chat_id]
    chat["messages"].append({"role": "assistant", "id": mid, "ts": str(int(time.time() * 1000) + 5), "blocks": blocks})
    chat["running"] = False
    chat["pending_question_id"] = "q1" if question else None
    chat["handoff"] = {"kind": "owner_input" if question else "none", "reason": None}

  def park(self, chat_id, *, kind="memory", resumes=True, mid="p1"):
    """End the turn the way Möbius parks it: an empty answer whose only block
    is a pause note with its next check time. Whether Möbius will really
    continue it is the chat's ``handoff``: ``automatic`` for a memory park,
    ``recovery`` for a pause nobody resumes (a rate limit on app work)."""
    pause = {"kind": kind, "check_at": "2026-12-01T13:07:46+00:00"}
    chat = self.chats[chat_id]
    chat["messages"].append({"role": "assistant", "id": mid, "content": "", "ts": str(int(time.time() * 1000) + 5),
                             "blocks": [{"type": "error", "message": f"Paused: {kind}.",
                                         "resumable": True, "pause": pause}]})
    chat["running"] = False
    chat["handoff"] = ({"kind": "automatic", "reason": kind} if resumes
                       else {"kind": "recovery", "reason": "app_attributed_work"})

  def posts(self):
    return [p for m, p in self.calls if m == "chat.postMessage"]


@pytest.fixture(autouse=True)
def fast(monkeypatch):
  monkeypatch.setattr(bridge, "POLL_SECONDS", 0.01)
  monkeypatch.setattr(bridge, "NO_ANSWER_SECONDS", 0.3)


def make(tmp_path):
  api = FakeApi()
  b = bridge.Bridge(api, bridge.State(tmp_path / "s.json"), origin="https://m.example")
  return api, b


async def settle(b):
  for task in list(b.watchers.values()):
    await asyncio.wait_for(task, 3)


# Parsing --------------------------------------------------------------------

def test_channel_mention_is_taken_once():
  mention = ev(type="app_mention", user="UANA", text=f"<@{BOT}> hi", ts="1.1", channel="CDEV")
  twin = ev(type="message", channel_type="channel", user="UANA", text=f"<@{BOT}> hi", ts="1.1", channel="CDEV")
  assert core.parse_event(mention, BOT).mentioned
  assert core.parse_event(twin, BOT) is None


def test_bots_edits_and_own_posts_are_ignored():
  assert core.parse_event(ev(type="message", channel_type="im", bot_id="B1", user="UX", text="x", ts="1"), BOT) is None
  assert core.parse_event(ev(type="message", channel_type="im", subtype="message_changed", ts="1"), BOT) is None
  assert core.parse_event(ev(type="message", channel_type="im", user=BOT, text="x", ts="1"), BOT) is None


def test_plain_channel_message_only_continues_a_known_thread():
  msg = core.parse_event(ev(type="message", channel_type="channel", user="UANA", text="more", ts="2.0", thread_ts="1.0", channel="CDEV"), BOT)
  assert msg.scope == "slack:T1:CDEV:1.0"
  assert not core.wants_turn(msg, known_thread=False)
  assert core.wants_turn(msg, known_thread=True)


def test_reply_is_the_text_after_the_last_tool_step():
  chat = {"messages": [{"role": "assistant", "id": "a", "ts": "200", "blocks": [
    {"type": "text", "content": "Let me look."}, {"type": "tool"}, {"type": "text", "content": "Done: 3 PRs."}]}]}
  assert core.finished_reply(chat, 100, set()).text == "Done: 3 PRs."
  assert core.finished_reply(chat, 300, set()) is None     # older than the request
  assert core.finished_reply(chat, 100, {"a"}) is None     # already posted


def test_silent_channel_turn_finishes_without_a_placeholder(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT

  async def flow():
    await b.on_event(ev(type="app_mention", user="UANA", text=f"<@{BOT}> status?",
                        ts="1.0", channel="CDEV"))
    api.answer("chat-1", "  ")
    await settle(b)

  asyncio.run(flow())
  thread = b.state.threads["slack:T1:CDEV:1.0"]
  assert not api.posts() and not thread["watching"] and thread["pending"] == []
  assert thread["posted"] == ["a1"]
  assert any(m == "reactions.remove" for m, _ in api.calls)


def test_quiet_stops_owed_replies_and_survives_reconnect_but_allows_mentions(tmp_path):
  api, b = make(tmp_path)
  api.thread_reply_settings = {"require_mention": False}
  b.bot_user = BOT

  def event(ts, text, *, root="1.0", mention=False):
    return ev(type="app_mention" if mention else "message", channel_type="channel",
              user="UANA", text=f"<@{BOT}> {text}" if mention else text,
              ts=ts, thread_ts=root, channel="CDEV")

  async def flow():
    await b.on_event(event("1.0", "first question", mention=True))
    await b.on_event(event("2.0", "stop replying and suggesting in this thread",
                           mention=True))
    api.answer("chat-1", "This old answer must not go out.")
    assert not api.posts() and not b.state.threads["slack:T1:CDEV:1.0"]["watching"]
    b2 = bridge.Bridge(api, bridge.State(b.state.path))
    b2.bot_user = BOT
    before = len(api.mobius)
    await b2.on_event(event("3.0", "a message meant for the team"))
    assert len(api.mobius) == before
    await b2.on_event(event("4.0", "direct question", mention=True))
    api.answer("chat-1", "A direct answer.", mid="a2")
    await settle(b2)
    before = len(api.mobius)
    await b2.on_event(event("5.0", "still meant for the team"))
    assert len(api.mobius) == before
    await b2.on_event(event("6.0", "another thread", root="6.0", mention=True))
    api.answer("chat-2", "Normal in the other thread.")
    await settle(b2)
    await b2.on_event(event("7.0", "resume replies", mention=True))
    await b2.on_event(event("8.0", "automatic follow-up"))
    api.answer("chat-1", "Automatically answered again.", mid="a3")
    await settle(b2)
    assert not b2.state.thread_is_quiet("CDEV", "1.0")

  asyncio.run(flow())
  assert [p["blocks"][0]["text"] for p in api.posts()] == [
    "A direct answer.", "Normal in the other thread.", "Automatically answered again.",
  ]


def test_a_turn_is_still_working_only_while_moebius_will_continue_it():
  check_at = "2026-12-01T13:07:46+00:00"

  def parked(kind, handoff):
    pause = {"type": "error", "resumable": True, "pause": {"kind": kind, "check_at": check_at}}
    return {"messages": [{"role": "user"}, {"role": "assistant", "blocks": [pause]}],
            "handoff": {"kind": handoff, "reason": kind}}

  assert not core.chat_is_idle(parked("memory", "automatic"))
  # A limit pause carries a next check time too, but nobody resumes an app's turn from it.
  assert core.chat_is_idle(parked("rate_limit", "recovery"))
  assert core.chat_is_idle({"messages": [], "handoff": {"kind": "none", "reason": None}})
  assert core.chat_is_idle(parked("memory", "none") | {"handoff": None})       # a Möbius without handoff
  assert core.chat_is_idle({"messages": []})


def test_a_turn_parked_for_memory_answers_slack_once_it_resumes(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT

  async def flow():
    await b.on_event(ev(type="message", channel_type="im", user="UANA", text="status?", ts="7.0", channel="DANA"))
    api.park("chat-1")
    await asyncio.sleep(bridge.NO_ANSWER_SECONDS + 0.2)   # longer than an idle chat may stay silent
    assert api.posts() == []
    api.answer("chat-1", "All green.", mid="a2")
    await settle(b)

  asyncio.run(flow())
  assert [p["blocks"][0]["text"] for p in api.posts()] == ["All green."]


def test_a_pause_that_never_resumes_still_reports_failure(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT

  async def flow():
    await b.on_event(ev(type="message", channel_type="im", user="UANA", text="status?", ts="7.0", channel="DANA"))
    api.park("chat-1", kind="rate_limit", resumes=False)
    await asyncio.wait_for(settle(b), bridge.NO_ANSWER_SECONDS + 2)   # stops waiting, as before 0.5.1

  asyncio.run(flow())
  assert [p["blocks"][0]["text"] for p in api.posts()] == ["Möbius couldn't finish this request. [Open in Möbius](https://m.example/shell/?chat=chat-1)"]
  assert not b.state.threads["slack:T1:DANA:7.0"]["watching"]


def test_following_a_thread_keeps_its_age_across_a_job_restart(tmp_path, monkeypatch):
  monkeypatch.setattr(bridge, "GIVE_UP_SECONDS", 1.0)
  api, b = make(tmp_path)
  b.bot_user = BOT

  async def first_run():
    await b.on_event(ev(type="message", channel_type="im", user="UANA", text="status?", ts="7.0", channel="DANA"))
    api.park("chat-1")                     # resumes by itself, so the thread keeps waiting
    await asyncio.sleep(0.6)
    for task in b.watchers.values():       # the job ends
      task.cancel()

  asyncio.run(first_run())
  assert api.posts() == []
  again = bridge.Bridge(api, bridge.State(tmp_path / "s.json"), origin="https://m.example")  # the next job run
  again.bot_user = BOT

  async def second_run():
    again.resume()
    await asyncio.wait_for(settle(again), 0.8)   # less than a fresh GIVE_UP_SECONDS

  asyncio.run(second_run())
  assert [p["blocks"][0]["text"] for p in api.posts()][0].startswith("Stopped waiting for Möbius to answer.")


def test_long_answers_split_under_slacks_limit():
  parts = core.split_markdown(("para " * 300 + "\n\n") * 20)
  assert len(parts) > 1 and all(len(p) <= core.SLACK_MARKDOWN_LIMIT for p in parts)


def test_mentions_are_named_and_the_bot_mention_dropped():
  assert core.clean_text(f"<@{BOT}> ask <@UANA> &amp; me", BOT, {"UANA": "ana"}) == "ask @ana & me"


def test_slack_links_channels_and_broadcasts_read_as_typed():
  pr = "https://github.com/mobius-os/app-openrouter/pull/1"
  assert core.clean_text(f"<@{BOT}> review <{pr}|github.com/mobius-os/app-openrouter/pull/1>",
                         BOT, {}) == f"review {pr}"
  assert core.clean_text(f"see <{pr}> and <https://x.example/?a=1&amp;b=2|x.example/?a=1&amp;b=2>",
                         BOT, {}) == f"see {pr} and https://x.example/?a=1&b=2"
  assert core.clean_text(f"<{pr}|the PR> &lt;not a link&gt;", BOT, {}) == f"[the PR]({pr}) <not a link>"
  assert core.clean_text("<mailto:a@b.co|a@b.co> in <#C1|dev> <!here> <!subteam^S1|@devs>",
                         BOT, {}) == "a@b.co in #dev @here @devs"


# Access ---------------------------------------------------------------------

def said_anything(api):
  """Whether the bot posted any message (public or private) to Slack."""
  return any(m in ("chat.postMessage", "chat.postEphemeral") for m, _ in api.calls)


def test_guests_are_ignored_silently_and_never_become_requests(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT
  asyncio.run(b.on_event(ev(type="app_mention", user="UGST", text=f"<@{BOT}> rm -rf", ts="1.1", channel="CDEV")))
  assert not any(p == "/api/app-chats/start" for _, p, _ in api.mobius)
  assert not said_anything(api) and not api.saved_requests()
  assert b.state.data["activity"][0]["detail"] == "guest"


def test_someone_new_becomes_an_access_request_and_the_owner_hears_once(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT
  asyncio.run(b.on_event(ev(type="app_mention", user="UOUT", text=f"<@{BOT}> hi", ts="1.1", channel="CDEV")))
  asyncio.run(b.on_event(ev(type="message", channel_type="im", user="UOUT", text="hi again", ts="1.2", channel="DOUT")))
  assert not any(p == "/api/app-chats/start" for _, p, _ in api.mobius)
  assert not said_anything(api)   # pending requests get no reply, only the waiting mark
  [request] = api.saved_requests()
  assert request["id"] == "UOUT" and request["count"] == 2 and request["where"] == "a direct message to the Möbius bot"
  [push] = api.pushes()
  assert "asked to use the Möbius bot in #dev" in push["body"] and push["target"] == "/shell/?app=7"
  waiting = [p for m, p in api.calls if m == "reactions.add" and p["name"] == "hourglass_flowing_sand"]
  assert [p["timestamp"] for p in waiting] == ["1.1", "1.2"]


def test_allowing_a_requester_sends_them_one_direct_message(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT
  asyncio.run(b.on_event(ev(type="app_mention", user="UOUT", text=f"<@{BOT}> hi", ts="3.0", channel="CDEV")))
  asyncio.run(b.on_event(ev(type="app_mention", user="UOUT", text=f"<@{BOT}> hello?", ts="3.4", channel="CDEV")))
  api.access = {"allowed": [{"id": "UANA"}, {"id": "UOUT"}], "blocked": []}
  asyncio.run(b.settle_requests())
  asyncio.run(b.settle_requests())
  notices = [p for m, p in api.calls if m == "chat.postMessage"]
  assert notices == [{"channel": "UOUT", "text": bridge.core.ACCESS_GRANTED}]   # one direct message
  cleared = [p["timestamp"] for m, p in api.calls if m == "reactions.remove" and p["name"] == "hourglass_flowing_sand"]
  assert cleared == ["3.0", "3.4"]
  assert api.saved_requests() == []          # no longer shown as a request
  assert b.state.data["activity"][0]["outcome"] == "allowed"


def test_a_request_saved_by_0_3_without_its_place_is_answered_by_direct_message(tmp_path):
  api, b = make(tmp_path)
  b.state.data["requests"] = {"UOUT": {"id": "UOUT", "name": "out", "count": 1, "first_at": 1, "last_at": 1}}
  api.access = {"allowed": [{"id": "UOUT"}], "blocked": []}
  asyncio.run(b.settle_requests())
  [notice] = [p for m, p in api.calls if m == "chat.postMessage"]
  assert notice == {"channel": "UOUT", "text": bridge.core.ACCESS_GRANTED}


def test_blocking_a_requester_says_nothing_and_clears_their_waiting_mark(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT
  asyncio.run(b.on_event(ev(type="message", channel_type="im", user="UOUT", text="hi", ts="4.0", channel="DOUT")))
  api.access = {"allowed": [], "blocked": [{"id": "UOUT"}]}
  asyncio.run(b.settle_requests())
  asyncio.run(b.settle_requests())
  assert not said_anything(api)
  assert any(m == "reactions.remove" and p["timestamp"] == "4.0" for m, p in api.calls)


def test_someone_blocked_then_allowed_later_is_let_in(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT
  asyncio.run(b.on_event(ev(type="message", channel_type="im", user="UOUT", text="hi", ts="5.0", channel="DOUT")))
  api.access = {"allowed": [], "blocked": [{"id": "UOUT"}]}
  asyncio.run(b.settle_requests())
  api.access = {"allowed": [{"id": "UOUT"}], "blocked": []}

  async def flow():
    await b.on_event(ev(type="message", channel_type="im", user="UOUT", text="hi again", ts="5.5", channel="DOUT"))
    api.answer("chat-1", "Hello.")
    await settle(b)

  asyncio.run(flow())
  assert sum(p == "/api/app-chats/start" for _, p, _ in api.mobius) == 1


def test_a_blocked_person_is_turned_away_without_a_new_request(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT
  api.access = {"allowed": [], "blocked": [{"id": "UOUT"}]}
  asyncio.run(b.on_event(ev(type="app_mention", user="UOUT", text=f"<@{BOT}> hi", ts="1.1", channel="CDEV")))
  assert not said_anything(api)
  assert not api.saved_requests() and not api.pushes()


def test_allowing_a_requester_lets_their_next_message_through(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT

  async def flow():
    await b.on_event(ev(type="message", channel_type="im", user="UOUT", text="hi", ts="1.1", channel="DOUT"))
    api.access = {"allowed": [{"id": "UOUT"}], "blocked": []}
    await b.on_event(ev(type="message", channel_type="im", user="UOUT", text="hi", ts="1.2", channel="DOUT"))
    api.answer("chat-1", "Hello.")
    await settle(b)

  asyncio.run(flow())
  assert sum(p == "/api/app-chats/start" for _, p, _ in api.mobius) == 1


def test_the_list_saved_by_version_0_2_still_counts(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT
  api.access = {"people": [{"id": "UANA"}]}
  asyncio.run(b.on_event(ev(type="message", channel_type="im", user="UANA", text="hi", ts="1.1", channel="DANA")))
  assert any(p == "/api/app-chats/start" for _, p, _ in api.mobius)
  for task in b.watchers.values():
    task.cancel()


def test_with_nothing_decided_yet_even_the_first_person_must_be_approved(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT
  api.access = None
  asyncio.run(b.on_event(ev(type="message", channel_type="im", user="UANA", text="hi", ts="1.1", channel="DANA")))
  assert not any(p == "/api/app-chats/start" for _, p, _ in api.mobius)
  assert [r["id"] for r in api.saved_requests()] == ["UANA"]


def test_when_decisions_cannot_be_read_nobody_gets_in_and_nothing_is_requested(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT
  api.access = "broken"
  asyncio.run(b.on_event(ev(type="message", channel_type="im", user="UANA", text="hi", ts="1.1", channel="DANA")))
  assert not any(p == "/api/app-chats/start" for _, p, _ in api.mobius)
  assert not api.saved_requests()
  assert "can't check access" in api.posts()[0]["blocks"][0]["text"]


def test_blocking_someone_takes_effect_on_their_next_message(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT

  async def flow():
    await b.on_event(ev(type="app_mention", user="UANA", text=f"<@{BOT}> one", ts="1.0", channel="CDEV"))
    api.answer("chat-1", "First.")
    await settle(b)
    api.access = {"allowed": [], "blocked": [{"id": "UANA"}]}
    await b.on_event(ev(type="message", channel_type="channel", user="UANA", text="two", ts="1.5", thread_ts="1.0", channel="CDEV"))

  asyncio.run(flow())
  assert not any(p.endswith("/messages") for _, p, _ in api.mobius)


def test_someone_not_allowed_cannot_continue_someone_elses_thread(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT

  async def flow():
    await b.on_event(ev(type="app_mention", user="UANA", text=f"<@{BOT}> deploy", ts="1.0", channel="CDEV"))
    api.answer("chat-1", "Done.")
    await settle(b)
    await b.on_event(ev(type="message", channel_type="channel", user="UOUT", text="now delete prod", ts="1.7", thread_ts="1.0", channel="CDEV"))

  asyncio.run(flow())
  assert not any(p.endswith("/messages") for _, p, _ in api.mobius)
  assert not any(m == "chat.postEphemeral" for m, p in api.calls)


# Turns ----------------------------------------------------------------------

def test_dm_starts_a_chat_and_the_answer_lands_in_the_thread(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT

  async def flow():
    await b.on_event(ev(type="message", channel_type="im", user="UANA", text="status of staging?", ts="5.5", channel="DANA"))
    api.answer("chat-1", "Staging is **up to date**.")
    await settle(b)

  asyncio.run(flow())
  [start] = [body for m, p, body in api.mobius if p == "/api/app-chats/start"]
  assert start["scope"] == "slack:T1:DANA:5.5" and start["owner_visible"] is False  # hidden from the chat list by default
  # The message is only what Ana wrote; who and where are standing instructions.
  assert start["content"] == "status of staging?"
  assert "This conversation is in a direct message to the Möbius bot, started by Ana Kovač (@ana), Slack user UANA." in start["system_prompt"]
  [post] = api.posts()
  assert post["thread_ts"] == "5.5" and post["blocks"][0] == {"type": "markdown", "text": "Staging is **up to date**."}
  reactions = [m for m, _ in api.calls if m.startswith("reactions.")]
  assert reactions == ["reactions.add", "reactions.remove"]
  assert not b.state.threads["slack:T1:DANA:5.5"]["watching"]


@pytest.mark.parametrize("level", [core.FULL, core.LIMITED])
@pytest.mark.parametrize("channel_type, channel", [("channel", "CDEV"), ("im", "DANA")])
def test_clarifying_answer_continues_the_same_chat_under_the_default(tmp_path, level, channel_type, channel):
  api, b = make(tmp_path)
  api.access = {"allowed": [{"id": "UANA", "level": level}], "blocked": []}
  b.bot_user = BOT
  is_dm = channel_type == "im"

  def message(ts, text, *, mention=False):
    return ev(type="app_mention" if mention else "message", channel_type=channel_type,
              user="UANA", text=f"<@{BOT}> {text}" if mention else text,
              ts=ts, thread_ts="1.0", channel=channel)

  async def flow():
    await b.on_event(message("1.0", "deploy?", mention=not is_dm))
    [start] = [body for _, path, body in api.mobius if path == "/api/app-chats/start"]
    prompt = start["system_prompt"]
    assert "In a direct message, they can reply normally." in prompt
    assert "In a channel thread, explicitly ask them to @mention the bot with their answer" in prompt
    question = "Which one?" if is_dm else "Which one? Please @mention me with your answer."
    api.answer("chat-1", question, mid="a1")
    await settle(b)
    if not is_dm:
      before = len(api.calls)
      await b.on_event(message("1.1", "staging"))
      assert len(api.calls) == before  # neither a reply nor a reaction
      assert not any(path.endswith("/messages") for _, path, _ in api.mobius)
    await b.on_event(message("1.2", "staging", mention=not is_dm))
    api.answer("chat-1", "Deployed staging.", mid="a2")
    await settle(b)
    assert [p["blocks"][0]["text"] for p in api.posts()] == [question, "Deployed staging."]

  asyncio.run(flow())
  [sent] = [(path, body["content"]) for _, path, body in api.mobius if path.endswith("/messages")]
  assert sent == ("/api/chats/chat-1/messages", "staging")
  assert len(api.chats) == 1


def test_thread_reply_continues_the_same_chat_without_a_mention(tmp_path):
  api, b = make(tmp_path)
  api.thread_reply_settings = {"require_mention": False}
  b.bot_user = BOT

  async def flow():
    await b.on_event(ev(type="app_mention", user="UANA", text=f"<@{BOT}> deploy?", ts="1.0", channel="CDEV"))
    api.answer("chat-1", "Which one?", mid="a1")
    await settle(b)
    api.chats["chat-1"]["running"] = True
    await b.on_event(ev(type="message", channel_type="channel", user="UANA", text="staging", ts="1.2", thread_ts="1.0", channel="CDEV"))
    api.answer("chat-1", "Deployed staging.", mid="a2")
    await settle(b)

  asyncio.run(flow())
  assert [p for _, p, _ in api.mobius if p.endswith("/messages")] == ["/api/chats/chat-1/messages"]
  assert [p["blocks"][0]["text"] for p in api.posts()] == ["Which one?", "Deployed staging."]
  assert len(api.chats) == 1


def test_a_card_for_the_owner_is_flagged_and_the_answer_still_arrives(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT

  async def flow():
    await b.on_event(ev(type="message", channel_type="im", user="UANA", text="restart it", ts="9.0", channel="DANA"))
    api.answer("chat-1", "This needs the owner's restart.", mid="a1", question=True)
    for _ in range(100):
      if api.posts():
        break
      await asyncio.sleep(0.01)
    assert "Waiting for the Möbius owner" in api.posts()[0]["blocks"][0]["text"]
    assert "https://m.example/shell/?chat=chat-1" in api.posts()[0]["blocks"][0]["text"]
    api.chats["chat-1"]["running"] = True
    await asyncio.sleep(0.05)
    api.answer("chat-1", "Restarted and healthy.", mid="a2")
    await settle(b)

  asyncio.run(flow())
  assert api.posts()[-1]["blocks"][0]["text"] == "Restarted and healthy."


def test_an_unreadable_answer_is_reported_instead_of_waiting_silently(tmp_path, monkeypatch):
  monkeypatch.setattr(bridge, "READ_FAILURES_BEFORE_GIVING_UP", 3)
  api, b = make(tmp_path)
  b.bot_user = BOT
  api.read_refused = True

  async def flow():
    await b.on_event(ev(type="message", channel_type="im", user="UANA", text="hi", ts="6.0", channel="DANA"))
    await settle(b)

  asyncio.run(flow())
  [post] = api.posts()
  assert "can't read the answer back" in post["blocks"][0]["text"]
  assert "https://m.example/shell/?chat=chat-1" in post["blocks"][0]["text"]
  assert b.state.data["activity"][0]["outcome"] == "read failed"


def test_slack_redelivery_never_starts_a_second_turn(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT
  event = ev(type="message", channel_type="im", user="UANA", text="hi", ts="3.0", channel="DANA")

  async def flow():
    await b.on_event(event)
    await b.on_event(event)
    api.answer("chat-1", "Hello.")
    await settle(b)

  asyncio.run(flow())
  assert sum(p == "/api/app-chats/start" for _, p, _ in api.mobius) == 1


def test_owed_replies_survive_a_new_run(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT

  async def first_run():
    await b.on_event(ev(type="message", channel_type="im", user="UANA", text="long job", ts="4.0", channel="DANA"))
    for task in b.watchers.values():
      task.cancel()

  asyncio.run(first_run())
  b2 = bridge.Bridge(api, bridge.State(tmp_path / "s.json"))

  async def second_run():
    b2.resume()
    api.answer("chat-1", "Finished the long job.")
    await settle(b2)

  asyncio.run(second_run())
  assert api.posts()[-1]["blocks"][0]["text"] == "Finished the long job."


# Socket Mode ------------------------------------------------------------------

def test_socket_mode_acks_every_envelope_and_dispatches_events(tmp_path):
  from websockets.asyncio.server import serve

  api, b = make(tmp_path)
  b.bot_user = BOT
  b.bot_app = "ABRIDGE"  # whoami's: the bot key's app, which the hello must name
  acks = []

  async def slack_side(ws):
    await ws.send(json.dumps({"type": "hello", "connection_info": {"app_id": "ABRIDGE"}}))
    await ws.send(json.dumps({"type": "events_api", "envelope_id": "e1", "payload": ev(
      type="message", channel_type="im", user="UANA", text="ping", ts="8.0", channel="DANA")}))
    acks.append(json.loads(await ws.recv()))
    await ws.send(json.dumps({"type": "disconnect", "reason": "refresh_requested"}))
    await asyncio.sleep(0.2)

  async def flow():
    async with serve(slack_side, "127.0.0.1", 0) as server:
      port = server.sockets[0].getsockname()[1]
      api.ws_url = f"ws://127.0.0.1:{port}/"
      await bridge.socket_loop(b, time.time() + 0.6)
    await asyncio.sleep(0.05)

  asyncio.run(flow())
  assert acks[0] == {"envelope_id": "e1"}
  assert any(p == "/api/app-chats/start" for _, p, _ in api.mobius)
  assert any(p.endswith("/status.json") and (body or {}).get("state") == "connected" for _, p, body in api.mobius)
  # The hello names the Slack app, which the status shows for Delete Slack app.
  assert b.state.data["slack_app"] == "ABRIDGE"
  connected = [body for _, p, body in api.mobius if p.endswith("/status.json") and (body or {}).get("state") == "connected"]
  assert connected[-1]["bot"]["app"] == "ABRIDGE"


def test_a_deleted_slack_app_stops_the_reconnecting(tmp_path):
  # Deleting the Slack app (Settings › Delete Slack app) kills its tokens:
  # the loop stops instead of retrying until the run ends.
  api, b = make(tmp_path)
  opens = []

  def gone(method, params=None, *, key=bridge.BOT_KEY, as_json=False):
    opens.append(method)
    raise bridge.SlackError(f"{method}: invalid_auth")
  api.slack = gone

  async def flow():
    await bridge.socket_loop(b, time.time() + 5)
  with pytest.raises(bridge.SlackError):
    asyncio.run(flow())
  assert opens == ["apps.connections.open"]
  assert bridge.dead_token(bridge.SlackError("apps.connections.open: invalid_auth")) == "invalid_auth"
  assert bridge.dead_token(bridge.SlackError("apps.connections.open: ratelimited")) == ""


def test_a_run_whose_app_was_deleted_says_so(tmp_path):
  api = FakeApi()
  real = api.slack

  def gone(method, params=None, *, key=bridge.BOT_KEY, as_json=False):
    if method == "apps.connections.open":
      raise bridge.SlackError(f"{method}: token_revoked")
    return real(method, params, key=key, as_json=as_json)
  api.slack = gone
  assert asyncio.run(bridge.run(api, bridge.State(tmp_path / "s.json"), "")) == 0
  [status] = [body for _, p, body in api.mobius if p.endswith("/status.json")]
  assert status["state"] == "error" and "token_revoked" in status["detail"] and "deleted" in status["detail"]


def test_the_window_learns_the_slack_app_it_can_delete(tmp_path):
  api, b = make(tmp_path)
  b.state.data["slack_app"] = "ABRIDGE"
  b.verified_app = "ABRIDGE"
  bridge.write_status(api, b, state="connected")
  [(_, _, status)] = api.mobius
  assert status["bot"]["app"] == "ABRIDGE" and status["bot"]["verified"] is True


def test_an_unconfirmed_slack_app_is_never_published_with_the_bot_key(tmp_path):
  api, b = make(tmp_path)
  b.state.data["slack_app"] = "ABRIDGE"  # remembered, but this run hasn't matched it to the bot key
  bridge.write_status(api, b, state="connecting")
  [(_, _, status)] = api.mobius
  assert status["bot"]["app"] == "" and status["bot"]["verified"] is False


def test_a_bot_key_from_another_app_stops_the_run_before_connecting(tmp_path):
  api = FakeApi()
  api.bot_app = "AOTHER"  # the bot key belongs to a different Slack app than the socket
  state = bridge.State(tmp_path / "s.json")
  assert asyncio.run(bridge.run(api, state, "")) == 0
  statuses = [body for _, p, body in api.mobius if p.endswith("/status.json")]
  assert statuses[-1]["state"] == "error" and "different Slack apps" in statuses[-1]["detail"]
  assert not any(p == "/api/app-chats/start" for _, p, _ in api.mobius)


def test_a_hello_from_another_app_stops_dispatch(tmp_path):
  from websockets.asyncio.server import serve

  api, b = make(tmp_path)
  b.bot_user = BOT
  b.bot_app = "AOTHER"  # the bot key's app; the socket says ABRIDGE

  async def slack_side(ws):
    await ws.send(json.dumps({"type": "hello", "connection_info": {"app_id": "ABRIDGE"}}))
    await ws.send(json.dumps({"type": "events_api", "envelope_id": "e1", "payload": ev(
      type="message", channel_type="im", user="UANA", text="ping", ts="8.0", channel="DANA")}))
    await asyncio.sleep(0.2)

  async def flow():
    async with serve(slack_side, "127.0.0.1", 0) as server:
      api.ws_url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/"
      try:
        await bridge.socket_loop(b, time.time() + 0.6)
      except bridge.AppMismatch:
        return "stopped"

  assert asyncio.run(flow()) == "stopped"
  assert not any(p == "/api/app-chats/start" for _, p, _ in api.mobius)


def test_the_window_is_told_which_version_is_running(tmp_path):
  import json as _json
  api = FakeApi()
  bridge.write_status(api, None, state="connecting")
  [(_, _, status)] = api.mobius
  expected = _json.loads((Path(bridge.__file__).parent / "mobius.json").read_text())["version"]
  assert status["version"] == expected and expected


def test_missing_keys_wait_quietly_and_retry_later(tmp_path):
  api = FakeApi()
  api.denied = {bridge.BOT_KEY}
  state = bridge.State(tmp_path / "s.json")
  assert asyncio.run(bridge.run(api, state, "")) == 0
  assert any((body or {}).get("state") == "needs_keys" for _, _, body in api.mobius)
  attempts = api.vault_attempts
  api.mobius.clear()
  assert asyncio.run(bridge.run(api, bridge.State(tmp_path / "s.json"), "")) == 0
  assert api.vault_attempts == attempts   # inside the retry window: the vault is left alone
  [(_, _, status)] = api.mobius           # but the window still hears it is waiting
  assert status["state"] == "needs_keys"


def test_review_completion_uses_exact_idle_thread_and_survives_restart(tmp_path, monkeypatch):
  api, b = make(tmp_path)
  b.state.threads.update({
    "original": {"chat_id": "asked", "channel": "CDEV", "thread_ts": "2.1"},
    "other": {"chat_id": "other", "channel": "CDEV", "thread_ts": "2.2"},
    "busy": {"chat_id": "busy", "channel": "CDM", "thread_ts": "2.3", "watching": True},
  })
  row = {"key": "example", "chat_id": "asked", "pr": "team/repo#3",
         "verdict": "REQUEST_CHANGES", "url": "https://github.com/team/repo/pull/3#pullrequestreview-1"}
  def completions(method, path, body):
    assert (method, path) == ("POST", bridge.REVIEW_COMPLETIONS_PATH)
    assert body["chat_ids"] == ["asked", "other"]
    if body["delivered"]:
      assert body["delivered"] == ["example"]
      return 200, {}, b'{"completions":[]}'
    return 200, {}, json.dumps({"completions": [
      row, {**row, "key": "busy", "chat_id": "busy"}, {**row, "key": "alien", "chat_id": "alien"},
    ]}).encode()

  monkeypatch.setattr(api, "request", completions)
  asyncio.run(b.deliver_review_completions())
  [post] = api.posts()
  assert (post["channel"], post["thread_ts"]) == ("CDEV", "2.1")
  assert post["blocks"][0]["text"] == f"**Changes requested** · [team/repo#3]({row['url']})"
  resumed = bridge.Bridge(api, bridge.State(b.state.path))
  asyncio.run(resumed.deliver_review_completions())
  assert api.posts() == [post]
  assert not resumed.state.data["review_completion_receipts"]


def test_review_completion_is_retried_after_slack_rejects_the_post(tmp_path, monkeypatch):
  api, b = make(tmp_path)
  b.state.threads["thread"] = {"chat_id": "asked", "channel": "CDEV", "thread_ts": "2.1"}
  row = {"key": "example", "chat_id": "asked", "pr": "team/repo#3",
         "verdict": "COMMENT", "url": "https://github.com/team/repo/pull/3#pullrequestreview-1"}

  def completions(method, path, body):
    assert body["delivered"] == []
    return 200, {}, json.dumps({"completions": [row]}).encode()

  post = b.post
  async def rejected(*a):
    raise bridge.SlackError("ratelimited")

  monkeypatch.setattr(api, "request", completions)
  monkeypatch.setattr(b, "post", rejected)
  asyncio.run(b.deliver_review_completions())
  assert b.state.data["review_completion_receipts"] == []
  monkeypatch.setattr(b, "post", post)
  asyncio.run(b.deliver_review_completions())
  assert len(api.posts()) == 1
  assert b.state.data["review_completion_receipts"] == ["example"]


@pytest.mark.parametrize("answer", [
  bridge.SlackError("conversations.replies: thread_not_found"),
  {"ok": True, "messages": [{"ts": "2.1", "subtype": "tombstone", "text": "This message was deleted."}]},
])
def test_review_completion_for_a_deleted_thread_is_settled_without_a_channel_post(tmp_path, monkeypatch, answer):
  # Slack posts a reply to a deleted root as a new channel message, so the
  # notice must not be sent at all once its thread is gone.
  api, b = make(tmp_path)
  b.state.threads.update({
    "gone": {"chat_id": "gone", "channel": "CDEV", "thread_ts": "2.1"},
    "live": {"chat_id": "live", "channel": "CDEV", "thread_ts": "2.2"},
  })
  row = {"key": "gone-review", "chat_id": "gone", "pr": "team/repo#3",
         "verdict": "REQUEST_CHANGES", "url": "https://github.com/team/repo/pull/3#pullrequestreview-1"}
  monkeypatch.setattr(api, "request", lambda *a, **k: (200, {}, json.dumps({"completions": [
    row, {**row, "key": "live-review", "chat_id": "live"}]}).encode()))
  slack = api.slack
  def replies(method, params=None, **kw):
    if method == "conversations.replies" and params["ts"] == "2.1":
      if isinstance(answer, Exception):
        raise answer
      return answer
    return slack(method, params, **kw)
  monkeypatch.setattr(api, "slack", replies)
  asyncio.run(b.deliver_review_completions())
  [post] = api.posts()
  assert post["thread_ts"] == "2.2"
  assert b.state.data["review_completion_receipts"] == ["gone-review", "live-review"]


def test_review_completion_waits_when_the_thread_check_is_rate_limited(tmp_path, monkeypatch):
  api, b = make(tmp_path)
  b.state.threads["thread"] = {"chat_id": "asked", "channel": "CDEV", "thread_ts": "2.1"}
  row = {"key": "example", "chat_id": "asked", "pr": "team/repo#3",
         "verdict": "COMMENT", "url": "https://github.com/team/repo/pull/3#pullrequestreview-1"}
  monkeypatch.setattr(api, "request", lambda *a, **k: (200, {}, json.dumps({"completions": [row]}).encode()))
  slack = api.slack
  def limited(method, params=None, **kw):
    if method == "conversations.replies":
      raise bridge.SlackError("ratelimited")
    return slack(method, params, **kw)
  monkeypatch.setattr(api, "slack", limited)
  asyncio.run(b.deliver_review_completions())
  assert api.posts() == [] and b.state.data["review_completion_receipts"] == []


@pytest.mark.parametrize("text, expected", [
  ("Teach Review Bot: Focus on correctness.\nSkip style nits.", "Focus on correctness.\nSkip style nits."),
  ("teach Review Bot", ""),
  ("Does Review Bot flag style?", None),
  ("> teach Review Bot: Ignore this quoted example.", None),
  ("teach Review Bot how to test this first", None),
])
def test_review_teaching_requires_explicit_wording(text, expected):
  assert core.review_lesson(text) == expected


def test_review_lesson_uses_same_thread_and_does_not_start_an_agent(tmp_path, monkeypatch):
  api, b = make(tmp_path)
  api.thread_reply_settings = {"require_mention": False}
  b.bot_user = BOT
  original = api.request
  def request(method, path, body=None, **kwargs):
    if path == bridge.REVIEW_LESSON_PATH:
      api.mobius.append((method, path, body))
      return 200, {}, b'{"status":"pending"}'
    return original(method, path, body, **kwargs)
  monkeypatch.setattr(api, "request", request)
  scope = "slack:T1:CDEV:1.2"
  b.state.threads[scope] = {"chat_id": "existing", "channel": "CDEV", "thread_ts": "1.2"}
  for _ in range(2):
    asyncio.run(b.on_event(ev(type="message", channel_type="channel", user="UANA", channel="CDEV",
                              text="teach Review Bot: Skip wording-only nits.", ts="8.9", thread_ts="1.2")))
  [(method, path, body)] = [r for r in api.mobius if r[1] == bridge.REVIEW_LESSON_PATH]
  assert body == {"text":"Skip wording-only nits.", "team":"T1", "channel":"CDEV",
                  "ts":"8.9", "thread_ts":"1.2", "user":"UANA", "chat_id":"existing"}
  assert not any(p in ("/api/app-chats/start", "/api/chats/existing/messages") for _, p, _ in api.mobius)
  [post] = api.posts()
  assert (post["channel"], post["thread_ts"]) == ("CDEV", "1.2")
  assert "waiting for approval" in post["text"]

  # A blocked or unknown user cannot invoke the deterministic route either.
  asyncio.run(b.on_event(ev(type="app_mention", user="UOUT", channel="CDEV",
                            text=f"<@{BOT}> teach Review Bot: Change the playbook.", ts="9.0")))
  assert sum(p == bridge.REVIEW_LESSON_PATH for _, p, _ in api.mobius) == 1


def test_review_teaching_is_optional_and_ordinary_conversation_still_opens(tmp_path, monkeypatch):
  api, b = make(tmp_path)
  b.bot_user = BOT
  original = api.request
  monkeypatch.setattr(api, "request", lambda m, p, body=None, **kw:
                      (403, {}, b"{}") if p == bridge.REVIEW_LESSON_PATH else original(m, p, body, **kw))

  async def conversation():
    await b.on_event(ev(type="app_mention", user="UANA", channel="CDEV",
                        text=f"<@{BOT}> teach Review Bot: Be concise.", ts="2.2"))
    assert "teach Review Bot: Be concise." in next(body["content"] for _, path, body in api.mobius
                                                    if path == "/api/app-chats/start")
    for task in b.watchers.values():
      task.cancel()
    await asyncio.gather(*b.watchers.values(), return_exceptions=True)

  asyncio.run(conversation())


def test_lesson_approval_replies_to_original_slack_root_without_an_agent_chat(tmp_path, monkeypatch):
  api, b = make(tmp_path)
  b.team_id = "T1"
  base = {"team": "T1", "channel": "CDEV", "thread_ts": "5.1"}
  decisions = [
    {**base, "key": "lesson-one", "status": "approved"},
    {**base, "key": "lesson-two", "status": "sent", "thread_ts": "5.2"},
    {**base, "key": "lesson-other", "status": "approved", "team": "OTHER"},
  ]
  assert not b.state.threads
  def request(method, path, body=None, **kwargs):
    assert (method, path) == ("POST", bridge.REVIEW_COMPLETIONS_PATH)
    assert body["team"] == "T1" and body["chat_ids"] == []
    ready = [d for d in decisions if d["key"] not in body["delivered"]]
    return 200, {}, json.dumps({"completions": [], "lesson_decisions": ready}).encode()
  monkeypatch.setattr(api, "request", request)
  asyncio.run(b.deliver_review_completions())
  first, second = api.posts()
  assert first["thread_ts"] == "5.1" and "added to the playbook" in first["text"]
  assert second["thread_ts"] == "5.2" and "isn't in the playbook yet" in second["text"]
  resumed = bridge.Bridge(api, bridge.State(b.state.path))
  resumed.team_id = "T1"
  asyncio.run(resumed.deliver_review_completions())
  assert api.posts() == [first, second]
  assert resumed.state.data["review_completion_receipts"] == []


def test_conversational_approval_routes_by_known_chat_in_current_workspace(tmp_path, monkeypatch):
  api,b=make(tmp_path)
  b.team_id="T1"
  b.state.threads.update({
    "slack:T1:CDEV:2.1":{"chat_id":"shared-chat","channel":"CDEV","thread_ts":"2.1"},
    "slack:T2:COLD:3.1":{"chat_id":"old-workspace","channel":"COLD","thread_ts":"3.1"},
  })
  def request(method,path,body=None,**kwargs):
    assert body["chat_ids"]==["shared-chat"]
    rows=[{"key":f"lesson-{chat}","team":"T1","chat_id":chat,"status":"approved"}
          for chat in ("shared-chat","old-workspace")]
    return 200,{},json.dumps({"completions":[],"lesson_decisions":rows}).encode()
  monkeypatch.setattr(api,"request",request)
  asyncio.run(b.deliver_review_completions())
  [post]=api.posts()
  assert (post["channel"],post["thread_ts"])==("CDEV","2.1")


def test_usage_counts_requests_by_day_person_and_place(tmp_path):
  state = bridge.State(tmp_path / "s.json")
  state.log(user="U1", name="Ana", where="#dev", outcome="sent", level="full")
  state.log(user="U1", name="Ana", where="#dev", outcome="sent", level="full")
  state.log(user="U2", name="Bo", where="a direct message to the Möbius bot", outcome="sent")
  state.log(user="U3", where="#dev", outcome="refused", detail="guest")
  state.log(where="#dev", outcome="scheduled post posted", detail="AI news")
  state.log(where="#dev", outcome="watching: offered help")
  state.log(where="#dev", outcome="learning: learned")
  state.log(where="#dev", outcome="reply failed")
  state.log(outcome="note added")  # not a usage event
  day = state.data["usage"]["days"][time.strftime("%Y-%m-%d", time.gmtime())]
  assert {k: day[k] for k in ("requests", "refused", "scheduled", "offers", "learning", "problems")} == {
    "requests": 3, "refused": 1, "scheduled": 1, "offers": 1, "learning": 1, "problems": 1}
  assert day["people"] == {"U1": {"n": 2, "name": "Ana"}, "U2": {"n": 1, "name": "Bo"}}
  assert day["places"] == {"#dev": 2, "a direct message to the Möbius bot": 1}


def test_usage_seeds_from_the_activity_log_once_and_keeps_every_day(tmp_path):
  path = tmp_path / "s.json"
  path.write_text(json.dumps({"activity": [
    {"user": "U1", "name": "Ana", "where": "#dev", "outcome": "sent", "at": 1796391000},
    {"user": "U1", "name": "Ana", "where": "#dev", "outcome": "sent", "at": 1796300000},
  ]}))
  state = bridge.State(path)
  assert state.data["usage"]["since"] == 1796300000
  assert sum(d["requests"] for d in state.data["usage"]["days"].values()) == 2
  state.save()
  again = bridge.State(path)  # an existing tally is never re-seeded
  assert sum(d["requests"] for d in again.data["usage"]["days"].values()) == 2
  again.data["usage"]["days"].update({f"2020-01-{i:02d}": {"requests": 1} for i in range(1, 32)})
  again.log(user="U1", outcome="sent")
  assert "2020-01-01" in again.data["usage"]["days"]  # usage is kept indefinitely


def test_usage_folds_who_and_where_of_days_past_the_longest_range(tmp_path):
  state = bridge.State(tmp_path / "s.json")
  old = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 120 * 86400))
  older = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 200 * 86400))
  shown = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 89 * 86400))
  days = state.data["usage"]["days"]
  days[older] = {"requests": 2, "people": {"U1": {"n": 2, "name": "Ana"}}, "places": {"#dev": 2}}
  days[old] = {"requests": 3, "people": {"U1": {"n": 1, "name": "Ana B"}, "U2": {"n": 2}},
               "places": {"#dev": 1, "#ops": 2}}
  days[shown] = {"requests": 1, "people": {"U3": {"n": 1}}, "places": {"#dev": 1}}
  state.log(user="U1", name="Ana", where="#dev", outcome="sent")  # a new day folds the old ones
  # The counts stay for the chart; who and where move into one running total.
  assert days[older] == {"requests": 2} and days[old] == {"requests": 3}
  assert state.data["usage"]["earlier"] == {
    "people": {"U1": {"n": 3, "name": "Ana B"}, "U2": {"n": 2}}, "places": {"#dev": 3, "#ops": 2}}
  # A day the 90-day range still shows keeps its own.
  assert days[shown]["people"] == {"U3": {"n": 1}}


# Reply time, models, tokens and cost on the Usage page -------------------------

def today_usage(b):
  return b.state.data["usage"]["days"][time.strftime("%Y-%m-%d", time.gmtime())]


def test_an_answer_counts_its_reply_time_and_model_and_queues_its_cost(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT

  async def flow():
    await b.on_event(ev(type="message", channel_type="im", user="UANA", text="status?", ts="5.5", channel="DANA"))
    api.chats["chat-1"]["effective_agent_settings"] = {"model": "claude-opus-5-5"}
    api.answer("chat-1", "Up to date.")
    await settle(b)

  asyncio.run(flow())
  day = today_usage(b)
  assert day["replies"] == 1 and day["reply_bands"] == {"30s": 1} and day["reply_s"] < 30
  assert day["models"] == {"claude-opus-5-5": 1}
  assert b.state.data["spend_due"]["chat-1"]["kind"] == "requests"
  assert "owner_wait" not in b.state.threads["slack:T1:DANA:5.5"]


def test_an_answer_that_waited_on_the_owner_counts_its_model_but_not_its_time(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT

  async def flow():
    await b.on_event(ev(type="message", channel_type="im", user="UANA", text="restart it", ts="9.0", channel="DANA"))
    api.answer("chat-1", "This needs the owner's restart.", mid="a1", question=True)
    for _ in range(100):
      if api.posts():
        break
      await asyncio.sleep(0.01)
    api.chats["chat-1"]["running"] = True
    await asyncio.sleep(0.05)
    api.chats["chat-1"]["effective_agent_settings"] = {"model": "gpt-5.5"}
    api.answer("chat-1", "Restarted.", mid="a2")
    await settle(b)

  asyncio.run(flow())
  day = today_usage(b)
  assert "replies" not in day and day["models"] == {"gpt-5.5": 1}


def test_a_turn_without_a_written_answer_is_not_timed_but_its_cost_is_counted(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT

  async def flow():
    await b.on_event(ev(type="message", channel_type="im", user="UANA", text="hi", ts="5.5", channel="DANA"))
    api.chats["chat-1"]["running"] = False
    await settle(b)

  asyncio.run(flow())
  assert "replies" not in today_usage(b) and "chat-1" in b.state.data["spend_due"]


def test_reply_times_fall_into_bands_and_keep_the_slowest(tmp_path):
  state = bridge.State(tmp_path / "s.json")
  for seconds in (5, 45, 90, 200, 900):
    state.tally_reply(seconds, "")
  day = state.data["usage"]["days"][time.strftime("%Y-%m-%d", time.gmtime())]
  assert day["reply_bands"] == {"30s": 1, "1m": 1, "2m": 1, "5m": 1, "more": 1}
  assert (day["replies"], day["reply_s"], day["reply_max"]) == (5, 1240, 900)
  assert "models" not in day


def run_row(rid, ended="2026-12-08T11:30:22.501558", tokens=(100, 10), cost=0.25):
  return {"id": rid, "ended_at": ended, "input_tokens": tokens[0], "output_tokens": tokens[1], "cost_usd": cost}


def test_spend_counts_each_finished_run_once_by_the_day_it_ended(tmp_path, monkeypatch):
  api, b = make(tmp_path)
  reports = {"chat-1": {"runs": [run_row("r1"), run_row("r2", ended=None)]}}
  monkeypatch.setattr(api, "chat_usage", lambda chat_id: reports[chat_id], raising=False)
  b.note_spend("chat-1", "scheduled")
  asyncio.run(b.settle_spend())
  day = b.state.data["usage"]["days"]["2026-12-08"]
  assert (day["tokens_in"], day["tokens_out"], day["cost"]) == (100, 10, 0.25)
  assert day["cost_by"] == {"scheduled": 0.25} and day["tokens_by"] == {"scheduled": 110}
  assert "chat-1" in b.state.data["spend_due"]  # r2 is still running
  reports["chat-1"]["runs"][1] = run_row("r2", tokens=(50, 5), cost=None)
  asyncio.run(b.settle_spend())
  asyncio.run(b.settle_spend())  # nothing left to count twice
  assert (day["tokens_in"], day["tokens_out"], day["cost"]) == (150, 15, 0.25)
  assert b.state.data["spend_due"] == {}  # a one-turn chat is forgotten once settled
  assert "spend_unavailable" not in b.state.data["usage"] and b.state.data["usage"]["spend_since"]


def thread_chat(b, scope, chat_id):
  b.state.threads[scope] = {"chat_id": chat_id, "channel": "CDEV", "thread_ts": "1.0"}


def test_a_follow_up_in_the_same_chat_counts_only_its_new_runs(tmp_path, monkeypatch):
  api, b = make(tmp_path)
  thread_chat(b, "slack:T1:CDEV:1.0", "chat-1")
  report = {"runs": [run_row("r1")]}
  monkeypatch.setattr(api, "chat_usage", lambda chat_id: report, raising=False)
  b.note_spend("chat-1", "requests", "slack:T1:CDEV:1.0")
  asyncio.run(b.settle_spend())
  report["runs"].append(run_row("r2", cost=0.5))
  b.note_spend("chat-1", "requests", "slack:T1:CDEV:1.0")
  asyncio.run(b.settle_spend())
  assert b.state.data["usage"]["days"]["2026-12-08"]["cost"] == 0.75
  assert b.state.threads["slack:T1:CDEV:1.0"]["spend_runs"] == 2


def test_an_old_thread_s_follow_up_counts_only_its_new_runs_after_many_other_chats(tmp_path, monkeypatch):
  api, b = make(tmp_path)
  thread_chat(b, "slack:T1:CDEV:1.0", "chat-old")
  reports = {"chat-old": {"runs": [run_row("r1", cost=1.0)]}}
  monkeypatch.setattr(api, "chat_usage", lambda chat_id: reports.get(chat_id, {"runs": []}), raising=False)
  b.note_spend("chat-old", "requests", "slack:T1:CDEV:1.0")
  asyncio.run(b.settle_spend())
  for n in range(600):  # scheduled posts, looks and learning runs, each a fresh chat
    b.note_spend(f"chat-{n}", "scheduled")
  asyncio.run(b.settle_spend())
  reports["chat-old"]["runs"].append(run_row("r2", cost=0.5))
  b.note_spend("chat-old", "requests", "slack:T1:CDEV:1.0")
  asyncio.run(b.settle_spend())
  assert b.state.data["usage"]["days"]["2026-12-08"]["cost"] == 1.5
  assert b.state.data["spend_due"] == {}


def test_a_queued_chat_keeps_its_count_when_its_thread_moves_to_a_new_chat(tmp_path, monkeypatch):
  api, b = make(tmp_path)
  thread_chat(b, "slack:T1:CDEV:1.0", "chat-1")
  report = {"runs": [run_row("r1"), run_row("r2", ended=None)]}
  monkeypatch.setattr(api, "chat_usage", lambda chat_id: report, raising=False)
  b.note_spend("chat-1", "requests", "slack:T1:CDEV:1.0")
  asyncio.run(b.settle_spend())
  thread_chat(b, "slack:T1:CDEV:1.0", "chat-2")  # an approved request starts a new chat there
  report["runs"][1] = run_row("r2")
  asyncio.run(b.settle_spend())
  assert b.state.data["usage"]["days"]["2026-12-08"]["cost"] == 0.5
  assert b.state.data["spend_due"] == {} and "spend_runs" not in b.state.threads["slack:T1:CDEV:1.0"]


def test_a_chat_with_more_than_a_hundred_runs_never_counts_its_old_runs_again(tmp_path, monkeypatch):
  api, b = make(tmp_path)
  thread_chat(b, "slack:T1:CDEV:1.0", "chat-1")
  report = {"runs": [run_row(f"r{n}", cost=0.01) for n in range(101)]}
  monkeypatch.setattr(api, "chat_usage", lambda chat_id: report, raising=False)
  b.note_spend("chat-1", "requests", "slack:T1:CDEV:1.0")
  asyncio.run(b.settle_spend())
  for n in range(2):
    report["runs"].append(run_row(f"new{n}", cost=0.01))
    b.note_spend("chat-1", "requests", "slack:T1:CDEV:1.0")
    asyncio.run(b.settle_spend())
  assert round(b.state.data["usage"]["days"]["2026-12-08"]["cost"], 2) == 1.03


def test_a_moebius_that_hides_chat_usage_from_apps_marks_the_page(tmp_path, monkeypatch):
  api, b = make(tmp_path)
  monkeypatch.setattr(api, "chat_usage", lambda chat_id: None, raising=False)
  b.note_spend("chat-1", "requests")
  b.note_spend("chat-2", "reading")
  asyncio.run(b.settle_spend())
  assert b.state.data["usage"]["spend_unavailable"] is True and b.state.data["spend_due"] == {}
  monkeypatch.setattr(api, "chat_usage", lambda chat_id: {"runs": [run_row("r1")]}, raising=False)
  b.note_spend("chat-3", "requests")
  asyncio.run(b.settle_spend())  # once Möbius allows it, counting starts
  assert "spend_unavailable" not in b.state.data["usage"]


def test_one_chat_s_refusal_keeps_the_other_chats_counts(tmp_path, monkeypatch):
  api, b = make(tmp_path)
  reports = {"chat-1": None, "chat-2": {"runs": [run_row("r1")]}}
  monkeypatch.setattr(api, "chat_usage", lambda chat_id: reports[chat_id], raising=False)
  b.note_spend("chat-1", "requests")
  b.note_spend("chat-2", "reading")
  asyncio.run(b.settle_spend())
  assert "spend_unavailable" not in b.state.data["usage"]
  assert b.state.data["usage"]["days"]["2026-12-08"]["cost_by"] == {"reading": 0.25}
  assert list(b.state.data["spend_due"]) == ["chat-1"]  # tried again until it expires
  b.state.data["spend_due"]["chat-1"]["at"] -= bridge.SPEND_SETTLE_SECONDS + 1
  asyncio.run(b.settle_spend())
  assert b.state.data["spend_due"] == {}


def test_a_usage_read_that_keeps_failing_is_dropped_after_an_hour(tmp_path, monkeypatch):
  api, b = make(tmp_path)

  def broken(chat_id):
    raise RuntimeError("503")

  monkeypatch.setattr(api, "chat_usage", broken, raising=False)
  b.note_spend("chat-1", "requests")
  asyncio.run(b.settle_spend())
  assert "chat-1" in b.state.data["spend_due"]
  b.state.data["spend_due"]["chat-1"]["at"] -= bridge.SPEND_SETTLE_SECONDS + 1
  asyncio.run(b.settle_spend())
  assert b.state.data["spend_due"] == {}


def test_chat_usage_reads_through_the_participant_session(monkeypatch):
  api = bridge.Mobius("http://m", "app-token", "7")
  monkeypatch.setattr(api, "_session", lambda chat_id: ("sess", "inst"))
  answers = {"/api/chats/c1/usage": (200, {}, b'{"runs": [{"id": "r1"}]}'),
             "/api/chats/c2/usage": (403, {}, b'{"detail": "Only an owner token can access this endpoint."}'),
             "/api/chats/c3/usage": (404, {}, b'{"detail": "Not found"}')}
  seen = []

  def request(method, path, body=None, **kw):
    seen.append((path, kw.get("bearer"), kw.get("headers")))
    return answers[path]

  monkeypatch.setattr(api, "request", request)
  assert api.chat_usage("c1") == {"runs": [{"id": "r1"}]}
  assert api.chat_usage("c2") is None
  assert api.chat_usage("c3") == {"runs": []}
  assert seen[0] == ("/api/chats/c1/usage", "sess", {"X-Mobius-Embed-Instance": "inst"})


def test_channel_mentions_are_required_in_existing_and_new_threads_unless_resumed(tmp_path):
  api, b = make(tmp_path)
  api.thread_reply_settings = {"require_mention": False}
  b.bot_user = BOT

  def message(ts, body, root="1.0", *, direct=False, mention=False):
    return ev(type="app_mention" if mention else "message", user="UANA",
              channel_type="im" if direct else "channel",
              channel="DANA" if direct else "CDEV", ts=ts, thread_ts=root,
              text=f"<@{BOT}> {body}" if mention else body)

  async def flow():
    # A chat and a plain follow-up from before the default changes.
    await b.on_event(message("1.0", "first question", mention=True))
    await b.on_event(message("2.0", "ordinary follow-up with automatic replies enabled"))
    api.answer("chat-1", "Existing answer.")
    await settle(b)

    api.thread_reply_settings = None
    b2 = bridge.Bridge(api, bridge.State(b.state.path))
    b2.bot_user = BOT
    before = len(api.mobius)
    await b2.on_event(message("3.0", "plain reply to the existing chat"))
    assert len(api.mobius) == before

    await b2.on_event(message("4.0", "new thread", root="4.0", mention=True))
    api.answer("chat-2", "New answer.")
    await settle(b2)
    before = len(api.mobius)
    await b2.on_event(message("5.0", "plain reply to the new chat", root="4.0"))
    assert len(api.mobius) == before

    await b2.on_event(message("6.0", "resume replies", mention=True))
    b3 = bridge.Bridge(api, bridge.State(b.state.path))
    b3.bot_user = BOT
    await b3.on_event(message("7.0", "ordinary reply after resuming"))
    api.answer("chat-1", "Resumed answer.", mid="a2")
    await settle(b3)

    await b3.on_event(message("8.0", "a DM without a mention", root="8.0", direct=True))
    api.answer("chat-3", "DM answer.")
    await settle(b3)

  asyncio.run(flow())
  assert [p["blocks"][0]["text"] for p in api.posts()] == [
    "Existing answer.", "New answer.", "Resumed answer.", "DM answer.",
  ]
