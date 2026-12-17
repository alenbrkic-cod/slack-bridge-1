"""Scheduled posts: someone allowed asks @mobius in Slack, the agent answers
with a schedule block, and the bridge posts on that schedule.

Run: python3 -m pytest -q tests  (from the app folder)
"""
import asyncio
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bridge  # noqa: E402
import bridge_core as core  # noqa: E402
from test_bridge import BOT, FakeApi, ev, fast, settle  # noqa: E402,F401  (fast: quick polling)

TZ = "Europe/Berlin"
ORIGIN = core.ScheduleOrigin(channel="CDEV", where="#dev-team", user="UANA", user_name="ana")
DAILY = {"action": "add", "title": "AI releases", "instructions": "List today's AI releases.",
         "days": [1, 2, 3, 4, 5, 6, 7], "time": "09:00", "tz": TZ}


def block(cmd) -> str:
  return f"```mobius-schedule\n{json.dumps(cmd)}\n```"


def at(text: str) -> float:
  return datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(TZ)).timestamp()


def apply(text, schedules=(), now_ms=0):
  ids = iter(["s1", "s2", "s3"])
  return core.apply_schedule_blocks(text, ORIGIN, list(schedules), lambda: next(ids), now_ms)


class ScheduleApi(FakeApi):
  owner_choices = {}

  def request(self, method, path, body=None, **kw):
    if method == "GET" and path.endswith("/" + bridge.SCHEDULE_OWNER_FILE):
      self.mobius.append((method, path, body))
      return 200, {}, json.dumps(self.owner_choices).encode()
    return super().request(method, path, body, **kw)

  def published(self):
    saved = [body for m, p, body in self.mobius if m == "PUT" and p.endswith("/schedules.json")]
    return saved[-1]["schedules"] if saved else None


def make(tmp_path):
  api = ScheduleApi()
  b = bridge.Bridge(api, bridge.State(tmp_path / "s.json"), origin="https://m.example")
  b.bot_user = BOT
  return api, b


def add_schedule(b, **changes):
  item = {**DAILY, **changes}
  _, schedules, _ = apply(block(item), now_ms=int(at("2026-11-30T08:00") * 1000))
  b.state.data["schedules"] = schedules
  return schedules[0]


async def finish_runs(b):
  for task in list(b.schedule_tasks.values()):
    await asyncio.wait_for(task, 3)


# Setting one up -------------------------------------------------------------------

def test_a_schedule_block_becomes_a_schedule_for_the_askers_channel():
  text, schedules, changes = apply(f"On it.\n\n{block(DAILY)}", now_ms=5000)
  [item] = schedules
  assert item["channel"] == "CDEV" and item["where"] == "#dev-team"
  assert item["created_by"] == {"id": "UANA", "name": "ana"} and item["since"] == 5000
  assert [c.kind for c in changes] == ["added"]
  assert "mobius-schedule" not in text
  assert text.startswith("On it.") and "every day at 09:00 (Europe/Berlin)" in text and "`s1`" in text


@pytest.mark.parametrize("change, reason", [
  ({"time": "9am"}, "time must be 24-hour"),
  ({"tz": "Mars/Base"}, "tz must be a time zone"),
  ({"days": [0, 8]}, "days must list weekdays"),
  ({"instructions": " "}, "no instructions"),
])
def test_an_unusable_schedule_is_refused_with_the_reason(change, reason):
  text, schedules, changes = apply(block({**DAILY, **change}))
  assert schedules == [] and changes == []
  assert text.startswith("⚠️ Nothing was scheduled") and reason in text


def test_unreadable_block_is_refused_not_posted_raw():
  text, schedules, _ = apply("```mobius-schedule\n{not json\n```")
  assert schedules == [] and "couldn't be read" in text and "{not json" not in text


def test_schedules_are_capped():
  full = [{"id": str(i), "channel": "C"} for i in range(core.MAX_SCHEDULES)]
  text, schedules, _ = apply(block(DAILY), full)
  assert len(schedules) == core.MAX_SCHEDULES and "remove one first" in text


def test_a_schedule_can_only_be_removed_from_where_it_posts():
  _, schedules, _ = apply(block(DAILY))
  elsewhere = core.ScheduleOrigin(channel="COTHER", where="#random", user="UX", user_name="x")
  text, kept, changes = core.apply_schedule_blocks(
    block({"action": "remove", "id": "s1"}), elsewhere, schedules, lambda: "x", 0)
  assert kept == schedules and changes == [] and "remove it from there" in text
  text, kept, changes = apply(block({"action": "remove", "id": "s1"}), schedules)
  assert kept == [] and [c.kind for c in changes] == ["removed"] and "Stopped" in text


# When it is due ------------------------------------------------------------------------

def test_due_once_at_its_time_on_its_days_only():
  item = {**DAILY, "days": [1], "since": int(at("2026-11-29T00:00") * 1000)}  # Mondays
  monday_9 = at("2026-11-30T09:00")
  assert core.schedule_due(item, 0, at("2026-11-30T08:59")) is None
  assert core.schedule_due(item, 0, at("2026-11-30T09:00:30")) == monday_9
  assert core.schedule_due(item, monday_9, at("2026-11-30T09:01")) is None  # already done
  assert core.schedule_due(item, 0, at("2026-12-01T09:01")) is None  # Tuesday


def test_a_moment_missed_by_long_or_from_before_it_existed_is_skipped():
  item = {**DAILY, "since": int(at("2026-11-30T08:00") * 1000)}
  assert core.schedule_due(item, 0, at("2026-11-30T09:45")) is None
  late = {**item, "since": int(at("2026-11-30T09:10") * 1000)}
  assert core.schedule_due(late, 0, at("2026-11-30T09:15")) is None


# The bridge ------------------------------------------------------------------------------

def test_an_answer_with_a_schedule_saves_it_and_tells_the_owner(tmp_path):
  api, b = make(tmp_path)

  async def flow():
    await b.on_event(ev(type="app_mention", user="UANA", text=f"<@{BOT}> daily AI news here",
                        ts="7.0", channel="CDEV"))
    api.answer("chat-1", f"Done.\n\n{block(DAILY)}")
    await settle(b)

  asyncio.run(flow())
  [start] = [body for m, p, body in api.mobius if p == "/api/app-chats/start"]
  assert "mobius-schedule" in start["system_prompt"] and "/data/apps/7/schedules.json" in start["system_prompt"]
  [post] = api.posts()
  assert "mobius-schedule" not in post["blocks"][0]["text"] and "Scheduled *AI releases*" in post["blocks"][0]["text"]
  [item] = b.schedules
  assert item["channel"] == "CDEV" and item["where"] == "#dev" and item["created_by"]["name"] == "ana"
  assert api.published()[0]["when"] == "every day at 09:00 (Europe/Berlin)"
  assert any(p["title"] == "Slack schedule added" for p in api.pushes())


def test_a_due_schedule_posts_its_answer_as_a_new_channel_message_once(tmp_path):
  api, b = make(tmp_path)
  item = add_schedule(b)

  async def flow():
    await b.tick_schedules(now=at("2026-11-30T09:00:10"))
    await asyncio.sleep(0.02)
    api.answer("chat-1", "*AI today*: a new model shipped.")
    await finish_runs(b)
    await b.tick_schedules(now=at("2026-11-30T09:05"))

  asyncio.run(flow())
  [start] = [body for m, p, body in api.mobius if p == "/api/app-chats/start"]
  assert start["system_prompt"] == core.SCHEDULED_SYSTEM_PROMPT
  assert start["content"].startswith("Write the post for ") and "List today's AI releases." in start["content"]
  [post] = api.posts()
  assert post["channel"] == "CDEV" and "thread_ts" not in post
  assert post["blocks"][0]["text"] == "*AI today*: a new model shipped."
  run = b.state.data["schedule_runs"][item["id"]]
  assert run["last"]["outcome"] == "posted" and run["last_text"].startswith("*AI today*")


