"""Meetings: full-access chats create Google Meet meetings on the owner's calendar.

Run: python3 -m pytest -q tests  (from the app folder)
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bridge_core as core  # noqa: E402


def test_full_chats_create_meetings_with_a_meet_link_on_the_owners_calendar():
  prompt = core.system_prompt("12", core.FULL)
  assert "Meetings:" in prompt
  assert "addGoogleMeetUrl" in prompt
  assert "organizes every meeting, even when a teammate asks" in prompt
  assert "never guess one" in prompt   # Slack gives the bot no email addresses


def test_full_threads_create_meetings_without_a_create_meeting_press():
  # Only Full people talk in a Full chat, so a meeting needs no button.
  thread = core.conversation_prompt("12", core.FULL)
  assert "create meetings straight away" in thread
  assert '"approve_label": "Create meeting"' not in thread


def test_a_start_time_is_enough_for_a_meeting_without_guests():
  thread = core.conversation_prompt("12", core.FULL)
  assert "A meeting with no guests needs only its start time" in thread
  assert "have every guest's email address" in thread


def test_limited_chats_are_not_told_about_the_calendar_they_cannot_reach():
  # Möbius never gives a confined chat the owner's connections; a Limited
  # person's meeting goes through asking the owner like any other task.
  assert "Meetings:" not in core.system_prompt("12", core.LIMITED)
  assert "Create meeting" not in core.conversation_prompt("12", core.LIMITED)


def test_google_calendar_and_gmail_are_asked_for_only_when_turned_on():
  manifest = json.loads((ROOT / "mobius.json").read_text())
  agent = manifest["agent"]
  assert agent["scope"] == "admin"
  # Never Drive, and never in the first-open request: Integrations asks for each.
  assert agent["optional_connections"] == ["google/calendar", "google/gmail"]
  assert "connections" not in agent
  assert "Integrations.jsx" in manifest["source_files"]


def test_a_chat_without_google_points_the_owner_to_integrations():
  prompt = core.system_prompt("12", core.FULL)
  assert "turn on Google Meet meetings in Slack Bridge › Integrations" in prompt
  assert "turn on Email in Slack Bridge › Integrations" in prompt
  assert "and don't draft one" in prompt


def test_full_chats_send_email_only_after_an_approved_draft():
  prompt = core.system_prompt("12", core.FULL)
  assert "Email:" in prompt
  assert '"Approved in Slack by <name>:" for that exact email' in prompt
  assert "exactly as approved, changing nothing" in prompt
  assert "mobius-suggest" not in prompt   # one-off chats that send it never suggest


def test_full_threads_draft_every_email_behind_a_send_button():
  thread = core.conversation_prompt("12", core.FULL)
  assert "never send one straight away" in thread
  assert 'approve_label "Send"' in thread
  assert "every To, Cc and Bcc address" in thread


def test_limited_chats_are_not_told_about_the_gmail_they_cannot_reach():
  assert "Email:" not in core.system_prompt("12", core.LIMITED)
  assert 'approve_label "Send"' not in core.conversation_prompt("12", core.LIMITED)


def test_every_chat_says_in_slack_how_to_answer_a_card_left_in_mobius():
  # Slack can't show Möbius cards, so the thread must say what to press, where.
  for level in core.LEVELS:
    prompt = core.system_prompt("12", level)
    assert "exact steps to answer it" in prompt
    assert "push notification that opens this chat" in prompt
