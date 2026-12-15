"""Per-person access levels: Limited people's Slack chats are confined by
Möbius to web research and Review Bot; Full people run as the owner.

Run: python3 -m pytest -q tests  (from the app folder)
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bridge_core as core  # noqa: E402
from test_bridge import BOT, MEMBER, ev, fast, make, settle  # noqa: E402,F401
from test_schedules import add_schedule, at, finish_runs, make as schedule_bridge  # noqa: E402

ANA = {"id": "UANA", "name": "Ana Kovač"}


def starts(api):
  return [body for m, p, body in api.mobius if p == "/api/app-chats/start"]


def test_people_allowed_before_levels_keep_full_access():
  assert core.level_of({"allowed": [ANA]}, "UANA") == core.FULL
  assert core.level_of({"people": [ANA]}, "UANA") == core.FULL


def test_anyone_not_allowed_or_unreadable_is_limited():
  assert core.level_of({"allowed": [{**ANA, "level": "limited"}]}, "UANA") == core.LIMITED
  assert core.level_of({"allowed": [{**ANA, "level": "boss"}]}, "UANA") == core.LIMITED
  assert core.level_of({"allowed": [ANA]}, "UOTHER") == core.LIMITED
  assert core.level_of(None, "UANA") == core.LIMITED


def test_an_allowed_persons_access_carries_their_level():
  access = core.decide_access(MEMBER, {"allowed": [{**ANA, "level": "limited"}]}, requested=False)
  assert access.allowed and access.level == core.LIMITED


def test_a_limited_person_gets_a_chat_moebius_confines(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT
  api.access = {"allowed": [{**ANA, "level": "limited"}], "blocked": []}

  async def flow():
    await b.on_event(ev(type="app_mention", user="UANA", text=f"<@{BOT}> review my PR", ts="1.0", channel="CDEV"))
    api.answer("chat-1", "Queued.")
    await settle(b)

  asyncio.run(flow())
  [start] = starts(api)
  assert start["agent_access"] == {"scope": "tools", "allow_tools": [
    "review-bot.queue_review", "slack-bridge.read_skill", "web"]}
  assert start["scope"] == "slack:T1:CDEV:1.0:limited"
  assert "limited access" in start["system_prompt"]
  assert "/data/apps/7/schedules.json" not in start["system_prompt"]
  assert b.state.threads["slack:T1:CDEV:1.0:limited"]["level"] == core.LIMITED


def test_a_full_person_keeps_the_bridges_own_access(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT
  api.access = {"allowed": [{**ANA, "level": "full"}], "blocked": []}

  async def flow():
    await b.on_event(ev(type="message", channel_type="im", user="UANA", text="hi", ts="2.0", channel="DANA"))
    api.answer("chat-1", "Hi.")
    await settle(b)

  asyncio.run(flow())
  [start] = starts(api)
  assert "agent_access" not in start and start["scope"] == "slack:T1:DANA:2.0"


def test_narrowing_someone_moves_their_thread_to_a_new_limited_chat(tmp_path):
  api, b = make(tmp_path)
  api.thread_reply_settings = {"require_mention": False}
  b.bot_user = BOT
  api.access = {"allowed": [{**ANA, "level": "full"}], "blocked": []}

  async def flow():
    await b.on_event(ev(type="app_mention", user="UANA", text=f"<@{BOT}> deploy?", ts="3.0", channel="CDEV"))
    api.answer("chat-1", "Which one?")
    await settle(b)
    api.access = {"allowed": [{**ANA, "level": "limited"}], "blocked": []}
    # A plain reply still counts: the thread is known at another level.
    await b.on_event(ev(type="message", channel_type="channel", user="UANA", text="staging",
                        ts="3.1", thread_ts="3.0", channel="CDEV"))
    api.answer("chat-2", "Only someone with full access can deploy.")
    await settle(b)

  asyncio.run(flow())
  first, second = starts(api)
  assert "agent_access" not in first
  assert second["agent_access"]["scope"] == "tools" and second["scope"] == "slack:T1:CDEV:3.0:limited"
  # The limited chat never received the full chat's turn.
  assert not any(p.endswith("/chat-1/messages") for _, p, _ in api.mobius)


def run_once(api, b):
  async def flow():
    await b.tick_schedules(now=at("2026-11-30T09:00:10"))
    await asyncio.sleep(0.02)
    if "chat-1" in api.chats:
      api.answer("chat-1", "News.")
    await finish_runs(b)
  asyncio.run(flow())


def test_a_schedule_runs_web_only_even_for_a_full_creator(tmp_path):
  api, b = make(tmp_path)
  api.access = {"allowed": [{**ANA, "level": "full"}], "blocked": []}
  add_schedule(b)
  run_once(api, b)
  [start] = starts(api)
  assert start["agent_access"] == core.SCHEDULE_ACCESS
  assert any(p.get("channel") == "CDEV" for p in api.posts())


def test_only_the_owner_gives_a_schedule_full_access(tmp_path):
  api, b = schedule_bridge(tmp_path)
  api.access = {"allowed": [{**ANA, "level": "limited"}], "blocked": []}
  item = add_schedule(b)
  api.owner_choices = {"full": [item["id"]]}
  run_once(api, b)
  [start] = starts(api)
  assert "agent_access" not in start


def test_a_schedule_whose_creator_was_blocked_waits_and_the_owner_hears_once(tmp_path):
  api, b = make(tmp_path)
  api.access = {"allowed": [], "blocked": [ANA]}
  item = add_schedule(b)
  run_once(api, b)
  assert starts(api) == [] and api.posts() == []
  last = b.schedule_run(item["id"])["last"]
  assert last["outcome"] == "waiting" and "no longer has access" in last["detail"]
  assert len([p for p in api.pushes() if "didn't post" in p["title"]]) == 1

  async def next_day():
    await b.tick_schedules(now=at("2026-12-01T09:00:10"))
    await finish_runs(b)
  asyncio.run(next_day())
  assert len([p for p in api.pushes() if "didn't post" in p["title"]]) == 1   # told once


def test_a_limited_chat_gets_no_turn_unless_moebius_confirms_the_limit(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT
  api.old_moebius = True
  api.access = {"allowed": [{**ANA, "level": "limited"}], "blocked": []}

  async def flow():
    await b.on_event(ev(type="app_mention", user="UANA", text=f"<@{BOT}> hi", ts="9.0", channel="CDEV"))

  asyncio.run(flow())
  assert starts(api) == []  # no first turn was ever sent
  [post] = api.posts()
  assert "can't enforce that yet" in post["blocks"][0]["text"]
  assert "slack:T1:CDEV:9.0:limited" not in b.state.threads


def test_a_moebius_that_cannot_confine_is_remembered_and_its_empty_chat_hidden(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT
  api.old_moebius = True
  api.access = {"allowed": [{**ANA, "level": "limited"}], "blocked": []}
  patched = []
  json_call = api.json

  def record_patch(method, path, body=None):
    if method == "PATCH":
      patched.append((path, body))
      return {}
    return json_call(method, path, body)

  api.json = record_patch

  async def flow():
    await b.on_event(ev(type="app_mention", user="UANA", text=f"<@{BOT}> hi", ts="9.0", channel="CDEV"))
    await b.on_event(ev(type="app_mention", user="UANA", text=f"<@{BOT}> again", ts="9.1", channel="CDEV"))

  asyncio.run(flow())
  created = [p for _, p, _ in api.mobius if p == "/api/app-chats"]
  assert len(created) == 1                       # the second request made no empty chat
  assert patched and patched[0][1] == {"owner_visible": False}
  assert len(api.posts()) == 2 and all("can't enforce" in p["blocks"][0]["text"] for p in api.posts())


def test_a_limited_chat_is_created_and_confirmed_before_its_turn(tmp_path):
  api, b = make(tmp_path)
  b.bot_user = BOT
  api.access = {"allowed": [{**ANA, "level": "limited"}], "blocked": []}

  async def flow():
    await b.on_event(ev(type="app_mention", user="UANA", text=f"<@{BOT}> hi", ts="9.5", channel="CDEV"))
    api.answer("chat-1", "Hello.")
    await settle(b)

  asyncio.run(flow())
  paths = [p for _, p, _ in api.mobius if p.startswith("/api/app-chats")]
  assert paths == ["/api/app-chats", "/api/app-chats/start"]
  [create] = [body for _, p, body in api.mobius if p == "/api/app-chats"]
  assert create["agent_access"] == core.limited_access("slack-bridge") and "content" not in create