def test_untagged_reply_to_a_scheduled_post_starts_a_normal_chat_after_restart(tmp_path, monkeypatch):
  api, b = make(tmp_path)
  api.thread_reply_settings = {"require_mention": False}  # replies without a mention are opt-in
  b.team_id = "T1"
  add_schedule(b)
  root = "123.4"
  report = "The new agent release shipped."
  original_slack = api.slack

  def slack(method, params=None, **kw):
    result = original_slack(method, params, **kw)
    if method == "chat.postMessage" and not params.get("thread_ts"):
      return {**result, "channel": "CDEV", "ts": root}
    if method == "conversations.replies":
      raise bridge.SlackError("missing_scope")
    if method == "conversations.history" and params.get("inclusive") == "true":
      return {**result, "messages": [{"user": BOT, "ts": root, "text": report}]}
    return result

  monkeypatch.setattr(api, "slack", slack)

  async def flow():
    await b.tick_schedules(now=at("2026-11-30T09:00:10"))
    await asyncio.sleep(0.02)
    api.answer("chat-1", report)
    await finish_runs(b)

    # The invitation must outlive the schedule job. Unrelated roots still
    # require an @mention, and the schedule's own chat is never resumed.
    reopened = bridge.Bridge(api, bridge.State(b.state.path))
    reopened.team_id = "T1"
    reopened.bot_user = BOT
    await reopened.on_event(ev(type="message", channel_type="group", channel="CDEV",
                               user="UANA", text="unrelated", ts="123.6", thread_ts="123.5"))
    await reopened.on_event(ev(type="message", channel_type="group", channel="CDEV",
                               user="UANA", text="What changed?", ts="123.7", thread_ts=root))
    api.answer("chat-2", "Here are the changes.")
    await settle(reopened)

  asyncio.run(flow())
  scheduled, follow_up = [body for _, path, body in api.mobius if path == "/api/app-chats/start"]
  assert scheduled["system_prompt"] == core.SCHEDULED_SYSTEM_PROMPT
  assert follow_up["scope"] == f"slack:T1:CDEV:{root}"
  assert follow_up["content"].startswith("What changed?")
  assert report in follow_up["content"]
  assert not any(path == "/api/chats/chat-1/messages" for _, path, _ in api.mobius)
  assert api.posts()[-1]["thread_ts"] == root


def test_the_next_run_sees_the_previous_post(tmp_path):
  api, b = make(tmp_path)
  item = add_schedule(b)
  b.state.data["schedule_runs"][item["id"]] = {"slot": at("2026-11-30T09:00"), "last_text": "Yesterday's news."}

  async def flow():
    await b.tick_schedules(now=at("2026-12-01T09:00:10"))
    await asyncio.sleep(0.02)
    for task in b.schedule_tasks.values():
      task.cancel()

  asyncio.run(flow())
  [start] = [body for m, p, body in api.mobius if p == "/api/app-chats/start"]
  assert start["content"].endswith("Your previous post, for reference:\n\nYesterday's news.")


def test_skip_posts_nothing(tmp_path):
  api, b = make(tmp_path)
  item = add_schedule(b)

  async def flow():
    await b.tick_schedules(now=at("2026-11-30T09:00:10"))
    await asyncio.sleep(0.02)
    api.answer("chat-1", "SKIP: nothing new today")
    await finish_runs(b)

  asyncio.run(flow())
  assert api.posts() == []
  assert b.state.data["schedule_runs"][item["id"]]["last"]["outcome"] == "skipped"
  assert not any("didn't post" in p["title"] for p in api.pushes())


def test_a_question_instead_of_a_post_fails_and_tells_the_owner(tmp_path):
  api, b = make(tmp_path)
  add_schedule(b)

  async def flow():
    await b.tick_schedules(now=at("2026-11-30T09:00:10"))
    await asyncio.sleep(0.02)
    api.answer("chat-1", "Which models?", question=True)
    await finish_runs(b)

  asyncio.run(flow())
  assert api.posts() == []
  assert any(p["title"] == "“AI releases” didn't post" for p in api.pushes())


def test_paused_schedules_wait_and_deleted_ones_are_dropped(tmp_path):
  api, b = make(tmp_path)
  item = add_schedule(b)
  api.owner_choices = {"paused": [item["id"]]}
  asyncio.run(b.tick_schedules(now=at("2026-11-30T09:00:10")))
  assert not b.schedule_tasks and b.schedules
  api.owner_choices = {"deleted": [item["id"]]}
  asyncio.run(b.tick_schedules(now=at("2026-11-30T09:00:20")))
  assert b.schedules == [] and api.published() == []


def stopped_mid_run(tmp_path, stop):
  """A run that is writing its post when ``stop(api, b, item)`` happens."""
  api, b = make(tmp_path)
  item = add_schedule(b)

  async def flow():
    await b.tick_schedules(now=at("2026-11-30T09:00:10"))
    await asyncio.sleep(0.02)
    task = b.schedule_tasks[item["id"]]
    await stop(api, b, item)
    api.answer("chat-1", "A post nobody wants now.")
    try:
      await asyncio.wait_for(task, 3)
    except asyncio.CancelledError:
      pass
    await asyncio.sleep(0)
    return task

  return api, b, item, asyncio.run(flow())


def test_deleting_a_schedule_while_its_post_is_written_posts_nothing(tmp_path):
  async def delete(api, b, item):
    api.owner_choices = {"deleted": [item["id"]]}
    await b.tick_schedules(now=at("2026-11-30T09:00:20"))

  api, b, item, task = stopped_mid_run(tmp_path, delete)
  assert task.cancelled() and api.posts() == [] and b.schedules == []


def test_deleting_just_before_the_post_goes_out_still_posts_nothing(tmp_path):
  async def delete(api, b, item):
    api.owner_choices = {"deleted": [item["id"]]}   # seen only by the check before posting

  api, b, item, _ = stopped_mid_run(tmp_path, delete)
  assert api.posts() == []
  assert b.schedule_run(item["id"])["last"]["outcome"] == "stopped"


def test_pausing_a_schedule_while_its_post_is_written_posts_nothing(tmp_path):
  async def pause(api, b, item):
    api.owner_choices = {"paused": [item["id"]]}

  api, b, item, _ = stopped_mid_run(tmp_path, pause)
  assert api.posts() == []
  last = b.schedule_run(item["id"])["last"]
  assert last["outcome"] == "stopped" and "paused" in last["detail"]
  assert not any("didn't post" in p["title"] for p in api.pushes())


def test_stopping_a_schedule_from_slack_while_its_post_is_written_posts_nothing(tmp_path):
  async def remove(api, b, item):
    thread = {"channel": "CDEV", "where": "#dev-team", "asker": {"id": "UANA", "name": "ana"},
              "level": "full"}
    text = await b.apply_schedule_blocks(thread, block({"action": "remove", "id": item["id"]}))
    assert "Stopped" in text

  api, b, item, task = stopped_mid_run(tmp_path, remove)
  assert task.cancelled() and api.posts() == []


def test_a_post_owed_from_before_a_pause_is_dropped_not_posted_late(tmp_path):
  api, b = make(tmp_path)
  item = add_schedule(b)
  b.schedule_run(item["id"])["pending"] = {"chat_id": "chat-9", "since": 0, "started": 0}
  api.owner_choices = {"paused": [item["id"]]}
  asyncio.run(b.tick_schedules(now=at("2026-11-30T09:20")))
  run = b.schedule_run(item["id"])
  assert "pending" not in run and run["last"]["outcome"] == "stopped" and not b.schedule_tasks


