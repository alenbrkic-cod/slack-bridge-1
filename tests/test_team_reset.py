"""Deleting the Slack app clears the team and integrations: on the next run
after the window leaves team-reset.json, the job forgets the members and
access requests it remembers, publishes the emptied list, and turns off every
connection the app was allowed, once per reset, then marks the note done so
Integrations offers Turn on again.

Run: python3 -m pytest -q tests  (from the app folder)
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bridge  # noqa: E402


RESET_PATH = f"/api/storage/apps/7/{bridge.TEAM_RESET_FILE}"


class FakeApi:
  app_id = "7"

  def __init__(self, reset, connections=None, fail_delete=False):
    self.reset = reset
    self.connections = connections or []
    self.fail_delete = fail_delete
    self.calls = []

  def request(self, method, path, body=None, headers=None, **kw):
    if method == "GET" and path == RESET_PATH:
      if self.reset is None:
        return 404, {}, b'{"detail": "File not found."}'
      return 200, {"ETag": '"v1"'}, json.dumps(self.reset).encode()
    self.calls.append((method, path, body, headers))
    if method == "GET" and path.endswith("/connections"):
      return 200, {}, json.dumps({"connections": self.connections}).encode()
    if method == "DELETE":
      return (503 if self.fail_delete else 200), {}, b"{}"
    return 200, {}, b"{}"

  def marked_done(self):
    return [c for c in self.calls if c[0] == "PUT" and c[1] == RESET_PATH]


def state_with_team(tmp_path):
  state = bridge.State(tmp_path / "bridge-state.json")
  state.data["members"] = {"UANA": {"id": "UANA", "name": "Ana"}}
  state.data["requests"] = {"UBEN": {"id": "UBEN"}}
  state.data["personal"] = {"UANA": {"skills": [{"id": "s1"}]}}
  return state


def test_a_new_reset_forgets_the_team_and_turns_off_allowed_connections(tmp_path):
  state = state_with_team(tmp_path)
  api = FakeApi({"at": 1000, "cleared": True}, [
    {"connection": "google/gmail", "allowed": True},
    {"connection": "google/calendar", "allowed": False},
  ])
  bridge.reset_team(api, state)
  assert state.data["members"] == {} and state.data["requests"] == {}
  assert state.data["personal"]  # skills stay
  assert state.data["team_reset_at"] == 1000
  assert ("PUT", f"/api/storage/apps/7/{bridge.REQUESTS_FILE}",
          {"requests": [], "members": [], "updated_at": api.calls[0][2]["updated_at"]}, None) in api.calls
  assert [c[:3] for c in api.calls if c[0] == "DELETE"] == [
    ("DELETE", "/api/apps/7/connections", {"connection": "google/gmail"})]
  [done] = api.marked_done()
  assert done[2]["at"] == 1000 and done[2]["done_at"] > 0
  assert done[3] == {"If-Match": '"v1"'}  # never over a newer delete's note


def test_a_reset_already_handled_is_only_marked_done(tmp_path):
  state = state_with_team(tmp_path)
  state.data["team_reset_at"] = 1000
  api = FakeApi({"at": 1000, "cleared": True}, [{"connection": "google/gmail", "allowed": True}])
  bridge.reset_team(api, state)
  assert state.data["members"]
  assert [c[:2] for c in api.calls] == [("PUT", RESET_PATH)]


def test_a_reset_the_window_is_still_clearing_waits(tmp_path):
  state = state_with_team(tmp_path)
  api = FakeApi({"at": 1000}, [{"connection": "google/gmail", "allowed": True}])
  bridge.reset_team(api, state)
  assert state.data["members"] and not api.calls


def test_a_reset_marked_done_changes_nothing(tmp_path):
  state = state_with_team(tmp_path)
  api = FakeApi({"at": 1000, "done_at": 2000}, [{"connection": "google/gmail", "allowed": True}])
  bridge.reset_team(api, state)
  assert state.data["members"] and not api.calls


def test_no_reset_note_changes_nothing(tmp_path):
  state = state_with_team(tmp_path)
  api = FakeApi(None)
  bridge.reset_team(api, state)
  assert state.data["members"] and not api.calls


def test_a_failed_turn_off_is_tried_again_next_run(tmp_path):
  state = state_with_team(tmp_path)
  api = FakeApi({"at": 1000, "cleared": True}, [{"connection": "google/gmail", "allowed": True}], fail_delete=True)
  bridge.reset_team(api, state)
  assert state.data["members"] == {}
  assert "team_reset_at" not in state.data
  assert not api.marked_done()  # Turn on stays off until the reset is done


def test_a_new_delete_with_the_same_time_is_still_a_new_reset(tmp_path):
  # Browser clocks need not move forward: the operation id names the reset.
  state = state_with_team(tmp_path)
  state.data["team_reset_at"] = 1000
  state.data["team_reset_op"] = "op-old"
  api = FakeApi({"at": 1000, "op": "op-new", "cleared": True}, [{"connection": "google/gmail", "allowed": True}])
  bridge.reset_team(api, state)
  assert state.data["members"] == {} and state.data["team_reset_op"] == "op-new"
  assert [c[:3] for c in api.calls if c[0] == "DELETE"] == [
    ("DELETE", "/api/apps/7/connections", {"connection": "google/gmail"})]
  [done] = api.marked_done()
  assert done[2]["op"] == "op-new" and done[2]["done_at"] > 0


def test_the_same_delete_operation_is_only_marked_done(tmp_path):
  state = state_with_team(tmp_path)
  state.data["team_reset_op"] = "op-1"
  api = FakeApi({"at": 5000, "op": "op-1", "cleared": True}, [{"connection": "google/gmail", "allowed": True}])
  bridge.reset_team(api, state)
  assert state.data["members"]
  assert [c[:2] for c in api.calls] == [("PUT", RESET_PATH)]
