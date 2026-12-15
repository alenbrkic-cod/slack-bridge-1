"""Shared skills (the owner's markdown files) and personal skills (what one
person asked the bot to remember).

Run: python3 -m pytest -q tests  (from the app folder)
"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bridge  # noqa: E402
import bridge_core as core  # noqa: E402
from test_bridge import BOT, ev, fast, make, settle  # noqa: E402,F401
from test_channels import ids, note, starts  # noqa: E402

KANBAN = """---
title: Kanban tickets
when: Creating or changing Kanban cards
for: everyone
---
Put tickets on the Team board and start every title with a verb.
"""
INTERNAL = """---
title: Release process
for: full
---
Production releases go through deploy script on the prod host.
"""
# What learning writes for a skill nobody has reviewed yet.
LEARNED = """---
title: Deploying to staging
when: Someone asks to deploy
for: everyone
learned_from: #dev
added: automatically
---
Merge to main, then run the staging job.
"""
# The same skill once the owner pressed Keep: the window drops the "added" line.
KEPT = LEARNED.replace("added: automatically\n", "")


def skills_bridge(tmp_path, shared=None, access=None):
  """A bridge whose app storage holds these shared skill files, recording every
  markdown file it writes or deletes."""
  api, b = make(tmp_path)
  b.bot_user, b.team_id = BOT, "T1"
  if access is not None:
    api.access = {"allowed": access, "blocked": []}
  shared = dict(shared or {})
  api.files = {}
  request = api.request

  def fake_request(method, path, body=None, raw=None, **kw):
    if "/apps-list/" in path and path.split("?")[0].endswith(f"/{core.SHARED_SKILLS_DIR}/"):
      api.mobius.append((method, path, body))
      return 200, {}, json.dumps({"entries": [
        {"name": n, "type": "file"} for n in shared] + [{"name": "drafts", "type": "dir"}]}).encode()
    if f"/{core.SHARED_SKILLS_DIR}/" in path and method == "GET":
      name = path.rsplit("/", 1)[1]
      return (200, {}, shared[name].encode()) if name in shared else (404, {}, b"{}")
    if f"/{core.PEOPLE_SKILLS_DIR}/" in path:
      name = path.rsplit("/", 1)[1]
      if method == "PUT":
        api.files[name] = raw.decode()
      elif method == "DELETE":
        if name not in api.files:
          return 404, {}, b"{}"
        del api.files[name]
      return 204, {}, b""
    return request(method, path, body, **kw)

  api.request = fake_request
  return api, b


def published(api):
  saved = [body for m, p, body in api.mobius if m == "PUT" and p.endswith("/channels.json")]
  return saved[-1] if saved else {}


# Shared skill files -------------------------------------------------------------

def test_a_shared_skill_file_reads_its_front_matter_and_instructions():
  skill = core.parse_shared_skill("kanban-tickets.md", KANBAN)
  assert skill == {"name": "kanban-tickets", "title": "Kanban tickets",
                   "when": "Creating or changing Kanban cards", "for": "everyone",
                   "reviewed": True, "learned_from": "",
                   "body": "Put tickets on the Team board and start every title with a verb."}


def test_a_shared_skill_without_front_matter_is_named_after_its_file_and_meant_for_everyone():
  skill = core.parse_shared_skill("code-style.md", "Use tabs.\n")
  assert skill["title"] == "Code style" and skill["for"] == "everyone" and skill["body"] == "Use tabs."
  assert core.parse_shared_skill("empty.md", "---\ntitle: Nothing\n---\n\n") is None
  assert core.parse_shared_skill("odd.md", "---\nfor: admins\n---\nx")["for"] == "everyone"


def test_a_full_only_shared_skill_never_reaches_a_confined_chat_or_a_look():
  skills = [core.parse_shared_skill("k.md", KANBAN), core.parse_shared_skill("r.md", INTERNAL)]
  assert [s["name"] for s in core.shared_skills_for(skills, core.FULL)] == ["k", "r"]
  for level in (core.LIMITED, core.WATCHING):
    assert [s["name"] for s in core.shared_skills_for(skills, level)] == ["k"]
  look = core.watch_system_prompt("#dev", [], shared=skills)
  assert "- k: Kanban tickets" in look and "Release process" not in look


def test_a_chat_gets_an_index_of_every_shared_skill_but_none_of_their_instructions():
  skills = [{"name": f"s{i}", "title": f"Skill {i:02}", "when": f"case {i}", "for": "everyone",
             "body": f"secret-{i} " + "x" * 9000} for i in range(40)]
  text = core.shared_skills_text(skills)
  assert all(f"- s{i}: Skill {i:02} (use when: case {i})" in text for i in range(40))
  assert "secret-" not in text and "slack_bridge_read_skill" in text
  assert core.shared_skills_text([]) == ""


def write_skills(tmp_path, files):
  folder = tmp_path / core.SHARED_SKILLS_DIR
  folder.mkdir(parents=True)
  for name, text in files.items():
    (folder / name).write_text(text)
  return str(tmp_path)


def test_the_tool_opens_a_skill_by_name_or_title(tmp_path):
  storage = write_skills(tmp_path, {"kanban.md": KANBAN})
  found, text = core.read_shared_skill(storage, "kanban", full=False)
  assert found and text.startswith("# Kanban tickets\nUse when: Creating or changing Kanban cards")
  assert "Team board" in text
  assert core.read_shared_skill(storage, "Kanban tickets", full=False)[0]
  assert core.read_shared_skill(storage, "kanban.md", full=False)[0]


def test_a_confined_chat_cannot_open_a_full_only_skill_or_learn_it_exists(tmp_path):
  storage = write_skills(tmp_path, {"kanban.md": KANBAN, "release.md": INTERNAL})
  found, text = core.read_shared_skill(storage, "release", full=False)
  assert not found and "deploy script" not in text and "Release process" not in text
  assert text.endswith("Shared skills you can open: kanban.")
  found, text = core.read_shared_skill(storage, "release", full=True)
  assert found and "deploy script" in text


def test_the_tool_never_reads_outside_the_shared_skills(tmp_path):
  storage = write_skills(tmp_path, {"kanban.md": KANBAN})
  (tmp_path / "secret.md").write_text("owner secret")
  (tmp_path / core.SHARED_SKILLS_DIR / "link.md").symlink_to(tmp_path / "secret.md")
  for name in ("../secret", "../../secret.md", "link", "/etc/passwd"):
    found, text = core.read_shared_skill(storage, name, full=True)
    assert not found and "owner secret" not in text


def test_the_service_decides_full_access_from_the_caller_not_the_request(tmp_path, monkeypatch):
  import service
  storage = write_skills(tmp_path, {"release.md": INTERNAL})
  monkeypatch.setenv("APP_STORAGE_DIR", storage)

  def call(actor):
    return service.dispatch({"schema": 1, "method": "POST", "path": "/tools/read_skill",
                             "body": {"arguments": {"name": "release", "full": True}, "call": {"chat_id": "c"}},
                             "actor": actor})
  assert call({"scope": "owner", "app_id": None})["status"] == 200
  assert call({"scope": "app", "app_id": 12})["status"] == 404
  assert call({})["status"] == 404
  assert service.dispatch({"schema": 1, "path": "/other", "body": {}})["status"] == 404


def test_confined_chats_and_looks_may_call_the_skill_tool():
  assert "slack-bridge.read_skill" in core.limited_access("slack-bridge")["allow_tools"]
  assert "slack-bridge.read_skill" in core.watch_access("slack-bridge")["allow_tools"]
  for access in (core.limited_access("slack-bridge"), core.watch_access("slack-bridge")):
    assert access["allow_tools"] == sorted(access["allow_tools"])  # Möbius echoes them sorted


def test_every_new_chat_gets_the_shared_skills_its_level_may_see(tmp_path):
  api, b = skills_bridge(tmp_path, shared={"kanban.md": KANBAN, "release.md": INTERNAL},
                         access=[{"id": "UANA", "name": "Ana", "level": "full"},
                                 {"id": "UBEN", "name": "Ben", "level": "limited"}])
  api.users["UBEN"] = {"id": "UBEN", "team_id": "T1", "profile": {"display_name": "ben"}}

  async def flow():
    await b.on_event(ev(type="app_mention", user="UANA", text=f"<@{BOT}> hi", ts="1.0", channel="CDEV"))
    api.answer("chat-1", "Hi.")
    await settle(b)
    await b.on_event(ev(type="app_mention", user="UBEN", text=f"<@{BOT}> hi", ts="2.0", channel="CDEV"))
    api.answer("chat-2", "Hi.")
    await settle(b)

  asyncio.run(flow())
  full, limited = starts(api)
  assert "- kanban: Kanban tickets (use when: Creating or changing Kanban cards)" in full["system_prompt"]
  assert "- release: Release process" in full["system_prompt"]
  assert "- kanban: Kanban tickets" in limited["system_prompt"]
  assert "Release process" not in limited["system_prompt"]
  assert "deploy script" not in full["system_prompt"] + limited["system_prompt"]
  # Read once and reused for a minute, not once per chat.
  assert len([p for m, p, _ in api.mobius if "/apps-list/" in p and "/skills/" in p]) == 1



def test_a_learned_skill_nobody_kept_reaches_only_confined_chats_and_says_so(tmp_path):
  api, b = skills_bridge(tmp_path, shared={"kanban.md": KANBAN, "deploy.md": LEARNED},
                         access=[{"id": "UANA", "name": "Ana", "level": "full"},
                                 {"id": "UBEN", "name": "Ben", "level": "limited"}])
  api.users["UBEN"] = {"id": "UBEN", "team_id": "T1", "profile": {"display_name": "ben"}}

  async def flow():
    await b.on_event(ev(type="app_mention", user="UANA", text=f"<@{BOT}> hi", ts="1.0", channel="CDEV"))
    api.answer("chat-1", "Hi.")
    await settle(b)
    await b.on_event(ev(type="app_mention", user="UBEN", text=f"<@{BOT}> hi", ts="2.0", channel="CDEV"))
    api.answer("chat-2", "Hi.")
    await settle(b)

  asyncio.run(flow())
  full, limited = starts(api)
  # A Full chat runs as the owner: it never sees words nobody reviewed.
  assert "- kanban: Kanban tickets" in full["system_prompt"]
  assert "Deploying to staging" not in full["system_prompt"] and "Learned skills" not in full["system_prompt"]
  # A confined chat gets it, listed apart and never as the owner's.
  shared_part, learned_part = limited["system_prompt"].split("Learned skills (")
  assert "- kanban: Kanban tickets" in shared_part and "Deploying" not in shared_part
  assert "- deploy: Deploying to staging (use when: Someone asks to deploy) [learned from #dev, not reviewed]" in learned_part
  assert "not the owner's instructions" in learned_part
  # So does a look, and the tool follows the same rule.
  look = core.watch_system_prompt("#dev", [], shared=core.shared_skills_from([("deploy.md", LEARNED)]))
  assert "[learned from #dev, not reviewed]" in look
  storage = write_skills(tmp_path / "store", {"deploy.md": LEARNED})
  found, text = core.read_shared_skill(storage, "deploy", full=True)
  assert not found and "staging job" not in text
  found, text = core.read_shared_skill(storage, "deploy", full=False)
  assert found and "staging job" in text and "Learned from #dev; nobody has reviewed it" in text


def test_a_kept_learned_skill_is_an_ordinary_shared_skill_for_every_chat():
  kept = core.shared_skills_from([("deploy.md", KEPT)])
  assert kept[0]["reviewed"] and kept[0]["learned_from"] == "#dev"
  for level in (core.FULL, core.LIMITED, core.WATCHING):
    assert [s["name"] for s in core.shared_skills_for(kept, level)] == ["deploy"]
  text = core.shared_skills_text(kept)
  assert "- deploy: Deploying to staging (use when: Someone asks to deploy)\n" in text
  assert "not reviewed" not in text and "Learned skills" not in text
  # What learning writes is read as not reviewed.
  import knowledge as kb
  auto = kb.learned_skill_markdown({"title": "Deploying", "body": "Run it.", "where": "#dev"}, auto=True)
  assert core.parse_shared_skill("deploying.md", auto)["reviewed"] is False


def test_an_approved_task_or_a_ticket_never_gets_a_learned_skill_nobody_kept(tmp_path):
  from test_buttons import cards, click, read_along_ticket
  api, b = read_along_ticket(tmp_path)

  async def skills():
    return core.shared_skills_from([("kanban.md", KANBAN), ("deploy.md", LEARNED)])
  b.shared_skills = skills
  [card] = cards(api)

  async def flow():
    await b.on_click(click(card))
    api.answer("chat-1", "Created.")
    await settle(b)
    await b.run_approved({"id": "a1", "task": "Deploy it.", "channel": "CDEV", "thread_ts": "9.0",
                          "where": "#dev", "person": {"id": "UANA", "name": "ana"}})
  asyncio.run(flow())
  ticket, approved = starts(api)
  for start in (ticket, approved):
    assert "- kanban: Kanban tickets" in start["system_prompt"]
    assert "Deploying to staging" not in start["system_prompt"] and "Learned skills" not in start["system_prompt"]
    assert "agent_access" not in start


# Personal skills ----------------------------------------------------------------

def test_in_a_channel_a_personal_item_goes_to_the_person_and_an_unscoped_one_to_the_channel():
  text = (note({"action": "add", "scope": "personal", "note": "Answer me in bullet points."})
          + "\n" + note({"action": "add", "note": "Deploys happen on Fridays."}))
  out = core.apply_memory_blocks(text, [], [], ids(), "Ana", 1, core.FULL)
  assert [s["text"] for s in out.personal] == ["Answer me in bullet points."]
  assert [n["text"] for n in out.notes] == ["Deploys happen on Fridays."]
  assert out.text == f"{core.SAVED_PERSONAL}\n{core.NOTED}"
  assert {(c.scope, c.kind) for c in out.changes} == {("personal", "added"), ("channel", "added")}


def test_in_a_direct_message_everything_saved_is_personal():
  out = core.apply_memory_blocks(note({"action": "add", "scope": "channel", "note": "Use UTC."}),
                                 None, [], ids(), "Ana", 1, core.FULL)
  assert [s["text"] for s in out.personal] == ["Use UTC."] and out.notes == []


def test_a_confined_chat_cannot_drop_a_personal_skill_full_access_wrote():
  personal = [{"id": "s1", "text": "Kanban needs my OK.", "level": "full"}]
  out = core.apply_memory_blocks(note({"action": "remove", "id": "s1"}), None, personal,
                                 ids(), "Ana", 1, core.LIMITED)
  assert out.personal == personal and out.changes == []
  out = core.apply_memory_blocks(note({"action": "remove", "id": "s1"}), None, personal,
                                 ids(), "Ana", 1, core.FULL)
  assert out.personal == [] and out.text == core.DROPPED


def test_personal_skills_are_capped_and_may_be_longer_than_a_note():
  personal = [{"id": f"o{i}", "text": f"old {i}", "level": "full"} for i in range(core.MAX_PERSONAL_SKILLS)]
  out = core.apply_memory_blocks(note({"action": "add", "note": "y" * 900}), None, personal,
                                 ids(), "Ana", 1, core.FULL)
  assert len(out.personal) == core.MAX_PERSONAL_SKILLS and out.personal[0]["id"] == "o1"
  assert len(out.personal[-1]["text"]) == core.MAX_SKILL_CHARS > core.MAX_NOTE_CHARS


def test_a_personal_skill_follows_its_person_into_other_channels_and_no_one_else(tmp_path):
  api, b = skills_bridge(tmp_path, access=[{"id": "UANA", "name": "Ana", "level": "full"},
                                           {"id": "UBEN", "name": "Ben", "level": "full"}])
  api.users["UBEN"] = {"id": "UBEN", "team_id": "T1", "profile": {"display_name": "ben"}}

  async def flow():
    await b.on_event(ev(type="message", channel_type="im", user="UANA",
                        text="always ask me before touching Kanban", ts="10.0", channel="DANA"))
    api.answer("chat-1", "Will do.\n\n" + note({"action": "add", "note": "Ask Ana before any Kanban change."}))
    await settle(b)
    await b.on_event(ev(type="app_mention", user="UANA", text=f"<@{BOT}> tidy the board", ts="11.0", channel="CDEV"))
    api.answer("chat-2", "Ok.")
    await settle(b)
    await b.on_event(ev(type="app_mention", user="UBEN", text=f"<@{BOT}> tidy the board", ts="12.0", channel="CDEV"))
    api.answer("chat-3", "Ok.")
    await settle(b)

  asyncio.run(flow())
  [reply] = [p for m, p in api.calls if m == "chat.postMessage" and p.get("thread_ts") == "10.0"]
  assert "Saved to your personal skills" in json.dumps(reply) and "mobius-channel-note" not in json.dumps(reply)
  assert "in channels as well" in json.dumps(reply)
  assert b.state.data["notes"].get("DANA") is None  # nothing kept as a DM note
  _, ana_channel, ben_channel = starts(api)
  assert "Ask Ana before any Kanban change." in ana_channel["system_prompt"]
  assert "Ask Ana before any Kanban change." not in ana_channel["content"]
  assert "Ask Ana before any Kanban change." not in ben_channel["system_prompt"]
  shown = published(api)["people"]["UANA"]
  assert shown["skills"][0]["text"] == "Ask Ana before any Kanban change."
  md = api.files["UANA.md"]
  assert md.startswith("---\nperson: ") and "slack_user: UANA" in md
  assert "- Ask Ana before any Kanban change. <!-- id: " in md


def test_the_owner_deleting_a_personal_skill_rewrites_or_removes_the_file(tmp_path):
  api, b = skills_bridge(tmp_path)
  b.state.data["personal"]["UANA"] = {"name": "Ana", "skills": [
    {"id": "s1", "text": "one", "at": 0, "level": "full"}, {"id": "s2", "text": "two", "at": 0, "level": "full"}]}
  owner = {"deleted_notes": ["s1"]}

  async def owner_choices():
    return owner
  b.owner_channel_choices = owner_choices
  asyncio.run(b.tick_watch())
  assert [s["id"] for s in b.personal("UANA")] == ["s2"] and "two" in api.files["UANA.md"]
  owner["deleted_notes"].append("s2")
  asyncio.run(b.tick_watch())
  assert b.personal("UANA") == [] and "UANA.md" not in api.files
  assert "UANA" not in published(api)["people"]


def test_notes_saved_in_a_direct_message_before_skills_become_that_persons_skills(tmp_path):
  api, b = skills_bridge(tmp_path)
  b.state.data["notes"] = {
    "DANA": [{"id": "n1", "text": "Kanban needs my OK.", "by": "Ana", "at": 0, "level": "full"}],
    "DOLD": [{"id": "n2", "text": "mobius.you means the repo.", "by": "Ben", "at": 0, "level": "full"}],
    "CDEV": [{"id": "n3", "text": "Deploys on Fridays.", "by": "Ana", "at": 0, "level": "full"}],
  }
  b.state.data["note_where"] = {"DANA": "a direct message", "DOLD": "a direct message", "CDEV": "#dev"}
  b.state.threads["DANA:1"] = {"channel": "DANA", "asker": {"id": "UANA", "name": "Ana"}}
  slack = api.slack

  def fake_slack(method, params=None, **kw):
    if method == "conversations.info" and params["channel"] == "DOLD":
      return {"ok": True, "channel": {"id": "DOLD", "is_im": True, "user": "UBEN"}}
    return slack(method, params, **kw)
  api.slack = fake_slack
  api.users["UBEN"] = {"id": "UBEN", "profile": {"display_name": "ben"}}

  asyncio.run(b.move_dm_notes_to_personal())
  assert [s["id"] for s in b.personal("UANA")] == ["n1"]
  assert [s["id"] for s in b.personal("UBEN")] == ["n2"]
  assert set(b.state.data["notes"]) == {"CDEV"} and set(b.state.data["note_where"]) == {"CDEV"}
  assert set(api.files) == {"UANA.md", "UBEN.md"}
  asyncio.run(b.move_dm_notes_to_personal())  # a second run has nothing left to move
  assert [s["id"] for s in b.personal("UANA")] == ["n1"]


# Whose personal skills a chat may change -------------------------------------------

TABLES = {"action": "add", "scope": "personal", "note": "Ana wants answers as tables."}
TEAM = [{"id": "UANA", "name": "Ana", "level": "full"}, {"id": "UBEN", "name": "Ben", "level": "full"}]


def two_person_thread(tmp_path, answer, ben_writes=True):
  """Ana asks in #dev; Ben writes in the same thread before the answer is read
  back (or doesn't); the answer carries ``answer``."""
  api, b = skills_bridge(tmp_path, access=TEAM)
  api.thread_reply_settings = {"require_mention": False}
  api.users["UBEN"] = {"id": "UBEN", "team_id": "T1", "profile": {"display_name": "ben"}}
  b.state.data["personal"]["UANA"] = {"name": "Ana", "skills": [
    {"id": "sAna", "text": "Ana reviews on Mondays.", "at": 0, "level": "full"}]}

  async def flow():
    await b.on_event(ev(type="app_mention", user="UANA", text=f"<@{BOT}> remember I want answers as tables",
                        ts="5.0", channel="CDEV"))
    if ben_writes:
      await b.on_event(ev(type="message", channel_type="channel", user="UBEN", text="+1",
                          ts="5.5", thread_ts="5.0", channel="CDEV"))
    api.answer("chat-1", "Sure.\n\n" + answer)
    await settle(b)
  asyncio.run(flow())
  return api, b


def test_a_personal_skill_is_never_saved_to_someone_who_joined_the_thread(tmp_path):
  api, b = two_person_thread(tmp_path, note(TABLES))
  assert b.personal("UBEN") == [] and "UBEN.md" not in api.files
  assert [s["id"] for s in b.personal("UANA")] == ["sAna"]   # nor to Ana, unasked by her alone
  [reply] = [p for m, p in api.calls if m == "chat.postMessage" and "Sure." in json.dumps(p)]
  assert core.PERSONAL_REFUSED in reply["text"] or "Not saved" in json.dumps(reply)


def test_a_personal_skill_from_a_thread_only_its_starter_wrote_in_goes_to_the_starter(tmp_path):
  api, b = two_person_thread(tmp_path, note(TABLES), ben_writes=False)
  assert [s["text"] for s in b.personal("UANA")][-1] == "Ana wants answers as tables."
  assert b.personal("UANA")[-1]["by"].lower() == "ana" and b.personal("UBEN") == []


def test_a_shared_thread_cannot_drop_the_starters_personal_skills(tmp_path):
  api, b = two_person_thread(tmp_path, note({"action": "remove", "id": "sAna"}))
  assert [s["id"] for s in b.personal("UANA")] == ["sAna"]


def test_chats_carrying_out_an_approved_task_or_ticket_save_no_personal_skills():
  owner = bridge.Bridge.memory_owner
  assert owner({"channel": "DANA", "dm": True, "asker": {"id": "UANA", "name": "Ana"}}) == ("UANA", "Ana", True)
  assert owner({"channel": "CDEV", "starter": {"id": "UANA", "name": "Ana"}, "people": ["UANA"]})[2]
  assert not owner({"channel": "CDEV", "starter": {"id": "UANA", "name": "Ana"}, "people": ["UANA", "UBEN"]})[2]
  assert not owner({"channel": "CDEV", "asker": {"id": "UANA", "name": "Ana"}})[2]   # from before people were kept
  assert not owner({"channel": "DANA", "dm": True, "asker": {"id": "UANA"}, "no_personal": True})[2]
  assert not owner({"channel": "CDEV", "asker": {"id": "UADA", "name": "Ada"}, "no_personal": True})[2]
  out = core.apply_memory_blocks(note(TABLES), [], [], ids(), "Ana", 1, core.FULL, personal_ok=False)
  assert out.personal == [] and out.notes == [] and out.text == core.PERSONAL_REFUSED


def test_notes_moved_from_direct_messages_stay_in_direct_messages(tmp_path):
  api, b = skills_bridge(tmp_path)
  b.state.data["notes"] = {"DANA": [{"id": "n1", "text": "Kanban needs my OK.", "by": "Ana", "at": 0, "level": "full"}]}
  b.state.threads["DANA:1"] = {"channel": "DANA", "asker": {"id": "UANA", "name": "Ana"}}
  asyncio.run(b.move_dm_notes_to_personal())
  [moved] = b.personal("UANA")
  assert moved["dm_only"] is True and "direct messages only" in api.files["UANA.md"]
  later = {"id": "s2", "text": "Use UTC.", "level": "full"}
  skills = [moved, later]
  assert core.personal_for(skills, core.FULL, dm=True) == skills
  assert core.personal_for(skills, core.FULL, dm=False) == [later]


# One reader for shared skill names ---------------------------------------------------

def test_hand_written_file_names_are_listed_and_opened_under_the_same_name(tmp_path):
  files = {"Deploy.md": "---\ntitle: Release steps\n---\nTag, then deploy.",
           "deploy_notes.md": "---\ntitle: Deploy notes\n---\nFridays only.",
           "deploy-notes.md": "Already named so: this one wins.", "___.md": "No name left."}
  storage = write_skills(tmp_path, files)
  listed = core.shared_skills_from(core.shared_skill_files(storage))
  assert [s["name"] for s in listed] == ["deploy", "deploy-notes"]
  assert listed[1]["body"] == "Already named so: this one wins."   # deploy_notes.md is skipped
  index = core.shared_skills_text(listed)
  for s in listed:
    assert f"- {s['name']}: " in index
    found, _ = core.read_shared_skill(storage, s["name"], full=True)
    assert found
  assert core.read_shared_skill(storage, "deploy_notes", full=True)[0]   # the file's own name works too
  assert core.read_shared_skill(storage, "Release steps", full=True)[0]


def test_the_job_index_and_the_tool_read_skills_the_same_way(tmp_path):
  files = {"Deploy.md": "Tag, then deploy.", "kanban.md": KANBAN}
  api, b = skills_bridge(tmp_path, shared=files)
  storage = write_skills(tmp_path / "s", files)
  assert asyncio.run(b.shared_skills()) == core.shared_skills_from(core.shared_skill_files(storage))


def test_in_a_thread_from_before_starters_were_kept_a_personal_item_is_refused_not_kept_as_a_note(tmp_path):
  api, b = skills_bridge(tmp_path)
  thread = {"channel": "CDEV", "chat_id": "c1", "level": "full", "asker": {"id": "UANA", "name": "Ana"}}
  text = asyncio.run(b.apply_memory_blocks(thread, note(TABLES)))
  assert text == core.PERSONAL_REFUSED
  assert b.notes("CDEV") == [] and b.personal("UANA") == []


# The install's own slug ------------------------------------------------------------
# Möbius names an app's tool after the slug this install got. A reinstall while
# the deleted copy keeps "slack-bridge" is "slack-bridge-2", and its confined
# chats must be granted, and every chat told, that install's tool.

def test_an_install_with_another_slug_grants_and_names_its_own_skill_tool(tmp_path):
  api, b = skills_bridge(tmp_path, shared={"kanban.md": KANBAN},
                         access=[{"id": "UANA", "name": "Ana", "level": "full"},
                                 {"id": "UBEN", "name": "Ben", "level": "limited"}])
  api.slug = "slack-bridge-2"
  api.users["UBEN"] = {"id": "UBEN", "team_id": "T1", "profile": {"display_name": "ben"}}

  async def flow():
    await b.on_event(ev(type="app_mention", user="UANA", text=f"<@{BOT}> hi", ts="1.0", channel="CDEV"))
    api.answer("chat-1", "Hi.")
    await settle(b)
    await b.on_event(ev(type="app_mention", user="UBEN", text=f"<@{BOT}> hi", ts="2.0", channel="CDEV"))
    api.answer("chat-2", "Hi.")
    await settle(b)

  asyncio.run(flow())
  full, limited = starts(api)
  assert limited["agent_access"]["allow_tools"] == [
    "review-bot.queue_review", "slack-bridge-2.read_skill", "web"]
  for start in (full, limited):
    assert "slack_bridge_2_read_skill tool" in start["system_prompt"]
    assert "slack_bridge_read_skill" not in start["system_prompt"]


def test_a_look_on_another_slug_may_call_that_installs_skill_tool(tmp_path):
  from test_channels import look
  api, b = look(tmp_path, core.NOTHING, before=lambda b: setattr(b.api, "slug", "slack-bridge-2"))
  [start] = starts(api)
  assert start["agent_access"] == {"scope": "tools",
                                   "allow_tools": ["slack-bridge-2.read_skill", "web"]}


def test_a_ticket_chat_on_another_slug_is_told_that_installs_skill_tool(tmp_path):
  from test_buttons import cards, click, read_along_ticket
  api, b = read_along_ticket(tmp_path)
  api.slug = "slack-bridge-2"

  async def skills():
    return [core.parse_shared_skill("kanban.md", KANBAN)]
  b.shared_skills = skills
  [card] = cards(api)

  async def flow():
    await b.on_click(click(card))
    api.answer("chat-1", "Created.")
    await settle(b)
  asyncio.run(flow())
  [start] = starts(api)
  assert "- kanban: Kanban tickets" in start["system_prompt"]
  assert "slack_bridge_2_read_skill tool" in start["system_prompt"]


class SlugApi:
  def __init__(self, answer):
    self.app_id, self.slug, self.answer = "12", core.DEFAULT_SLUG, answer

  def json(self, method, path, body=None):
    assert (method, path) == ("GET", "/api/apps/12")
    if isinstance(self.answer, Exception):
      raise self.answer
    return self.answer


def test_the_job_learns_its_slug_and_keeps_the_last_one_when_it_cant_ask(tmp_path):
  state = bridge.State(tmp_path / "s.json")
  api = SlugApi({"id": 12, "slug": "slack-bridge-2"})
  bridge.learn_slug(api, state)
  assert api.slug == "slack-bridge-2"

  later = SlugApi(RuntimeError("GET /api/apps/12 -> 503"))
  bridge.learn_slug(later, bridge.State(tmp_path / "s.json"))
  assert later.slug == "slack-bridge-2"

  first = SlugApi(RuntimeError("GET /api/apps/12 -> 503"))
  bridge.learn_slug(first, bridge.State(tmp_path / "new.json"))
  assert first.slug == core.DEFAULT_SLUG


def test_the_grants_stay_sorted_like_moebius_echoes_them_whatever_the_slug():
  for slug in ("slack-bridge", "slack-bridge-2", "a-bridge", "zz-bridge"):
    for access in (core.limited_access(slug), core.watch_access(slug)):
      assert access["allow_tools"] == sorted(access["allow_tools"])
      assert core.skill_tool_grant(slug) in access["allow_tools"]


def test_the_tool_name_follows_moebius_naming_rule():
  assert core.skill_tool_name("slack-bridge") == "slack_bridge_read_skill"
  assert core.skill_tool_name("slack-bridge-2") == "slack_bridge_2_read_skill"
  assert core.skill_tool_grant("slack-bridge-2") == "slack-bridge-2.read_skill"


# Review follow-ups ------------------------------------------------------------------

def test_a_personal_skill_saved_while_deletions_are_written_does_not_break_the_tick(tmp_path):
  api, b = skills_bridge(tmp_path)
  b.state.data["personal"]["UANA"] = {"name": "Ana", "skills": [
    {"id": "s1", "text": "one", "at": 0, "level": "full"}, {"id": "s2", "text": "two", "at": 0, "level": "full"}]}

  async def owner_choices():
    return {"deleted_notes": ["s1"]}
  b.owner_channel_choices = owner_choices
  write = b.write_personal_file

  async def write_while_someone_saves(uid):
    # Someone's first personal skill lands while the file is being written.
    b.state.data["personal"].setdefault("UBEN", {"name": "Ben", "skills": []})
    await write(uid)
  b.write_personal_file = write_while_someone_saves
  asyncio.run(b.tick_watch())
  assert [s["id"] for s in b.personal("UANA")] == ["s2"] and "UBEN" in b.state.data["personal"]


def test_a_failed_shared_skills_read_is_not_retried_by_every_new_chat(tmp_path, monkeypatch):
  api, b = skills_bridge(tmp_path)
  request = api.request
  monkeypatch.setattr(bridge.time, "time", lambda: 1000.0)

  def failing(method, path, body=None, **kw):
    if "/apps-list/" in path:
      api.mobius.append((method, path, body))
      return 503, {}, b"{}"
    return request(method, path, body, **kw)
  api.request = failing

  async def flow():
    for _ in range(3):
      assert await b.shared_skills() == []
  asyncio.run(flow())
  assert len([p for m, p, _ in api.mobius if "/apps-list/" in p and "/skills/" in p]) == 1

  monkeypatch.setattr(bridge.time, "time", lambda: 1000.0 + bridge.SHARED_SKILLS_RETRY_SECONDS)
  asyncio.run(b.shared_skills())
  assert len([p for m, p, _ in api.mobius if "/apps-list/" in p and "/skills/" in p]) == 2