def test_only_its_creator_or_someone_with_full_access_can_stop_a_schedule():
  _, schedules, _ = apply(block(DAILY))         # set up by ana (UANA) in #dev-team
  remove = block({"action": "remove", "id": "s1"})
  ben = core.ScheduleOrigin(channel="CDEV", where="#dev-team", user="UBEN", user_name="ben")
  text, kept, changes = core.apply_schedule_blocks(remove, ben, schedules, lambda: "x", 0)
  assert kept == schedules and changes == [] and "Only ana or someone with full access" in text
  full_ben = core.ScheduleOrigin(channel="CDEV", where="#dev-team", user="UBEN", user_name="ben",
                                 level=core.FULL)
  _, kept, _ = core.apply_schedule_blocks(remove, full_ben, schedules, lambda: "x", 0)
  assert kept == []


def test_unreadable_owner_choices_post_nothing(tmp_path):
  api, b = make(tmp_path)
  add_schedule(b)
  api.owner_choices = None

  def broken(method, path, body=None, **kw):
    return 503, {}, b"{}"
  api.request = broken
  asyncio.run(b.tick_schedules(now=at("2026-11-30T09:00:10")))
  assert not b.schedule_tasks


def test_a_post_being_written_survives_a_new_run_of_the_bridge(tmp_path):
  api, b = make(tmp_path)
  add_schedule(b)

  async def first_run():
    await b.tick_schedules(now=at("2026-11-30T09:00:10"))
    await asyncio.sleep(0.02)
    for task in b.schedule_tasks.values():
      task.cancel()
    await asyncio.sleep(0)

  asyncio.run(first_run())
  b.state.save()
  b2 = bridge.Bridge(api, bridge.State(tmp_path / "s.json"))

  async def second_run():
    await b2.tick_schedules(now=at("2026-11-30T09:20"))
    api.answer("chat-1", "Late but here.")
    await finish_runs(b2)

  asyncio.run(second_run())
  assert len([p for m, p, _ in api.mobius if p == "/api/app-chats/start"]) == 1
  assert [p["blocks"][0]["text"] for p in api.posts()] == ["Late but here."]


def test_a_thread_from_before_schedules_still_names_its_channel(tmp_path):
  api, b = make(tmp_path)
  thread = {"chat_id": "chat-9", "channel": "CDEV", "thread_ts": "1.0"}
  text = asyncio.run(b.apply_schedule_blocks(thread, block(DAILY)))
  [item] = b.schedules
  assert item["where"] == "#dev" and item["created_by"]["name"] == "someone in Slack"
  assert "Scheduled *AI releases*" in text


# Posting in another channel ----------------------------------------------------------------

DM = core.ScheduleOrigin(channel="DUSER", where="a direct message to the Möbius bot",
                         user="UANA", user_name="ana")
DEV = core.ScheduleTarget(channel="CDEV", where="#dev-team")


def test_a_block_naming_another_channel_lists_it_for_checking():
  text = block({**DAILY, "channel": "#dev-team"}) + block(DAILY) + block({"action": "remove", "id": "x", "channel": "#a"})
  assert core.requested_channels(text) == ["#dev-team"]


def test_channel_refs_accept_links_ids_and_names():
  assert core.channel_ref("<#C0ABC123XYZ|dev-team>") == ("id", "C0ABC123XYZ")
  assert core.channel_ref("C0ABC123XYZ") == ("id", "C0ABC123XYZ")
  assert core.channel_ref("#Dev-Team") == ("name", "dev-team")
  assert core.channel_ref("not a channel!") is None


def test_a_confirmed_channel_gets_the_posts_and_remembers_where_it_was_asked():
  text, [item], [change] = core.apply_schedule_blocks(
    block({**DAILY, "channel": "#dev-team"}), DM, [], lambda: "s1", 0, {"#dev-team": DEV})
  assert item["channel"] == "CDEV" and item["where"] == "#dev-team"
  assert item["asked_in"] == "DUSER" and change.elsewhere
  assert "posting in #dev-team" in text


def test_an_unconfirmed_channel_is_refused_with_the_reason():
  text, schedules, changes = core.apply_schedule_blocks(
    block({**DAILY, "channel": "#secret"}), DM, [], lambda: "s1", 0,
    {"#secret": "you're not a member of #secret"})
  assert schedules == [] and changes == [] and "not a member of #secret" in text
  text, schedules, _ = core.apply_schedule_blocks(
    block({**DAILY, "channel": "#unchecked"}), DM, [], lambda: "s1", 0)
  assert schedules == [] and "couldn't be checked" in text


def test_a_schedule_set_up_elsewhere_can_be_removed_from_either_place():
  _, schedules, _ = core.apply_schedule_blocks(
    block({**DAILY, "channel": "#dev-team"}), DM, [], lambda: "s1", 0, {"#dev-team": DEV})
  remove = block({"action": "remove", "id": "s1"})
  for where in (DM, ORIGIN):  # the DM it was set up in, and #dev-team where it posts
    _, kept, changes = core.apply_schedule_blocks(remove, where, schedules, lambda: "x", 0)
    assert kept == [] and changes[0].kind == "removed"
  other = core.ScheduleOrigin(channel="COTHER", where="#random", user="UX", user_name="x")
  _, kept, _ = core.apply_schedule_blocks(remove, other, schedules, lambda: "x", 0)
  assert kept == schedules


class ChannelsApi(ScheduleApi):
  bot_in = {"CDEV": "dev-team", "CPRIV": "secret"}
  members = {"CDEV": ["UANA", "UBOB"], "CPRIV": ["UBOB"]}

  def slack(self, method, params=None, **kw):
    if method == "users.conversations":
      self.calls.append((method, params or {}))
      return {"ok": True, "channels": [{"id": i, "name": n} for i, n in self.bot_in.items()]}
    if method == "conversations.members":
      self.calls.append((method, params or {}))
      return {"ok": True, "members": self.members.get(params["channel"], [])}
    return super().slack(method, params, **kw)


def channels_bridge(tmp_path):
  api = ChannelsApi()
  b = bridge.Bridge(api, bridge.State(tmp_path / "s.json"), origin="https://m.example")
  b.bot_user = BOT
  return api, b


def test_the_bridge_checks_bot_and_asker_membership_with_slack(tmp_path):
  _, b = channels_bridge(tmp_path)

  async def check():
    return [await b.schedule_target(raw, "UANA")
            for raw in ("#dev-team", "<#CDEV|dev-team>", "#secret", "#elsewhere", "<#CNOPE|x>")]

  ok, ok_link, not_member, bot_absent, bot_absent_id = asyncio.run(check())
  assert ok == ok_link == DEV
  assert "not a member of #secret" in not_member
  assert "isn't in #elsewhere" in bot_absent and "isn't in" in bot_absent_id


def test_a_dm_schedule_for_a_channel_saves_quietly_and_tells_only_the_owner(tmp_path):
  api, b = channels_bridge(tmp_path)
  thread = {"channel": "DUSER", "where": "a direct message to the Möbius bot",
            "asker": {"id": "UANA", "name": "ana"}}

  text = asyncio.run(b.apply_schedule_blocks(thread, block({**DAILY, "channel": "#dev-team"})))
  assert "posting in #dev-team" in text
  [item] = b.schedules
  assert item["channel"] == "CDEV" and item["asked_in"] == "DUSER"
  assert api.posts() == []  # nothing is announced in the channel it posts in
  [push] = [p for p in api.pushes() if p["title"] == "Slack schedule added"]
  assert "from a direct message" in push["body"]


# One-time posts and direct messages to one person --------------------------------

ONCE = {**{k: v for k, v in DAILY.items() if k != "days"},
        "title": "Review reminder", "date": "2026-12-08", "time": "16:00",
        "instructions": "Check whether Ben has reviewed PR 123; if he has, answer SKIP:."}
