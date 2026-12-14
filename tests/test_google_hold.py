"""Google's hold: when Gmail or Calendar holds a call for the owner's OK, the
bridge tells the Slack thread once and later says how the card ended.

Run: python3 -m pytest -q tests  (from the app folder)
"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bridge  # noqa: E402
import bridge_core as core  # noqa: E402
from test_bridge import BOT, ev, make, settle  # noqa: E402

DELETE = "mcp__mobius_connector_2_google_calendar__delete_event"
EXPIRED = "No answer in time — nothing was done"  # Möbius's note on a card nobody answered


def card(tool_name="delete_event", header="Google Calendar needs your OK", *, title=None,
         body="> **Test** Thu 8:00", options=("Allow once", "Don't allow")):
  title = title or f"Allow Möbius to use {tool_name}?"
  return {"type": "question", "question_id": "q9",
          "questions": [{"header": header, "owner_only": True, "multiSelect": False,
                         "question": f"**{title}**\n\n{body}",
                         "options": [{"label": label} for label in options]}]}


def held_chat(open_id="q9", **kw):
  return {"running": True, "pending_question_id": open_id,
          "messages": [{"role": "assistant", "blocks": [
            {"type": "tool", "tool": DELETE, "status": "running", "tool_use_id": "t1"}, card(**kw)]}]}


def answer(chat, text):
  """Close the card the way Möbius does: its answer saved, nothing pending."""
  block = chat["messages"][-1]["blocks"][-1]
  block["answers"] = {block["questions"][0]["question"]: text}
  chat["pending_question_id"] = None


def test_the_card_a_turn_waits_on_names_the_action_and_how_to_approve_it():
  hold = core.google_hold(held_chat())
  assert hold == {"question_id": "q9", "service": "Google Calendar", "action": "Delete meeting",
                  "allow": ["Allow once"]}
  text = core.google_hold_text(hold)
  assert "Google Calendar is holding “Delete meeting”" in text
  assert "Nobody can approve it from Slack" in text
  assert "press **Allow once**." in text and "Don't allow" not in text


def test_googles_always_allow_is_named_as_another_way_to_approve():
  hold = core.google_hold(held_chat(tool_name="send_message", header="Gmail needs your OK",
                                    options=("Allow once", "Always allow this tool", "Don't allow")))
  assert hold["action"] == "Send email" and hold["allow"] == ["Allow once", "Always allow this tool"]
  assert "press **Allow once** or **Always allow this tool**." in core.google_hold_text(hold)


def test_only_the_cards_title_names_the_action_never_the_quoted_email():
  hold = core.google_hold(held_chat(header="Gmail needs your OK", title="Allow this action?",
                                    body="> Please use caution with the budget"))
  assert hold["action"] == ""
  assert "Gmail is holding an action until" in core.google_hold_text(hold)
  assert "caution" not in core.google_hold_text(hold)


def test_a_tool_the_bridge_does_not_know_is_an_action_not_its_raw_name():
  hold = core.google_hold(held_chat(tool_name="create_draft", header="Gmail needs your OK"))
  assert hold["action"] == ""
  assert "create_draft" not in core.google_hold_text(hold)


def test_a_card_closed_by_stop_or_time_is_not_waiting():
  assert core.google_hold(held_chat(open_id=None)) is None
  assert core.google_hold(held_chat(open_id="other")) is None


def test_the_agents_own_question_is_not_a_google_hold():
  chat = held_chat(header="Pick one")
  chat["messages"][-1]["blocks"][-1]["questions"][0].pop("owner_only")
  assert core.google_hold(chat) is None


def test_the_closed_notice_says_how_the_card_ended():
  hold = core.google_hold(held_chat())
  assert core.google_hold_closed_text(hold, "Allow once").startswith("✅ **The Möbius owner allowed “Delete meeting”.**")
  assert core.google_hold_closed_text(hold, "Don't allow").startswith("🚫 **The Möbius owner didn't allow")
  assert core.google_hold_closed_text(hold, EXPIRED).startswith("⌛ **Nobody approved “Delete meeting” in time**")
  assert core.google_hold_closed_text(hold, None) == "Google Calendar is no longer waiting for approval of “Delete meeting”."


def test_the_bridge_tells_the_thread_once_then_edits_the_notice_when_the_card_closes(tmp_path):
  api, b = make(tmp_path)
  thread = {"channel": "CDEV", "thread_ts": "1.1", "chat_id": "chat-1"}
  chat = held_chat()
  asyncio.run(b.tell_google_hold(thread, chat, core.google_hold(chat)))
  asyncio.run(b.tell_google_hold(thread, chat, core.google_hold(chat)))  # the next poll: same card
  [post] = api.posts()
  assert post["thread_ts"] == "1.1"
  assert "holding “Delete meeting”" in post["blocks"][0]["text"]
  assert "[Open approval in Möbius](https://m.example/shell/?chat=chat-1)" in post["blocks"][0]["text"]
  assert "<https://m.example/shell/?chat=chat-1|Open approval in Möbius>" in post["text"]
  assert api.pushes() == []  # Möbius pushes the owner to its card itself
  thread["google_notice"]["ts"] = "1.5"  # what Slack answered (the fake answers no ts)
  answer(chat, "Don't allow")
  asyncio.run(b.tell_google_hold(thread, chat, core.google_hold(chat)))
  asyncio.run(b.tell_google_hold(thread, chat, core.google_hold(chat)))
  [edit] = [p for m, p in api.calls if m == "chat.update"]
  assert edit["ts"] == "1.5" and edit["channel"] == "CDEV"
  assert "didn't allow “Delete meeting”" in edit["blocks"][0]["text"]
  assert len(api.posts()) == 1


def test_following_a_thread_reports_the_hold_while_its_turn_waits_on_the_card(tmp_path, monkeypatch):
  monkeypatch.setattr(bridge, "POLL_SECONDS", 0.01)
  api, b = make(tmp_path)
  b.bot_user = BOT

  async def flow():
    await b.on_event(ev(type="message", channel_type="im", user="UANA", text="cancel Thursday's meeting",
                        ts="7.0", channel="DANA"))
    api.chats["chat-1"].update(held_chat(header=None, body="> Private meeting details"))
    api.chats["chat-1"]["running"] = False  # an owner wait needn't report running
    for _ in range(100):
      if api.posts():
        break
      await asyncio.sleep(0.01)
    answer(api.chats["chat-1"], EXPIRED)
    api.answer("chat-1", "Google cancelled it: nobody approved it in time.")
    await settle(b)

  asyncio.run(flow())
  texts = [p["blocks"][0]["text"] for p in api.posts()]
  assert "holding “Delete meeting”" in texts[0]
  assert "https://m.example/shell/?chat=chat-1" in texts[0]
  assert "Private meeting details" not in texts[0]
  assert texts[-1] == "Google cancelled it: nobody approved it in time."
  assert len(texts) == 2


def test_an_answer_after_an_allowed_hold_does_not_say_it_waits_on_the_owner():
  card = {"type": "question", "question_id": "q9",
          "questions": [{"header": "Gmail needs your OK", "owner_only": True,
                         "question": "**Allow Möbius to use send_message?**",
                         "options": [{"label": "Allow once"}, {"label": "Don't allow"}]}],
          "answers": {"**Allow Möbius to use send_message?**": "Allow once"}}
  chat = {"messages": [{"role": "assistant", "id": "a1", "ts": 5,
                        "blocks": [card, {"type": "tool"}, {"type": "text", "content": "Sent."}]}]}
  reply = core.finished_reply(chat, 0, set())
  assert reply.text == "Sent." and not reply.asks_owner


def test_generic_approval_does_not_repeat_the_private_card_title(tmp_path):
  api, b = make(tmp_path)
  thread = {"channel": "DANA", "thread_ts": "1.1", "chat_id": "chat-1"}
  chat = held_chat(header=None, title="Grant permission for a private account?", body="Private details")
  asyncio.run(b.tell_google_hold(thread, chat, core.google_hold(chat)))
  [post] = api.posts()
  assert "needs the Möbius owner's approval" in post["blocks"][0]["text"]
  assert "https://m.example/shell/?chat=chat-1" in post["blocks"][0]["text"]
  assert "private account" not in str(post) and "Private details" not in str(post)


def test_finished_turn_with_owner_approval_links_without_exposing_card_content(tmp_path, monkeypatch):
  monkeypatch.setattr(bridge, "POLL_SECONDS", 0.01)
  api, b = make(tmp_path)
  b.bot_user = BOT

  async def flow():
    await b.on_event(ev(type="message", channel_type="im", user="UANA", text="Do the work",
                        ts="7.0", channel="DANA"))
    api.chats["chat-1"]["owner_requests"] = [
      {"kind": "approval", "prompt": "Private approval content"}]
    api.answer("chat-1", "Ready for review.")
    await settle(b)

  asyncio.run(flow())
  [post] = api.posts()
  assert "https://m.example/shell/?chat=chat-1" in post["blocks"][0]["text"]
  assert "Private approval content" not in str(post)

def test_rejected_post_does_not_consume_the_pending_approval(tmp_path, monkeypatch):
  api, b = make(tmp_path)
  thread = {"channel": "DANA", "thread_ts": "1.1", "chat_id": "chat-1"}
  chat = held_chat(header=None)
  send = b.slack
  attempts = 0

  async def slack(method, params=None, **kw):
    nonlocal attempts
    if method == "chat.postMessage":
      attempts += 1
      if attempts == 1:
        raise bridge.SlackError("ratelimited")
    return await send(method, params, **kw)

  monkeypatch.setattr(b, "slack", slack)
  for _ in range(3):
    asyncio.run(b.tell_google_hold(thread, chat, core.google_hold(chat)))
  assert attempts == 2 and len(api.posts()) == 1