BEN = core.ScheduleTarget(channel="UBEN", where="a direct message to Ben Novak",
                            to={"id": "UBEN", "name": "Ben Novak"})
FULL_ANA = core.ScheduleOrigin(channel="DANA", where="a direct message to the Möbius bot",
                               user="UANA", user_name="ana", level=core.FULL)


def test_a_one_time_post_runs_once_at_its_moment_and_then_ends():
  text, [item], _ = core.apply_schedule_blocks(
    block(ONCE), ORIGIN, [], lambda: "s1", int(at("2026-12-08T12:00") * 1000))
  assert item["date"] == "2026-12-08" and item["days"] == []
  assert "once on Tue 8 Dec 2026 at 16:00 (Europe/Berlin)" in text
  four = at("2026-12-08T16:00")
  assert core.schedule_due(item, 0, at("2026-12-08T15:59")) is None
  assert core.schedule_due(item, 0, at("2026-12-08T16:00:20")) == four
  assert core.schedule_due(item, four, at("2026-12-09T16:00:20")) is None  # never again
  ran = {"slot": four, "last": {"outcome": "posted", "at": int(four) + 60}}
  assert not core.one_time_over(item, ran, at("2026-12-09T15:00"))
  assert core.one_time_over(item, ran, at("2026-12-09T16:30"))
  assert not core.one_time_over(item, {}, at("2026-12-20T16:30"))  # never ran: recorded as missed first
  assert not core.one_time_over({**DAILY, "since": 0}, {"slot": four}, at("2026-12-20T16:30"))


@pytest.mark.parametrize("change, reason", [
  ({"date": "8.12.2026"}, "date must be YYYY-MM-DD"),
  ({"time": "11:00"}, "already passed"),
  ({"date": "2028-01-01"}, "at most 366 days ahead"),
])
def test_an_unusable_one_time_post_is_refused(change, reason):
  text, schedules, _ = core.apply_schedule_blocks(
    block({**ONCE, **change}), ORIGIN, [], lambda: "s1", int(at("2026-12-08T12:00") * 1000))
  assert schedules == [] and reason in text


def test_a_post_to_a_person_goes_to_their_direct_message_and_names_who_set_it_up():
  cmd = {**ONCE, "to": "@Ben"}
  assert core.requested_people(block(cmd)) == ["@Ben"]
  text, [item], [change] = core.apply_schedule_blocks(
    block(cmd), FULL_ANA, [], lambda: "s1", int(at("2026-12-08T12:00") * 1000), people={"@Ben": BEN})
  assert item["channel"] == "UBEN" and item["to"] == {"id": "UBEN", "name": "Ben Novak"}
  assert "posting in a direct message to Ben Novak" in text and change.elsewhere
  assert core.post_text(item, "Please review PR 123.") == (
    "Please review PR 123.\n\n_Sent by the Möbius bot for ana._")
  mine = {**item, "to": {"id": "UANA", "name": "ana"}}
  assert core.post_text(mine, "Hi.") == "Hi."


def test_only_full_access_may_message_someone_else_but_anyone_may_message_themselves():
  limited = core.ScheduleOrigin(channel="CDEV", where="#dev-team", user="UANA", user_name="ana")
  now = int(at("2026-12-08T12:00") * 1000)
  text, schedules, _ = core.apply_schedule_blocks(
    block({**ONCE, "to": "@Ben"}), limited, [], lambda: "s1", now, people={"@Ben": BEN})
  assert schedules == [] and "only someone with full access" in text
  me = core.ScheduleTarget(channel="UANA", where="a direct message to ana", to={"id": "UANA", "name": "ana"})
  _, [item], _ = core.apply_schedule_blocks(
    block({**ONCE, "to": "@ana"}), limited, [], lambda: "s1", now, people={"@ana": me})
  assert item["channel"] == "UANA"


def test_a_person_slack_refused_or_both_targets_is_refused():
  now = int(at("2026-12-08T12:00") * 1000)
  text, schedules, _ = core.apply_schedule_blocks(
    block({**ONCE, "to": "@Nobody"}), FULL_ANA, [], lambda: "s1", now,
    people={"@Nobody": "nobody in this Slack workspace is called @Nobody"})
  assert schedules == [] and "nobody in this Slack workspace" in text
  text, schedules, _ = core.apply_schedule_blocks(
    block({**ONCE, "to": "@Ben", "channel": "#dev-team"}), FULL_ANA, [], lambda: "s1", now,
    {"#dev-team": DEV}, {"@Ben": BEN})
  assert schedules == [] and "not both" in text


def test_the_person_it_messages_may_stop_it_from_their_own_direct_message():
  _, schedules, _ = core.apply_schedule_blocks(
    block({**ONCE, "to": "@Ben"}), FULL_ANA, [], lambda: "s1",
    int(at("2026-12-08T12:00") * 1000), people={"@Ben": BEN})
  ben = core.ScheduleOrigin(channel="DBEN", where="a direct message to the Möbius bot",
                              user="UBEN", user_name="ben")
  _, kept, changes = core.apply_schedule_blocks(
    block({"action": "remove", "id": "s1"}), ben, schedules, lambda: "x", 0)
  assert kept == [] and changes[0].kind == "removed"


def test_person_refs_and_name_matching():
  assert core.person_ref("<@U0BEN123|ben>") == ("id", "U0BEN123")
  assert core.person_ref("U0BEN123") == ("id", "U0BEN123")
  assert core.person_ref("@Ben  Novak") == ("name", "ben novak")
  users = [
    {"id": "U1", "real_name": "Ben Novak", "profile": {"display_name": "", "real_name": "Ben Novak"}},
    {"id": "U2", "real_name": "Ben Bot", "is_bot": True},
    {"id": "U3", "real_name": "Ana Ben", "profile": {"display_name": "ana"}},
    {"id": "U4", "name": "ben.old", "deleted": True},
  ]
  assert [u["id"] for u in core.people_named(users, "ben")] == ["U1"]
  assert [u["id"] for u in core.people_named(users, "ana")] == ["U3"]
  twins = users + [{"id": "U5", "real_name": "Ben Horvat"}]
  assert [u["id"] for u in core.people_named(twins, "ben")] == ["U1", "U5"]


class PeopleApi(ScheduleApi):
  workspace = [
    {"id": "UBEN", "team_id": "T1", "real_name": "Ben Novak",
     "profile": {"display_name": "Ben", "real_name": "Ben Novak"}},
    {"id": "UEMA", "team_id": "T1", "real_name": "Ema Ben", "profile": {"display_name": "ema"}},
    {"id": "UOUT", "team_id": "TOTHER", "real_name": "Olga Out", "profile": {"display_name": "olga"}},
    {"id": "UGST", "team_id": "T1", "is_restricted": True, "real_name": "Gus Guest", "profile": {}},
  ]

  def slack(self, method, params=None, **kw):
    if method == "users.list":
      self.calls.append((method, params or {}))
      return {"ok": True, "members": self.workspace}
    if method == "users.info" and params["user"] not in self.users:
      self.calls.append((method, params or {}))
      return {"ok": True, "user": next(u for u in self.workspace if u["id"] == params["user"])}
    return super().slack(method, params, **kw)


def test_the_bridge_finds_the_person_and_only_messages_people_who_may_use_the_bot(tmp_path):
  api = PeopleApi()
  b = bridge.Bridge(api, bridge.State(tmp_path / "s.json"), origin="https://m.example")
  b.bot_user, b.team_id = BOT, "T1"

  async def check():
    return [await b.schedule_person(raw) for raw in ("@Ben", "<@UBEN>", "@Olga", "@Gus Guest", "@Zed")]

  by_name, by_id, outsider, guest, nobody = asyncio.run(check())
  assert by_name == by_id == core.ScheduleTarget(
    channel="UBEN", where="a direct message to Ben Novak", to={"id": "UBEN", "name": "Ben Novak"})
  assert "can't use the Möbius bot" in outsider and "can't use the Möbius bot" in guest
  assert "nobody in this Slack workspace" in nobody
  assert sum(1 for m, _ in api.calls if m == "users.list") == 1  # looked up once, then kept


def test_a_reminder_for_someone_is_sent_to_them_once_and_then_ends(tmp_path, monkeypatch):
  api = PeopleApi()
  b = bridge.Bridge(api, bridge.State(tmp_path / "s.json"), origin="https://m.example")
  b.bot_user, b.team_id = BOT, "T1"
  thread = {"channel": "DANA", "where": "a direct message to the Möbius bot", "level": core.FULL,
            "asker": {"id": "UANA", "name": "ana"}}
  b.state.data["schedules"] = []

  async def flow():
    # Set up at 12:00, as a Full-access person would from their DM with the bot.
    real = time.time
    bridge.time.time = lambda: at("2026-12-08T12:00")
    try:
      text = await b.apply_schedule_blocks(thread, block({**ONCE, "to": "@Ben"}))
    finally:
      bridge.time.time = real
    # The expiry check compares the actual run timestamp to the simulated tick.
    monkeypatch.setattr(bridge.time, "time", lambda: at("2026-12-08T16:00:10"))
    await b.tick_schedules(now=at("2026-12-08T16:00:10"))
    await asyncio.sleep(0.02)
    api.answer("chat-1", "Hi Ben, PR 123 is still waiting for your review.")
    await finish_runs(b)
    await b.tick_schedules(now=at("2026-12-08T16:05"))
    kept = list(b.schedules)
    await b.tick_schedules(now=at("2026-12-09T16:30"))
    return text, kept

  text, kept = asyncio.run(flow())
  assert "once on Tue 8 Dec 2026 at 16:00" in text and "Ben Novak" in text
  [start] = [body for m, p, body in api.mobius if p == "/api/app-chats/start"]
  assert "It goes to a direct message to Ben Novak" in start["content"]
  [post] = api.posts()
  assert post["channel"] == "UBEN" and "thread_ts" not in post
  assert post["blocks"][0]["text"].endswith("_Sent by the Möbius bot for ana._")
  assert len(kept) == 1 and b.schedules == []  # listed for a day, then gone


def reminder_for_ben(tmp_path):
  """A Bridge with Full Ana's one-time reminder to Ben for 16:00 on 8 Dec."""
  api = PeopleApi()
  b = bridge.Bridge(api, bridge.State(tmp_path / "s.json"), origin="https://m.example")
  b.bot_user, b.team_id = BOT, "T1"
  _, schedules, _ = core.apply_schedule_blocks(
    block({**ONCE, "to": "@Ben"}), FULL_ANA, [], lambda: "s1",
    int(at("2026-12-08T12:00") * 1000), people={"@Ben": BEN})
  b.state.data["schedules"] = schedules
  return api, b


BLOCKED_BEN = {"allowed": [{"id": "UANA", "name": "Ana Kovač"}],
               "blocked": [{"id": "UBEN", "name": "Ben Novak"}]}


def test_a_dm_to_someone_blocked_after_it_was_set_up_waits_and_is_never_sent(tmp_path):
  api, b = reminder_for_ben(tmp_path)
  api.access = BLOCKED_BEN

  async def flow():
    await b.tick_schedules(now=at("2026-12-08T16:00:10"))
    await finish_runs(b)

  asyncio.run(flow())
  assert api.posts() == [] and not [p for m, p, _ in api.mobius if p == "/api/app-chats/start"]
  last = b.schedule_run("s1")["last"]
  assert last == {"outcome": "missed", "at": last["at"],
                  "detail": "Ben Novak can't use the bot any more, so it wasn't sent."}
  assert len([p for p in api.pushes() if "didn't post" in p["title"]]) == 1

  async def unblocked():  # its moment is used up: it says so, and never sends later
    api.access = PeopleApi.access
    await b.tick_schedules(now=at("2026-12-08T16:10"))
    await finish_runs(b)
  asyncio.run(unblocked())
  assert api.posts() == []


def test_a_recurring_dm_to_someone_blocked_waits_until_they_are_let_back_in(tmp_path):
  api, b = reminder_for_ben(tmp_path)
  daily = {k: v for k, v in b.schedules[0].items() if k != "date"}
  b.state.data["schedules"] = [{**daily, "days": [1, 2, 3, 4, 5, 6, 7]}]
  api.access = BLOCKED_BEN

  async def flow():
    await b.tick_schedules(now=at("2026-12-08T16:00:10"))
    await finish_runs(b)

  asyncio.run(flow())
  last = b.schedule_run("s1")["last"]
  assert last["outcome"] == "waiting" and last["detail"].startswith("Waiting: Ben Novak can't use the bot")
  assert "posts again if they get access back" in last["detail"] and api.posts() == []


def test_a_dm_whose_recipient_is_blocked_while_it_is_written_is_not_sent(tmp_path):
  api, b = reminder_for_ben(tmp_path)

  async def flow():
    await b.tick_schedules(now=at("2026-12-08T16:00:10"))
    await asyncio.sleep(0.02)
    api.access = BLOCKED_BEN
    api.answer("chat-1", "Hi Ben, PR 123 is still waiting for your review.")
    await finish_runs(b)

  asyncio.run(flow())
  assert api.posts() == []
  assert b.schedule_run("s1")["last"]["outcome"] == "missed"


def missed_reminder(tmp_path, ticks):
  """Ben's 16:00 reminder after ``ticks``: (time, owner's choices) pairs."""
  api, b = reminder_for_ben(tmp_path)

  async def flow():
    for when, choices in ticks:
      api.owner_choices = choices
      await b.tick_schedules(now=at(when))
      await finish_runs(b)

  asyncio.run(flow())
  return api, b


def told(api):
  return len([p for p in api.pushes() if "didn't post" in p["title"]])


def test_a_one_time_post_missed_while_the_bridge_was_off_shows_as_missed_and_tells_the_owner(tmp_path):
  api, b = missed_reminder(tmp_path, [("2026-12-08T17:00", {}), ("2026-12-08T17:05", {})])
  assert api.posts() == [] and not b.schedule_tasks
  [item] = api.published()
  assert item["last"]["outcome"] == "missed" and "wasn't running" in item["last"]["detail"]
  assert told(api) == 1  # once


def test_a_one_time_post_missed_in_an_outage_longer_than_a_day_is_still_recorded(tmp_path):
  api, b = missed_reminder(tmp_path, [("2026-12-09T17:00", {})])   # back 25 hours later
  [item] = api.published()
  assert item["last"]["outcome"] == "missed" and told(api) == 1
  assert any(e.get("outcome") == "scheduled post missed" for e in b.state.data["activity"])

  async def later(when):
    await b.tick_schedules(now=at(when))
  asyncio.run(later("2026-12-10T16:55"))
  assert b.schedules  # shown for a day from when it was recorded
  asyncio.run(later("2026-12-10T17:05"))
  assert b.schedules == []


def test_a_one_time_post_paused_at_its_moment_is_missed_without_a_notification(tmp_path):
  paused = {"paused": ["s1"]}
  api, b = missed_reminder(tmp_path, [("2026-12-08T16:00:10", paused), ("2026-12-08T16:45", {})])
  assert api.posts() == []
  last = b.schedule_run("s1")["last"]
  assert last["outcome"] == "missed" and "paused at its time" in last["detail"] and told(api) == 0


def test_pausing_after_an_outage_does_not_hide_the_outage(tmp_path):
  api, b = missed_reminder(tmp_path, [("2026-12-08T17:00", {"paused": ["s1"]})])
  last = b.schedule_run("s1")["last"]
  assert "wasn't running" in last["detail"] and told(api) == 1


def test_a_recurring_post_missed_by_too_long_is_not_reported():
  assert core.one_time_missed({**DAILY, "since": 0}, 0, at("2026-11-30T11:00")) is None


def test_someone_without_full_access_can_only_look_up_themselves(tmp_path):
  api = PeopleApi()
  b = bridge.Bridge(api, bridge.State(tmp_path / "s.json"), origin="https://m.example")
  b.bot_user, b.team_id = BOT, "T1"
  ema = core.ScheduleOrigin(channel="DEMA", where="a direct message to the Möbius bot",
                            user="UEMA", user_name="ema", level=core.LIMITED)

  async def check():
    return [await b.schedule_person(raw, ema) for raw in ("@Ben", "<@UBEN>", "@ema", "<@UEMA>")]

  ben_name, ben_id, me_name, me_id = asyncio.run(check())
  assert ben_name == ben_id == "only someone with full access can send direct messages to other people"
  assert me_name == me_id == core.ScheduleTarget(
    channel="UEMA", where="a direct message to Ema Ben", to={"id": "UEMA", "name": "Ema Ben"})
  assert not any(m == "users.list" for m, _ in api.calls)  # nobody else's names were read


def test_a_post_set_up_in_a_dm_is_described_as_sent_by_the_bot_to_its_creator():
  dm = {"channel": "DANA", "where": "a direct message to the Möbius bot",
        "created_by": {"id": "UANA", "name": "Ana"}, "instructions": "x"}
  assert core.schedule_destination(dm) == "a direct message from the Möbius bot to Ana"
  assert core.schedule_destination({"channel": "C1", "where": "#dev"}) == "#dev"
  assert "It goes to a direct message from the Möbius bot to Ana" in core.scheduled_request(dm, "today")


def edit(cmd, schedules, *, user="UANA", level=core.FULL, choices=None, now_ms=0):
  elsewhere = core.ScheduleOrigin("DANA", "a direct message", user, "ana", level)
  editor = core.ScheduleEditor(user, level, choices or {})
  return core.apply_schedule_blocks(
    block({"action": "edit", **cmd}), elsewhere, schedules, None, now_ms, editor=editor)


def test_edit_changes_only_requested_fields_even_at_the_schedule_limit():
  _, [item], _ = apply(block(DAILY))
  full = [item, *[{"id": str(i)} for i in range(core.MAX_SCHEDULES - 1)]]
  text, updated, [change] = edit(
    {"schedule": "ai RELEASES", "instructions": "Only post significant releases."},
    full, choices={"paused": ["s1"], "full": ["s1"]}, now_ms=5000)
  assert change.kind == "edited"
  assert updated == [{**item, "instructions": "Only post significant releases."}, *full[1:]]
  assert "🗓️ Updated *" in text and "#dev-team" not in text


@pytest.mark.parametrize("user, level, choices, expected", [
  ("UBEN", core.FULL, {}, "No schedule you created matches"),
  ("UANA", core.LIMITED, {"full": ["s1"]}, "requires Full access"),
  ("UANA", core.FULL, {"deleted": ["s1"]}, "No schedule you created matches"),
])
def test_edit_does_not_override_creator_or_owner_access(user, level, choices, expected):
  _, schedules, _ = apply(block(DAILY))
  text, updated, changes = edit(
    {"id": "s1", "instructions": "Changed."}, schedules, user=user, level=level, choices=choices)
  assert updated == schedules and changes == []
  assert expected in text and "AI releases" not in text and "#dev-team" not in text


@pytest.mark.parametrize("cmd", [
  {"instructions": "Changed."}, {"title": "Renamed"}, {"time": "10:00"},
])
def test_a_creator_now_limited_cannot_change_what_a_schedule_sends_someone_else(cmd):
  _, schedules, _ = core.apply_schedule_blocks(
    block({**DAILY, "to": "@Ben"}), FULL_ANA, [], lambda: "s1", 0, people={"@Ben": BEN})
  text, updated, changes = edit({"id": "s1", **cmd}, schedules, level=core.LIMITED)
  assert updated == schedules and changes == []
  assert "only someone with full access can change a schedule that sends direct messages" in text
  _, [mine], _ = core.apply_schedule_blocks(
    block({**DAILY, "to": "@ana"}), FULL_ANA, [], lambda: "s1", 0, people={"@ana": core.ScheduleTarget(
      channel="UANA", where="a direct message to ana", to={"id": "UANA", "name": "ana"})})
  _, [own], [change] = edit({"id": "s1", **cmd}, [mine], level=core.LIMITED)
  assert change.kind == "edited" and own["to"] == mine["to"]
  _, [full], [change] = edit({"id": "s1", **cmd}, schedules, level=core.FULL)
  assert change.kind == "edited" and full["to"] == schedules[0]["to"]


@pytest.mark.parametrize("patch", [
  {"channel": "#unchecked"}, {"to": "UNCHECKED"}, {"since": 99}, {"full": True},
  {"time": "early"}, {"days": [0]}, {"date": "2026-12-01", "days": [2]},
])
def test_edit_rejects_bad_timing_or_any_attempt_to_change_protected_fields(patch):
  _, schedules, _ = apply(block(DAILY))
  text, updated, changes = edit({"id": "s1", "instructions": "Changed.", **patch}, schedules)
  assert updated == schedules and changes == []
  assert "No schedule was changed" in text


def move(cmd, schedules, *, user="UANA", level=core.FULL, targets=None, people=None):
  origin = core.ScheduleOrigin("DANA", "a direct message", user, "ana", level)
  editor = core.ScheduleEditor(user, level, {})
  return core.apply_schedule_blocks(
    block({"action": "edit", **cmd}), origin, schedules, None, 0, editor=editor,
    edit_targets=targets, edit_people=people)


def test_edit_can_move_a_schedule_to_another_checked_channel_keeping_everything_else():
  _, [item], _ = apply(block(DAILY))
  ops = core.ScheduleTarget(channel="COPS", where="#ops")
  text, [moved], [change] = move({"id": "s1", "channel": "#ops"}, [item], targets={"#ops": ops})
  assert moved == {**item, "channel": "COPS", "where": "#ops"}
  assert change.moved_from == item["where"] and "now posts in #ops" in text
  text, _, changes = move({"id": "s1", "channel": "#ops"}, [moved], targets={"#ops": ops})
  assert changes == [] and "already matches" in text


def test_edit_can_move_a_channel_schedule_to_a_dm_and_back():
  _, [item], _ = apply(block(DAILY))
  ana = core.ScheduleTarget(channel="UANA", where="a direct message to Ana", to={"id": "UANA", "name": "Ana"})
  _, [dm], _ = move({"id": "s1", "to": "@Ana", "time": "10:00"}, [item], people={"@Ana": ana})
  assert dm["channel"] == "UANA" and dm["to"] == {"id": "UANA", "name": "Ana"} and dm["time"] == "10:00"
  dev = core.ScheduleTarget(channel=item["channel"], where=item["where"])
  _, [back], _ = move({"id": "s1", "channel": "#dev-team"}, [dm], targets={"#dev-team": dev})
  assert "to" not in back and back["channel"] == item["channel"]


@pytest.mark.parametrize("cmd, targets, people, level, expected", [
  ({"channel": "#ops"}, {"#ops": "the Möbius bot isn't in #ops"}, {}, core.FULL, "isn't in #ops"),
  ({"channel": "#ops"}, {}, {}, core.FULL, "couldn't be checked"),
  ({"channel": "#ops", "to": "@Ana"}, {}, {}, core.FULL, "not both"),
  ({"to": "@Ben"}, {}, {"@Ben": core.ScheduleTarget("UBEN", "a direct message to Ben", {"id": "UBEN", "name": "Ben"})},
   core.LIMITED, "only someone with full access"),
])
def test_edit_refuses_a_move_slack_did_not_confirm_for_the_editor(cmd, targets, people, level, expected):
  _, [item], _ = apply(block(DAILY))
  text, updated, changes = move({"id": "s1", **cmd}, [item], level=level, targets=targets, people=people)
  assert updated == [item] and changes == [] and expected in text


def test_edit_by_title_refuses_ambiguity_without_matching_someone_elses_title():
  _, [item], _ = apply(block(DAILY))
  cmd = {"schedule": "AI releases", "instructions": "Changed."}
  other = {**item, "id": "other", "created_by": {"id": "UBEN"}}
  text, updated, [change] = edit(cmd, [other, item], level=core.LIMITED)
  assert updated == [other, {**item, "instructions": "Changed."}]
  duplicate = {**item, "id": "duplicate"}
  text, _, changes = edit(cmd, [other, item, duplicate], level=core.LIMITED)
  assert "More than one" in text and changes == []


def test_editing_timing_does_not_make_an_earlier_slot_due():
  _, schedules, _ = apply(block(DAILY))
  now = at("2026-11-30T09:10")
  _, [updated], _ = edit({"id": "s1", "time": "09:05"}, schedules, now_ms=int(now * 1000))
  assert core.schedule_due(updated, 0, now) is None
  assert core.schedule_due(updated, 0, at("2026-12-01T09:06")) == at("2026-12-01T09:05")


def test_future_one_time_reminder_can_move_but_cannot_be_revived():
  now = at("2026-12-08T12:00")
  _, schedules, _ = apply(block(ONCE), now_ms=int(now * 1000))
  _, [moved], _ = edit({"id": "s1", "time": "17:00"}, schedules, now_ms=int(now * 1000))
  assert moved["date"] == "2026-12-08" and moved["time"] == "17:00"
  text, _, changes = edit({"id": "s1", "date": "2026-12-09"}, schedules,
                          now_ms=int(at("2026-12-08T16:01") * 1000))
  assert "already passed" in text and changes == []


def test_edit_from_a_dm_keeps_the_original_channel_history_and_owner_settings(tmp_path):
  api, b = make(tmp_path)
  item = add_schedule(b, title="Release watch", time="15:00", tz=TZ)
  sid = item["id"]
  api.owner_choices = {"paused": [sid], "full": [sid]}
  existing_run = {"last": {"outcome": "posted"}, "last_text": "Previous report"}
  b.state.data["schedule_runs"][sid] = existing_run
  new_instructions = "Post only when a release offers a concrete Möbius benefit."

  async def flow():
    await b.on_event(ev(type="message", user="UANA", text="Edit my watch to post only useful releases.",
                        ts="7.0", channel="DANA", channel_type="im"))
    [start] = [body for _, path, body in api.mobius if path == "/api/app-chats/start"]
    assert '"action": "edit"' in start["system_prompt"]
    api.chats["chat-1"]["messages"].append({"role": "user", "cid": start["cid"]})
    api.answer("chat-1", block({"action": "edit", "schedule": item["title"],
                                "instructions": new_instructions}))
    await settle(b)

  asyncio.run(flow())
  [post] = api.posts()
  assert post["channel"] == "DANA" and "🗓️ Updated *" in post["blocks"][0]["text"]
  assert "#dev-team" not in post["blocks"][0]["text"]
  [updated] = b.schedules
  assert updated == {**item, "instructions": new_instructions}
  assert b.schedule_run(sid) is existing_run
  assert b.schedule_access(updated, api.owner_choices) is None
  [published] = api.published()
  assert published["channel"] == "CDEV" and published["last"] == existing_run["last"]
  assert any(p["title"] == "Slack schedule edited" for p in api.pushes())
  assert bridge.State(b.state.path).data["schedules"] == [updated]


PEOPLE = {"ben": ("UBEN", "ben-request"), "ana": ("UANA", "ana-request")}


@pytest.mark.parametrize("first, second", [("ben", "ana"), ("ana", "ben")])
def test_another_person_writing_mid_answer_cannot_lend_their_identity_to_an_edit(tmp_path, first, second):
  # Möbius splits a turn when a message joins mid-answer (Q1/A1/Q2/A2), so
  # the answer that carries the edit follows whoever wrote last.
  api, b = make(tmp_path)
  item = add_schedule(b)
  (_, first_cid), (_, second_cid) = PEOPLE[first], PEOPLE[second]
  thread = {
    "channel": "COTHER", "where": "#other", "level": core.FULL,
    "asker": {"id": PEOPLE[second][0], "name": second},
    "pending": [{"cid": PEOPLE[who][1], "user": PEOPLE[who][0], "name": who} for who in (first, second)],
  }
  api.users["UBEN"] = {**api.users["UANA"], "id": "UBEN"}
  api.access = {"allowed": [{"id": uid, "name": uid} for uid in ("UANA", "UBEN")], "blocked": []}
  answer = block({"action": "edit", "id": item["id"], "instructions": "Not agreed by ana alone."})
  chat = {"messages": [
    {"role": "user", "cid": first_cid},
    {"role": "assistant", "id": "a1", "ts": 1, "content": "Looking at that schedule…"},
    {"role": "user", "cid": second_cid},
    {"role": "assistant", "id": "a2", "ts": 2, "content": answer},
  ]}
  reply = core.finished_reply(chat, 0, {"a1"})
  assert reply.request_cid == second_cid
  text = asyncio.run(b.apply_schedule_blocks(thread, reply.text, request_cid=reply.request_cid))
  assert "No schedule was changed" in text and b.schedules == [item]
  assert api.published() is None


def test_the_creator_asking_twice_in_one_answer_may_still_edit(tmp_path):
  api, b = make(tmp_path)
  item = add_schedule(b)
  thread = {
    "channel": "COTHER", "where": "#other", "level": core.FULL,
    "asker": {"id": "UANA", "name": "ana"},
    "pending": [{"cid": "ana-1", "user": "UANA", "name": "ana"},
                {"cid": "ana-2", "user": "UANA", "name": "ana"}],
  }
  answer = block({"action": "edit", "id": item["id"], "instructions": "Only big releases."})
  text = asyncio.run(b.apply_schedule_blocks(thread, answer, request_cid="ana-2"))
  assert "🗓️ Updated" in text and b.schedules[0]["instructions"] == "Only big releases."


@pytest.mark.parametrize("access", [
  {"allowed": [], "blocked": [{"id": "UANA", "name": "ana"}]},
  "broken",  # an unreadable Team list admits nobody, as for a message
])
def test_a_blocked_creator_cannot_edit_even_when_the_team_list_is_unreadable(tmp_path, access):
  api, b = make(tmp_path)
  b.team_id = "T1"
  api.users["UANA"] = {**api.users["UANA"], "team_id": "T1"}  # a member of the bot's own workspace
  item = add_schedule(b)
  api.access = access
  thread = {"channel": "DANA", "where": "a direct message", "level": core.FULL,
            "pending": [{"cid": "ana-request", "user": "UANA", "name": "ana"}]}
  answer = block({"action": "edit", "id": item["id"], "instructions": "Changed."})
  text = asyncio.run(b.apply_schedule_blocks(thread, answer, request_cid="ana-request"))
  assert "couldn't verify the editor" in text and b.schedules == [item]
  assert api.published() is None


def test_a_null_field_in_an_edit_leaves_that_field_unchanged():
  _, [weekdays], _ = apply(block({**DAILY, "days": [1, 2, 3, 4, 5]}))
  text, [updated], _ = edit({"id": "s1", "days": None, "title": None, "time": "10:00"}, [weekdays])
  assert updated["days"] == [1, 2, 3, 4, 5] and updated["title"] == weekdays["title"]
  assert updated["time"] == "10:00" and "at 10:00" in text
  text, [same], changes = edit({"id": "s1", "days": None}, [weekdays])
  assert "named nothing to change" in text and same == weekdays and changes == []


HOURLY = {**{k: v for k, v in DAILY.items() if k != "time"}, "cadence": "hourly"}


@pytest.mark.parametrize("extra", [{"date": "2026-12-01"}, {"time": "09:00"}])
def test_hourly_refuses_a_single_date_or_time(extra):
  text, schedules, _ = apply(block({**HOURLY, **extra}))
  assert schedules == [] and "omit time and date" in text


def test_giving_an_hourly_schedule_a_time_says_how_to_make_it_daily():
  _, schedules, _ = apply(block(HOURLY))
  text, updated, changes = edit({"id": "s1", "time": "10:00"}, schedules)
  assert updated == schedules and changes == []
  assert "set cadence to daily to give it a time" in text
  _, [daily], _ = edit({"id": "s1", "time": "10:00", "cadence": "daily"}, schedules)
  assert daily["time"] == "10:00" and "cadence" not in daily


def test_switching_to_hourly_keeps_identity_and_does_not_backfill():
  _, [daily], _ = apply(block(DAILY))
  changed_at = int(at("2026-11-30T09:10") * 1000)
  _, [hourly], _ = edit({"id": "s1", "cadence": "hourly"}, [daily],
                        choices={"paused": ["s1"], "full": ["s1"]}, now_ms=changed_at)
  assert hourly == {**{k: v for k, v in daily.items() if k != "time"},
                    "cadence": "hourly", "since": changed_at}
  assert core.schedule_due(hourly, 0, changed_at / 1000) is None
  assert core.schedule_due(hourly, 0, at("2026-11-30T10:01")) == at("2026-11-30T10:00")
  _, [daily_again], _ = edit({"id": "s1", "cadence": "daily", "time": "11:00"},
                             [hourly], now_ms=changed_at + 1)
  assert "cadence" not in daily_again and daily_again["time"] == "11:00"


def test_hourly_respects_local_weekdays_in_a_non_whole_hour_zone():
  _, [item], _ = apply(block({**HOURLY, "days": [1], "tz": "Asia/Kathmandu"}))
  zone = ZoneInfo("Asia/Kathmandu")
  monday = datetime(2026, 11, 30, 0, tzinfo=zone).timestamp()
  tuesday = datetime(2026, 12, 1, 0, tzinfo=zone).timestamp()
  assert core.schedule_due(item, 0, monday + 10) == monday
  assert core.schedule_due(item, 0, tuesday + 10) is None


def test_hourly_runs_at_both_real_repeated_hours_and_skips_nonexistent_hours():
  _, [item], _ = apply(block(HOURLY))
  autumn = datetime(2026, 10, 25, 2, tzinfo=ZoneInfo(TZ))
  first = autumn.timestamp()
  second = autumn.replace(fold=1).timestamp()
  assert core.schedule_due(item, 0, first + 10) == first
  assert core.schedule_due(item, first, second + 10) == second
  before = at("2026-03-29T01:00")
  after = at("2026-03-29T03:00")
  assert after - before == 3600
  assert core.schedule_due(item, before, after - 1) is None
  assert core.schedule_due(item, before, after + 10) == after


def test_hourly_runner_starts_once_each_hour_without_live_slack(tmp_path):
  api, b = make(tmp_path)
  _, [item], _ = apply(block(HOURLY))
  b.state.data["schedules"] = [item]

  async def flow():
    await b.publish_schedules()
    for hour, chat in [(9, "chat-1"), (10, "chat-2")]:
      slot = at(f"2026-11-30T{hour:02}:00")
      await b.tick_schedules(now=slot + 10)
      await asyncio.sleep(0.02)
      api.answer(chat, f"Report for {hour}.")
      await finish_runs(b)
      await b.tick_schedules(now=slot + 60)

  asyncio.run(flow())
  assert [post["blocks"][0]["text"] for post in api.posts()] == ["Report for 9.", "Report for 10."]
  assert api.published()[0]["when"] == "every hour (Europe/Berlin)"


# Run now from the window ---------------------------------------------------------------

def test_run_now_posts_once_off_schedule_and_keeps_the_schedule(tmp_path):
  api, b = make(tmp_path)
  item = add_schedule(b)
  pressed = at("2026-11-30T14:00")
  api.owner_choices = {"run_now": {item["id"]: int(pressed * 1000)}}

  async def flow():
    await b.tick_schedules(now=pressed + 5)
    await asyncio.sleep(0.02)
    api.answer("chat-1", "Posted early.")
    await finish_runs(b)
    await b.tick_schedules(now=pressed + 40)  # the same press is never run twice

  asyncio.run(flow())
  assert [p["blocks"][0]["text"] for p in api.posts()] == ["Posted early."]
  assert api.published()[0]["run_now_seen"] == int(pressed * 1000)
  # The regular moment still comes the next morning.
  assert core.schedule_due(item, float(b.schedule_run(item["id"]).get("slot") or 0),
                           at("2026-12-01T09:00:10")) == at("2026-12-01T09:00")


@pytest.mark.parametrize("why", ["paused", "late"])
def test_run_now_is_dropped_while_paused_or_when_seen_too_late(tmp_path, why):
  api, b = make(tmp_path)
  item = add_schedule(b)
  pressed = at("2026-11-30T14:00")
  api.owner_choices = {"run_now": {item["id"]: int(pressed * 1000)}}
  if why == "paused":
    api.owner_choices["paused"] = [item["id"]]
  later = pressed + (5 if why == "paused" else core.SCHEDULE_CATCH_UP_SECONDS + 60)
  asyncio.run(b.tick_schedules(now=later))
  assert not b.schedule_tasks and api.posts() == []
  assert api.published()[0]["run_now_seen"] == int(pressed * 1000)  # the window stops showing Starting


def test_a_press_seen_while_the_bridge_runs_is_taken_whatever_the_device_clock_said(tmp_path):
  api, b = make(tmp_path)
  item = add_schedule(b)
  now = at("2026-11-30T14:00")

  async def flow():
    await b.tick_schedules(now=now)  # running, and has looked once already
    behind = int((now - 2 * 3600) * 1000)  # the device's clock is two hours behind
    api.owner_choices = {"run_now": {item["id"]: behind}}
    await b.tick_schedules(now=now + 30)
    await asyncio.sleep(0.02)
    api.answer("chat-1", "Posted early.")
    await finish_runs(b)
    await b.tick_schedules(now=now + 60)  # still one press, one run
    return behind

  behind = asyncio.run(flow())
  assert [p["blocks"][0]["text"] for p in api.posts()] == ["Posted early."]
  assert api.published()[0]["run_now_seen"] == behind


def test_running_a_one_time_post_early_does_not_send_it_again_at_its_moment(tmp_path):
  api, b = make(tmp_path)
  item = add_schedule(b, days=None, date="2026-12-02", time="10:00")
  pressed = at("2026-11-30T14:00")
  api.owner_choices = {"run_now": {item["id"]: int(pressed * 1000)}}

  async def flow():
    await b.tick_schedules(now=pressed + 5)
    await asyncio.sleep(0.02)
    api.answer("chat-1", "Reminder, early.")
    await finish_runs(b)
    await b.tick_schedules(now=at("2026-12-02T10:00:10"))

  asyncio.run(flow())
  assert [p["blocks"][0]["text"] for p in api.posts()] == ["Reminder, early."]
  assert len([1 for _, path, _ in api.mobius if path == "/api/app-chats/start"]) == 1
  assert b.schedule_run(item["id"])["last"]["outcome"] == "posted"
