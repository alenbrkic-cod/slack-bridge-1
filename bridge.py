#!/usr/bin/env python3
"""Slack Bridge job: keeps one Slack Socket Mode connection open and turns
Slack messages into agent turns on this Möbius, posting each answer back into
its Slack thread.

The platform runs this every minute and never runs two copies at once, so a
live connection simply makes later ticks skip. The run exits before its
two-hour app token expires; replies still owed are saved and finished by the
next run. Slack tokens stay in the owner's key vault: every Slack call is a
vault borrow, and the WebSocket address Slack returns needs no token.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bridge_core as core  # noqa: E402
import knowledge as kb  # noqa: E402

BOT_KEY = "slack-bot-token"
APP_KEY = "slack-app-token"
# An app made with Create new app on a Möbius that can sign in to Slack has no
# pasted bot token: the window records the vault key its Add to Slack sign-in
# fills here, {"key": name, "appId": Slack app id, "previous": {"key", "appId"}},
# where previous is the sign-in the bridge answered with when that app was
# made to replace it. Written only by the window; resolve_bot_key reads it.
BOT_SIGNIN_FILE = "bot-key.json"
# {"at": ms}: the window saw every Slack key allowed while this job reported
# needs_keys. A note newer than the last failed key check ends the wait. Written
# only by the window; keys_allowed_at reads it.
KEYS_ALLOWED_FILE = "keys-allowed.json"
# A borrow with that key answers 409 with one of these until it is signed in (again).
SIGNIN_NEEDED = {
  "not_signed_in": "Slack Bridge isn't added to Slack yet. Press Add to Slack in Slack Bridge's Settings.",
  "reauth_required": "Slack signed Slack Bridge out. Press Add to Slack in Slack Bridge's Settings to sign in again.",
}
# Signed in, but slack-app-token is another Slack app's: events would come from one app and replies go out as another.
SIGNIN_OTHER_APP = ("Slack Bridge is added to Slack, but its app-level token (slack-app-token) is from another "
                    "Slack app. Replace it in Settings › Keys with the new app's app-level token.")
RUN_SECONDS = 100 * 60          # the job's app token lasts 2 hours
POLL_SECONDS = 4
STREAM_POLL_SECONDS = 1.5       # how often a running turn is read while it streams
STREAM_EVERY_SECONDS = 2.5      # at most one edit of the in-progress message this often
NO_ANSWER_SECONDS = 180         # idle with no answer this long: tell Slack
GIVE_UP_SECONDS = 12 * 3600
KEY_RETRY_SECONDS = 10 * 60
CACHE_SECONDS = 300
HEARTBEAT_SECONDS = 60
SETUP_POLL_SECONDS = 20         # how often a run checks the window's Slack setup for a change
ACCESS_FILE = "access.json"      # {"allowed": [...], "blocked": [...]}, written only by the window
REQUESTS_FILE = "requests.json"  # people who asked, written only by this job
THREAD_REPLIES_OWNER_FILE = "thread-replies-owner.json"  # {"require_mention": bool}, written by Settings
TEAM_RESET_FILE = "team-reset.json"  # {"at": ms}: the window deleted a Slack app (reset_team)
REQUEST_RENOTIFY_SECONDS = 24 * 3600
WAITING_REACTION = "hourglass_flowing_sand"  # on a message whose sender awaits access
WAITING_KEEP = 5
REVIEW_COMPLETIONS_PATH = "/api/services/review-bot/slack-completions"
REVIEW_LESSON_PATH = "/api/services/review-bot/slack-lesson"
REVIEW_VERDICTS = {
  "APPROVE": "Approved", "REQUEST_CHANGES": "Changes requested", "COMMENT": "Commented",
}
LESSON_DECISION_MESSAGES = {
  "approved": "Your Review Bot suggestion was approved and added to the playbook.",
  "sent": "Your Review Bot suggestion was approved and sent to the team. It isn't in the playbook yet.",
}
DECISION_POLL_SECONDS = 15
CHECK_FAILED = "Möbius can't check access right now. Please try again shortly."  # how soon an Allow reaches the person waiting
READ_FAILURES_BEFORE_GIVING_UP = 15     # about a minute of refused reads
ACTIVITY_KEEP = 100             # Logs shows 20 and the rest on Show more
# Days the Usage page keeps each day's people and places for (its longest
# range is 90 days, plus one so a day is never folded while still shown).
USAGE_DETAIL_DAYS = 91
# Reply-time bands on the Usage page: (upper bound in seconds, key).
REPLY_BANDS = ((30, "30s"), (60, "1m"), (120, "2m"), (300, "5m"))
# How long a finished chat's runs may take to report their tokens and cost.
SPEND_SETTLE_SECONDS = 3600
SEEN_KEEP = 500
SCHEDULE_OWNER_FILE = "schedule-owner.json"  # {"paused", "deleted", "full": [ids], "run_now": {id: ms}}, written only by the window
SCHEDULE_TICK_SECONDS = 30
SCHEDULE_AGENT_SECONDS = 60 * 60   # how long a scheduled run may take to write its post
APPROVALS_FILE = "approvals.json"              # Limited people's requests for the owner and their outcome, written only by this job
APPROVALS_OWNER_FILE = "approvals-owner.json"  # {"decisions": {id: "approve" | "decline"}}, written only by the window
CHANNELS_FILE = "channels.json"              # channels, notes and watch status, written only by this job
CHANNEL_OWNER_FILE = "channels-owner.json"   # {"watched": [ids], "deleted_notes": [ids]}, written only by the window
WATCH_TICK_SECONDS = 60
CHANNEL_LIST_SECONDS = 30 * 60
RELEASES_FILE = "releases.json"               # each release watch's last commit and post, written only by this job
RELEASES_OWNER_FILE = "releases-owner.json"   # {"watches": [{id, name, url, channel}]}, the owner's choice
RELEASE_USER_AGENT = "mobius-slack-bridge (release posts)"  # some sites refuse Python's default
SHARED_SKILLS_SECONDS = 60        # how long the shared skills read are reused
MEMORY_LOOKUP_SECONDS = 3600      # how long the Memory app's slug, once found, is reused
SHARED_SKILLS_RETRY_SECONDS = 15  # after a failed read, the last ones are kept this long
CONFINE_RETRY_SECONDS = 6 * 3600   # after Möbius couldn't confine a chat, ask again this much later


class VaultDenied(Exception):
  """The key is missing or not approved for this app on that path."""


class SlackError(Exception):
  pass


# Slack's answers for a token that will never work again, as after its Slack
# app was deleted: the bridge stops reconnecting and says so.
DEAD_TOKEN_CODES = {"invalid_auth", "not_authed", "account_inactive", "token_revoked", "app_deleted"}
APP_GONE = ("Slack no longer accepts the bridge's tokens ({code}). If its Slack app was deleted, "
            "create a new one on Home or add another app's tokens in Settings.")


def dead_token(exc: Exception) -> str:
  """Slack's code when ``exc`` says the token is gone for good, else ''."""
  if not isinstance(exc, SlackError):
    return ""
  code = str(exc).rsplit(": ", 1)[-1].strip()
  return code if code in DEAD_TOKEN_CODES else ""


class AppMismatch(Exception):
  """The bot key and the app-level token belong to different Slack apps (or
  the bot key's app couldn't be told): the run neither publishes the pair as
  one app nor dispatches anything with it."""


APP_MISMATCH = ("Slack Bridge's bot token and its app-level token (slack-app-token) are from different Slack "
                "apps. Replace one in Settings so both are from the same app.")


class ScheduleProblem(Exception):
  """Why a scheduled post wasn't made, in words for the owner."""


class LimitUnavailable(Exception):
  """This Möbius did not confirm a Limited chat's confinement, so no turn was sent."""


class AudienceChanged(Exception):
  """The person's access or the integrations they may use changed while a
  Slack message waited under its thread's lock: on_event decides again and
  chooses its chat under the new decision."""


AUDIENCE_TRIES = 3  # choices that keep changing past this stop the message
RESETTING = "Slack Bridge is resetting its Team list after its Slack app was deleted"


@dataclass
class Policy:
  """One current decision about a sender: their access (the Team page), the
  integrations kept from them at Full, and why nothing may be sent at all
  (problem: "reset" while a deleted app's reset is under way, "audience" when
  who may use integrations can't be read)."""
  access: "core.Access"
  decisions: dict | None
  withheld: tuple = ()
  problem: str = ""


class IntegrationsLimitUnavailable(Exception):
  """This Möbius can't keep some integrations from a Full chat, so no turn was sent."""


LIMIT_UNAVAILABLE = ("Your access to this bot is Limited, and this Möbius can't enforce that "
                     "yet, so I didn't start. Ask the owner to update Möbius.")
INTEGRATIONS_LIMIT_UNAVAILABLE = (
  "The owner chose who can use some of this bot's integrations, and this Möbius can't keep "
  "them to those people yet, so I didn't start. Ask the owner to update Möbius.")


class _Done(Exception):
  """A learning run that had nothing to read: settled, nothing failed."""


class ScheduleHeld(Exception):
  """A schedule whose creator, or the person it messages, can't use the bot:
  a recurring one waits instead of posting, a one-time one isn't sent. The
  message is the reason, without a verdict: "Ben can't use the bot any more"."""


def signin_needed(status: int, payload: bytes) -> str:
  """The owner-facing reason when a borrow was refused because the key's
  Slack sign-in is missing or was revoked; empty for any other answer."""
  if status != 409:
    return ""
  try:
    body = json.loads(payload)
  except ValueError:
    return ""
  code = body.get("code") if isinstance(body, dict) else None
  if code is None and isinstance(body, dict) and isinstance(body.get("detail"), dict):
    code = body["detail"].get("code")
  return SIGNIN_NEEDED.get(code, "") if isinstance(code, str) else ""


class Mobius:
  """This Möbius's API with the job's app token."""

  def __init__(self, base: str, token: str, app_id: str, slug: str = core.DEFAULT_SLUG):
    self.base = base.rstrip("/")
    self.token = token
    self.app_id = app_id
    self.slug = slug  # this install's slug, which names its tools (learn_slug)
    self._readers: dict[str, tuple[float, str]] = {}  # chat_id -> (expiry, session)
    self.bot_key = BOT_KEY  # what sends the bot's Slack calls; see resolve_bot_key
    self.signin_key = ""    # the Add to Slack sign-in the window recorded, signed in or not
    self.bot_ready = True   # False: the chosen sign-in isn't signed in (the vault will say so)
    self.signin_other_app = False  # sign-ins are recorded, all for other apps than slack-app-token's
    self.installer = ""     # who signed the chosen key in with Add to Slack (Slack user id), "" unknown
    self._signed_in_by: dict[str, str] = {}  # key -> who signed it in, as the vault last said

  def _recorded_signins(self) -> list[dict]:
    """The window's sign-ins, newest first: [{"key", "app"}], app "" when unknown."""
    try:
      status, _, payload = self.request("GET", f"/api/storage/apps/{self.app_id}/{BOT_SIGNIN_FILE}")
      record = json.loads(payload) if status == 200 else None
    except Exception:  # noqa: BLE001 - no record: the pasted token
      record = None
    found = []
    for entry in (record, record.get("previous") if isinstance(record, dict) else None):
      name = entry.get("key") if isinstance(entry, dict) else None
      if isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,128}", name):
        app = entry.get("appId")
        found.append({"key": name, "app": app if isinstance(app, str) else ""})
      if not found:
        break  # a previous sign-in counts only beside a usable newest one
    return found

  def keys_allowed_at(self) -> float:
    """When the window last saw every Slack key allowed, in seconds; 0 when unknown."""
    try:
      status, _, payload = self.request("GET", f"/api/storage/apps/{self.app_id}/{KEYS_ALLOWED_FILE}")
      at = json.loads(payload).get("at") if status == 200 else None
    except Exception:  # noqa: BLE001 - no note: keep waiting
      return 0.0
    return at / 1000 if isinstance(at, (int, float)) and not isinstance(at, bool) else 0.0

  def _stored(self, name: str):
    """One of the window's storage files: its value, None when never saved.
    Raises when storage can't say, so a hiccup never reads as a change."""
    status, _, payload = self.request("GET", f"/api/storage/apps/{self.app_id}/{name}")
    if status == 404:
      return None
    if status != 200:
      raise RuntimeError(f"reading {name}: {status}")
    return json.loads(payload)

  def setup_marks(self) -> tuple:
    """What the window's Slack setup says now, to compare during a run: the
    recorded Add to Slack sign-ins and whether the newest is signed in and by
    whom, the Slack app the window remembers, and when it last saw every key
    allowed. A new app, a sign-in, a deletion or a newly allowed token each
    change it. Raises when any of it can't be read."""
    record = self._stored(BOT_SIGNIN_FILE)
    entries = [record, record.get("previous") if isinstance(record, dict) else None]
    signins = tuple((e.get("key"), e.get("appId"), e.get("at")) if isinstance(e, dict) else None for e in entries)
    newest = record.get("key") if isinstance(record, dict) else None
    signed = None
    if isinstance(newest, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,128}", newest):
      state, who = self._signin_status(newest)
      signed = (state, who)
    remembered = self._stored("slack-app.json")
    allowed = self._stored(KEYS_ALLOWED_FILE)
    return (signins, signed,
            remembered.get("appId") if isinstance(remembered, dict) else None,
            allowed.get("at") if isinstance(allowed, dict) else None)

  def _signin_status(self, name: str) -> tuple[bool, str]:
    """Whether sign-in key ``name`` is signed in, and who signed it in
    (Slack's installing user; "" when unknown, as from a Möbius before
    signed_in_by). Raises when the vault can't say."""
    status, _, payload = self.request("GET", f"/api/keys/{name}/oauth2")
    body = json.loads(payload) if status == 200 else {}
    if status not in (200, 404):
      raise RuntimeError(f"reading sign-in {name}: {status}")
    who = body.get("signed_in_by")
    return body.get("signed_in") is True, who if isinstance(who, str) and re.fullmatch(r"[UW][A-Z0-9]{2,30}", who) else ""

  def _signed_in(self, name: str) -> bool:
    """Whether sign-in key ``name`` is signed in; also notes who signed it in."""
    try:
      signed, who = self._signin_status(name)
    except Exception:  # noqa: BLE001 - unknown: not signed in
      return False
    self._signed_in_by[name] = who
    return signed

  def resolve_bot_key(self, slack_app: str = "") -> str:
    """Choose the key the bot's Slack calls borrow, once per run.

    The bot key must belong to the same Slack app as slack-app-token, whose
    socket brings the events: ``slack_app`` is that app's id when known. Then
    the recorded sign-in for that app is used, even signed out (the vault then
    tells the owner to sign in again), and with none for it the pasted
    slack-bot-token. So a new app made to replace the connected one takes over
    only once its own app-level token is in. Without ``slack_app`` (the
    app-level token isn't in yet), the newest signed-in record is used.
    A Möbius without sign-ins, a missing record or any failed read keeps
    slack-bot-token, so setups made by pasting tokens work exactly as before."""
    self.bot_key, self.signin_key, self.bot_ready, self.signin_other_app = BOT_KEY, "", True, False
    self._signed_in_by = {}
    try:
      return self._choose_bot_key(slack_app)
    finally:
      self.installer = self._signed_in_by.get(self.bot_key, "") if self.bot_ready else ""

  def _choose_bot_key(self, slack_app: str) -> str:
    recorded = self._recorded_signins()
    if not recorded:
      return self.bot_key
    self.signin_key = recorded[0]["key"]
    if slack_app and any(r["app"] for r in recorded):
      mine = [r for r in recorded if r["app"] == slack_app]
      if not mine:
        self.signin_other_app = True
        return self.bot_key
      chosen = next((r for r in mine if self._signed_in(r["key"])), None)
      self.bot_ready = chosen is not None
      self.bot_key = self.signin_key = (chosen or mine[0])["key"]
      return self.bot_key
    for entry in recorded:
      if self._signed_in(entry["key"]):
        self.bot_key = entry["key"]
        break
    return self.bot_key

  def request(self, method: str, path: str, body=None, raw: bytes | None = None,
              content_type: str = "application/json", timeout: float = 30,
              bearer: str | None = None, headers: dict | None = None):
    data = raw if raw is not None else (
      json.dumps(body).encode() if body is not None else None
    )
    req = urllib.request.Request(self.base + path, data=data, method=method)
    req.add_header("Authorization", f"Bearer {bearer or self.token}")
    for name, value in (headers or {}).items():
      req.add_header(name, value)
    if data is not None:
      req.add_header("Content-Type", content_type)
    try:
      with urllib.request.urlopen(req, timeout=timeout) as res:
        payload = res.read()
        return res.status, dict(res.headers), payload
    except urllib.error.HTTPError as err:
      return err.code, dict(err.headers or {}), err.read()

  def json(self, method: str, path: str, body=None, *, bearer: str | None = None,
           headers: dict | None = None) -> dict:
    status, _, payload = self.request(method, path, body, bearer=bearer, headers=headers)
    if status >= 400:
      raise RuntimeError(f"{method} {path} -> {status}: {payload[:300]!r}")
    return json.loads(payload or b"{}")

  def read_chat(self, chat_id: str, limit: int = 6) -> dict:
    """One of this app's own chats, with its messages and running state.

    The owner-only chat route refuses app tokens; an app reads a chat it
    created through a short-lived participant session for that one chat
    (the same pass an app's embedded chat panel uses), refreshed before
    its 15-minute expiry.
    """
    session, instance = self._session(chat_id)
    try:
      return self.json("GET", f"/api/chats/{chat_id}?limit={limit}", bearer=session,
                       headers={"X-Mobius-Embed-Instance": instance})
    except RuntimeError:
      self._readers.pop(chat_id, None)  # re-mint on the next poll
      raise

  def chat_usage(self, chat_id: str) -> dict | None:
    """Tokens and cost of every run of one of this app's own chats, read
    through the same participant session as read_chat. None when this
    Möbius doesn't show an app its chats' usage; no runs once it is gone."""
    session, instance = self._session(chat_id)
    status, _, payload = self.request("GET", f"/api/chats/{chat_id}/usage", bearer=session,
                                      headers={"X-Mobius-Embed-Instance": instance})
    if status == 404:
      return {"runs": []}
    if status in (403, 405):
      return None
    if status >= 400:
      self._readers.pop(chat_id, None)
      raise RuntimeError(f"GET /api/chats/{chat_id}/usage -> {status}")
    return json.loads(payload or b"{}")

  def _session(self, chat_id: str) -> tuple[str, str]:
    instance = f"slack-bridge-job-{chat_id}"
    expiry, session = self._readers.get(chat_id, (0.0, ""))
    if time.time() >= expiry:
      grant = self.json("POST", f"/api/app-chats/{chat_id}/embed-capability",
                        {"instance_id": instance})
      session = self.json("POST", "/api/app-chat-embeds/session",
                          {"instance_id": instance},
                          bearer=grant["capability"])["token"]
      self._readers[chat_id] = (time.time() + 12 * 60, session)
    return session, instance

  def generated_file(self, chat_id: str, name: str) -> bytes:
    """One file an answer in this app's chat delivered, through the same
    participant session, exchanged for a short-lived media pass."""
    session, instance = self._session(chat_id)
    media = self.json("POST", f"/api/chats/{chat_id}/media-token", {}, bearer=session,
                      headers={"X-Mobius-Embed-Instance": instance})["token"]
    path = f"/api/chats/{chat_id}/generated-files/{urllib.parse.quote(name, safe='')}"
    status, _, payload = self.request("GET", path, bearer=media, timeout=120)
    if status != 200:
      raise RuntimeError(f"GET generated file -> {status}")
    return payload

  def upload_to_chat(self, chat_id: str, image: dict) -> dict:
    """Save one file as an upload in one of this app's chats, through the
    same participant session, and return what Möbius recorded for it.

    One file per request: Möbius refuses any request body over 64 MiB, and
    a message's files together can be larger than that."""
    session, instance = self._session(chat_id)
    boundary = f"slackbridge{uuid.uuid4().hex}"
    name = image["name"].replace('"', "_").replace("\r", "_").replace("\n", "_")
    body = b"".join((
      (f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; "
       f"filename=\"{name}\"\r\nContent-Type: {image['mime_type']}\r\n\r\n").encode(),
      image["data"], f"\r\n--{boundary}--\r\n".encode()))
    status, _, payload = self.request(
      "POST", f"/api/chats/{chat_id}/uploads", raw=body, timeout=120,
      content_type=f"multipart/form-data; boundary={boundary}", bearer=session,
      headers={"X-Mobius-Embed-Instance": instance})
    if status >= 400:
      raise RuntimeError(f"POST uploads -> {status}: {payload[:200]!r}")
    return json.loads(payload)[0]

  def slack_file(self, path: str, mimetype: str) -> tuple[str, bytes]:
    """One private Slack file of the type Slack described, with the bot
    token added by the vault. Returns its content type and bytes."""
    status, headers, payload = self.request(
      "GET", f"/api/keys/use/{self.bot_key}/{core.SLACK_FILES_HOST}{path}", timeout=120)
    lower = {k.lower(): v for k, v in headers.items()}
    if signin_needed(status, payload):
      raise VaultDenied(signin_needed(status, payload))
    if lower.get("x-vault-denied") or status in (401, 403) and b"vault" in payload.lower():
      raise VaultDenied("the owner hasn't allowed the bot token to download Slack files yet")
    # Without files:read Slack redirects to its sign-in page (the vault hands
    # the redirect back instead of following it) or answers with that page.
    no_scope = SlackError("Slack didn't hand over the file (the app may need the files:read scope)")
    if 300 <= status < 400:
      raise no_scope
    if status != 200:
      raise SlackError(f"Slack answered HTTP {status}")
    ctype = (lower.get("content-type") or "").split(";")[0].strip().lower()
    if not core.download_is(mimetype, ctype, payload):
      raise no_scope
    if len(payload) > core.MAX_INCOMING_BYTES:
      raise SlackError(f"over {core.MAX_INCOMING_BYTES // 2**20} MB")
    # An image keeps the type Slack served it as; a document, the one Slack
    # described (its download is often served as a generic binary).
    return (ctype if core.is_image(mimetype) else mimetype), payload

  def upload_bytes(self, url: str, data: bytes) -> None:
    """Send a file's bytes to the one-time upload address Slack issued.
    The address itself is the permission, so no token goes with it."""
    if not url.startswith("https://files.slack.com/"):
      raise SlackError("Slack gave an unexpected upload address.")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/octet-stream")
    try:
      with urllib.request.urlopen(req, timeout=300) as res:
        if res.status != 200:
          raise SlackError(f"file upload HTTP {res.status}")
    except urllib.error.HTTPError as err:
      raise SlackError(f"file upload HTTP {err.code}") from None

  # Slack, through the vault --------------------------------------------------

  def slack(self, api_method: str, params: dict | None = None, *,
            key: str = BOT_KEY, as_json: bool = False) -> dict:
    if key == BOT_KEY:  # the bot's calls go with whichever bot key this run uses
      key = self.bot_key
    path = f"/api/keys/use/{key}/slack.com/api/{api_method}"
    if as_json:
      raw = json.dumps(params or {}).encode()
      ctype = "application/json; charset=utf-8"
    else:
      raw = urllib.parse.urlencode(params or {}).encode()
      ctype = "application/x-www-form-urlencoded"
    status, headers, payload = self.request("POST", path, raw=raw, content_type=ctype)
    lower = {k.lower(): v for k, v in headers.items()}
    if signin_needed(status, payload):
      raise VaultDenied(signin_needed(status, payload))
    if lower.get("x-vault-denied") or status in (401, 403, 404) and b"vault" in payload.lower():
      label = "app-level token" if key == APP_KEY else "bot token"
      raise VaultDenied(f"The Slack {label} isn't added or allowed for Slack Bridge yet.")
    if status == 429:
      raise SlackError("ratelimited")
    if status >= 400:
      raise SlackError(f"{api_method} HTTP {status}: {payload[:200]!r}")
    data = json.loads(payload or b"{}")
    if not data.get("ok"):
      raise SlackError(f"{api_method}: {data.get('error')}")
    return data


class State:
  """Job state that must survive between runs (threads and owed replies)."""

  def __init__(self, path: Path):
    self.path = path
    try:
      self.data = json.loads(path.read_text())
    except (OSError, ValueError):
      self.data = {}
    self.data.setdefault("threads", {})
    self.data.setdefault("seen", [])
    self.data.setdefault("activity", [])
    self.data.setdefault("schedules", [])       # written only by this job
    self.data.setdefault("schedule_runs", {})   # id -> {slot, pending, last, last_text}
    self.data.setdefault("notes", {})           # conversation id -> [{id, text, by, at}]
    self.data.setdefault("note_where", {})      # conversation id -> "#dev", for the window
    self.data.setdefault("personal", {})        # Slack user id -> {name, skills: [{id, text, by, at, level}]}
    self.data.setdefault("watch", {})           # channel id -> buffer, counts, pending look
    self.data.setdefault("approvals", {})       # id -> a Limited person's request for the owner
    self.data.setdefault("suggestions", {})     # id -> an action a full chat suggested, for the owner's buttons
    self.data.setdefault("offered", {})         # thread scope -> when the bot invited replies there
    self.data.setdefault("offered_prs", {})     # channel id -> {owner/repo#n: when a review was offered}
    self.data.setdefault("releases", {})        # watch id -> {sha, checked_at, posted_at, last, problem}
    self.data.setdefault("learn", {})           # channel id -> {read_from, last_run, more, failed, pending, last}
    self.data.setdefault("drafts", {})          # id -> a skill a learning run drafted, and its outcome
    self.data.setdefault("spend_due", {})       # chat id -> {kind, at, scope?, spend_runs?}: tokens and cost not yet counted
    self.data.pop("spend_counted", None)        # run-id lists of a pre-release 0.21.0 build
    self.data.pop("chat_channels", None)        # where each chat was, for knowledge pages (gone since 0.19.0)
    if "usage" not in self.data:                # {since, days: {YYYY-MM-DD: counts}}, for the Usage page
      seed = [e for e in reversed(self.data["activity"]) if e.get("at")]
      self.data["usage"] = {"since": min((e["at"] for e in seed), default=int(time.time())), "days": {}}
      for entry in seed:
        self.tally(entry)

  def save(self) -> None:
    tmp = self.path.with_suffix(".tmp")
    tmp.write_text(json.dumps(self.data, indent=1))
    os.replace(tmp, self.path)

  @property
  def threads(self) -> dict:
    return self.data["threads"]

  def _quiet_marker(self, channel: str, thread_ts: str) -> Path:
    # One marker per Slack thread, shared by every access-level chat. A local
    # operator can quiet an existing thread without racing a state snapshot.
    key = hashlib.sha256(f"{channel}:{thread_ts}".encode()).hexdigest()
    return self.path.parent / "quiet-threads" / key

  def thread_is_quiet(self, channel: str, thread_ts: str) -> bool:
    return self._quiet_marker(channel, thread_ts).is_file()

  def _reply_override(self, channel: str, thread_ts: str) -> Path:
    return self._quiet_marker(channel, thread_ts).with_suffix(".replies")

  def thread_replies_enabled(self, channel: str, thread_ts: str) -> bool:
    return self._reply_override(channel, thread_ts).is_file()

  def set_thread_quiet(self, channel: str, thread_ts: str, quiet: bool) -> None:
    marker = self._quiet_marker(channel, thread_ts)
    if quiet:
      marker.parent.mkdir(exist_ok=True)
      marker.touch()
      self._reply_override(channel, thread_ts).unlink(missing_ok=True)
    else:
      marker.parent.mkdir(exist_ok=True)
      self._reply_override(channel, thread_ts).touch()
      marker.unlink(missing_ok=True)

  def seen(self, key: str) -> bool:
    if key in self.data["seen"]:
      return True
    self.data["seen"] = (self.data["seen"] + [key])[-SEEN_KEEP:]
    return False

  def invite_replies(self, team: str, channel: str, thread_ts: str) -> None:
    # A reply starts a normal chat at the writer's access level; it never
    # resumes the scheduled or read-along run that produced the post.
    offered = self.data["offered"]
    offered[f"slack:{team}:{channel}:{thread_ts}"] = time.time()
    for scope in sorted(offered, key=offered.get)[:max(0, len(offered) - 300)]:
      offered.pop(scope)
    self.save()

  def log(self, **entry) -> None:
    entry["at"] = int(time.time())
    self.data["activity"] = ([entry] + self.data["activity"])[:ACTIVITY_KEEP]
    self.tally(entry)

  def tally(self, entry: dict) -> None:
    """Count one logged event into its UTC day for the Usage page. The
    activity log keeps only the latest few entries; these counts are kept
    for good (one small entry a day, see fold_usage); the first run seeds
    them from that log and says since when."""
    kind = usage_kind(entry.get("outcome") or "")
    if kind is None:
      return
    bucket = self.usage_day(entry.get("at") or time.time())
    bucket[kind] = bucket.get(kind, 0) + 1
    if kind == "requests":
      person = bucket.setdefault("people", {}).setdefault(entry.get("user") or "?", {"n": 0})
      person["n"] += 1
      if entry.get("name"):
        person["name"] = entry["name"]
      places = bucket.setdefault("places", {})
      where = entry.get("where") or "?"
      places[where] = places.get(where, 0) + 1

  def usage_day(self, at: float) -> dict:
    """The Usage page's counts for the UTC day of ``at``."""
    days = self.data["usage"]["days"]
    day = time.strftime("%Y-%m-%d", time.gmtime(at))
    if day not in days:
      self.fold_usage()
    return days.setdefault(day, {})

  def tally_reply(self, seconds: float | None, model: str) -> None:
    """Count one answered request: how long the answer took (None when it
    waited on the owner, which says nothing about the bot's speed) and the
    model that wrote it."""
    bucket = self.usage_day(time.time())
    if seconds is not None:
      seconds = max(0, round(seconds))
      bucket["replies"] = bucket.get("replies", 0) + 1
      bucket["reply_s"] = bucket.get("reply_s", 0) + seconds
      bucket["reply_max"] = max(bucket.get("reply_max", 0), seconds)
      band = next((key for limit, key in REPLY_BANDS if seconds < limit), "more")
      bands = bucket.setdefault("reply_bands", {})
      bands[band] = bands.get(band, 0) + 1
    if model:
      models = bucket.setdefault("models", {})
      models[model] = models.get(model, 0) + 1

  def tally_spend(self, at: float, kind: str, tokens_in: int, tokens_out: int,
                  cost: float | None) -> None:
    """Count one finished run's tokens and cost into the day it ended, under
    what the bot was doing (requests, scheduled, reading or learning)."""
    bucket = self.usage_day(at)
    bucket["tokens_in"] = bucket.get("tokens_in", 0) + tokens_in
    bucket["tokens_out"] = bucket.get("tokens_out", 0) + tokens_out
    by_tokens = bucket.setdefault("tokens_by", {})
    by_tokens[kind] = by_tokens.get(kind, 0) + tokens_in + tokens_out
    if cost is not None:
      bucket["cost"] = round(bucket.get("cost", 0) + cost, 6)
      by_cost = bucket.setdefault("cost_by", {})
      by_cost[kind] = round(by_cost.get(kind, 0) + cost, 6)

  def fold_usage(self) -> None:
    """Fold the people and places of days past the Usage page's longest
    range into one ``earlier`` total, so state.json and status.json stop
    growing with every person and place of every day. The day's counts stay
    for the chart; "All time" adds ``earlier`` back for its lists."""
    usage = self.data["usage"]
    cutoff = time.strftime("%Y-%m-%d", time.gmtime(time.time() - USAGE_DETAIL_DAYS * 86400))
    for day, bucket in usage["days"].items():
      if day >= cutoff or not ("people" in bucket or "places" in bucket):
        continue
      earlier = usage.setdefault("earlier", {"people": {}, "places": {}})
      for uid, person in bucket.pop("people", {}).items():
        kept = earlier["people"].setdefault(uid, {"n": 0})
        kept["n"] += person.get("n", 0)
        if person.get("name"):
          kept["name"] = person["name"]
      for where, n in bucket.pop("places", {}).items():
        earlier["places"][where] = earlier["places"].get(where, 0) + n


def run_ended_at(run: dict) -> float | None:
  """When a chat run ended (UTC epoch seconds), or None while it runs."""
  ended = run.get("ended_at")
  if not ended:
    return None
  try:
    when = datetime.fromisoformat(str(ended).replace("Z", "+00:00"))
  except ValueError:
    return time.time()
  return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp()


def usage_kind(outcome: str) -> str | None:
  """Which Usage count a logged outcome adds to, if any."""
  if outcome == "sent":
    return "requests"
  if outcome == "refused":
    return "refused"
  if outcome == "scheduled post posted":
    return "scheduled"
  if outcome in ("watching: offered help", "watching: offered a review", "watching: suggested tickets"):
    return "offers"
  if outcome == "learning: learned":
    return "learning"
  if outcome in ("failed", "error") or outcome.endswith(" failed") or outcome.endswith(": failed"):
    return "problems"
  return None


class Bridge:
  def __init__(self, api: Mobius, state: State, *, origin: str = ""):
    self.api = api
    self.state = state
    self.origin = origin.rstrip("/")
    self.bot_user = ""
    self.bot_name = ""
    self.team_name = ""
    self.team_id = ""
    self.bot_app = ""       # the Slack app the bot key belongs to (whoami, from bots.info)
    self.verified_app = ""  # set once the socket's app is shown to be bot_app: only then events go on
    self.status = {"state": "starting"}
    self.locks: dict[str, asyncio.Lock] = {}
    self.watchers: dict[str, asyncio.Task] = {}
    self.inflight: set[asyncio.Task] = set()
    self.schedule_tasks: dict[str, asyncio.Task] = {}
    self.schedules_checked = False  # a full schedule check has run since this bridge started
    self._users: dict[str, tuple[float, dict]] = {}
    self._people: tuple[float, list] | None = None  # (when, users.list members)
    self._channels: dict[str, tuple[float, str, bool]] = {}  # id -> (read at, name, shared outside)
    self.channel_choices: dict = {}   # the owner's channels-owner.json, refreshed each watch tick
    self.look_tasks: dict[str, asyncio.Task] = {}
    self.review_bot: bool | None = None  # learned from Review Bot's completion check; None until then
    self._listed_at = 0.0
    self._shared: list = []          # the owner's shared skills, as last read
    self._shared_at = 0.0
    self._shared_failed_at = 0.0
    self.learn_task: asyncio.Task | None = None
    self.learning = ""               # the channel learn_task is for
    self._memory: str | None = None  # the Memory app's slug, as last looked up
    self._memory_at = 0.0

  # Slack helpers --------------------------------------------------------------

  async def slack(self, method: str, params: dict | None = None, **kw) -> dict:
    return await asyncio.to_thread(self.api.slack, method, params, **kw)

  async def whoami(self) -> None:
    info = await self.slack("auth.test")
    self.bot_user = info.get("user_id", "")
    self.bot_name = info.get("user", "")
    self.team_name = info.get("team", "")
    self.team_id = info.get("team_id", "")
    # Which Slack app the bot key belongs to, to compare with the socket's:
    # auth.test proves the key works, not whose app it is.
    bot = (await self.slack("bots.info", {"bot": info.get("bot_id", "")})).get("bot") or {}
    self.bot_app = str(bot.get("app_id") or "")

  async def greet_installer(self) -> None:
    """Say hello, in a direct message, to whoever added this Slack app to
    the workspace with Add to Slack: once per person, workspace and bot, so
    a reconnect or a renewed sign-in never greets twice, and a new app made
    with Create new app greets again. A pasted bot token names no one, so
    nobody is greeted then. A failed post is tried again next run unless
    Slack refused it outright."""
    who = self.api.installer
    if not who or not self.bot_user:
      return
    mark = f"{self.team_id}/{self.bot_user}/{who}"
    greeted = self.state.data.setdefault("greeted", [])
    if mark in greeted:
      return
    try:
      me = (await self.user(self.bot_user)).get("profile") or {}
    except Exception:  # noqa: BLE001 - the bot's username will do
      me = {}
    name = me.get("display_name") or me.get("real_name") or self.bot_name
    try:
      await self.slack("chat.postMessage", {"channel": who, "text": core.welcome_text(name)}, as_json=True)
      outcome = "greeted installer"
    except SlackError as exc:
      outcome = "greeting failed"
      self.state.log(user=who, where=who, outcome=outcome, detail=str(exc)[:200])
    else:
      self.state.log(user=who, where=who, outcome=outcome)
    greeted.append(mark)
    del greeted[:-20]
    self.state.save()

  async def user(self, uid: str) -> dict:
    hit = self._users.get(uid)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
      return hit[1]
    data = (await self.slack("users.info", {"user": uid})).get("user") or {}
    self._users[uid] = (time.time(), data)
    return data

  async def where(self, msg: core.Incoming) -> str:
    return await self.where_channel(msg.channel, msg.is_dm)

  async def where_channel(self, channel: str, is_dm: bool) -> str:
    if is_dm:
      return "a direct message to the Möbius bot"
    return f"#{(await self.channel_facts(channel))[0]}"

  async def channel_facts(self, channel: str) -> tuple[str, bool]:
    """A channel's name, and whether it is shared with another organisation
    (Slack Connect, or an invitation to share it waiting). A channel Slack
    can't describe counts as shared, so nothing learned there reaches Memory."""
    hit = self._channels.get(channel)
    if not hit or time.time() - hit[0] > CACHE_SECONDS:
      try:
        info = (await self.slack("conversations.info", {"channel": channel}))["channel"]
        name = info["name"]
        shared = bool(info.get("is_ext_shared") or info.get("is_pending_ext_shared"))
      except (SlackError, KeyError, TypeError):
        name, shared = channel, True
      hit = (time.time(), name, shared)
      self._channels[channel] = hit
    return hit[1], hit[2]

  async def internal(self, channel: str) -> bool:
    """Whether a channel is the workspace's own: not shared with another
    organisation, so what is learned there may reach the owner's Memory."""
    return not (await self.channel_facts(channel))[1]

  async def access(self) -> dict | None:
    """The owner's decisions, read fresh for every message so a change takes
    effect at once. None when they can't be read: then nobody gets in."""
    def read() -> dict | None:
      status, _, payload = self.api.request(
        "GET", f"/api/storage/apps/{self.api.app_id}/{ACCESS_FILE}")
      if status == 404:
        return {}  # the owner hasn't decided about anyone yet
      if status != 200:
        return None
      try:
        data = json.loads(payload)
      except ValueError:
        return None
      return data if isinstance(data, dict) else None
    return await asyncio.to_thread(read)

  async def integration_audiences(self):
    """Who may use each integration, read fresh for every Full message so a
    change takes effect at once: the saved file as parsed (core.audience_rule
    judges its shape), core.NEVER_SAVED when there is none, None when it can't
    be read: then no Full chat starts, so nothing kept is handed out."""
    def read():
      status, _, payload = self.api.request(
        "GET", f"/api/storage/apps/{self.api.app_id}/{core.INTEGRATIONS_FILE}")
      if status == 404:
        return core.NEVER_SAVED
      if status != 200:
        return None
      try:
        return json.loads(payload)
      except ValueError:
        return None
    return await asyncio.to_thread(read)

  async def record_request(self, user: dict, where: str, msg: core.Incoming) -> None:
    """Add or refresh this person's access request for the owner's window.

    Only this job writes the requests file; the window decides by writing the
    owner's access file, so the two never race. The owner hears about a new
    request once, and again only if it is still undecided a day later. The
    message gets a waiting reaction everyone can see, and its place is kept
    so the person can be told in that thread once the owner decides."""
    requests = self.state.data.setdefault("requests", {})
    who = core.person(user)
    now = int(time.time())
    entry = requests.get(who["id"]) or {"first_at": now, "count": 0, "notified_at": 0}
    if entry.get("resolved"):  # asked before, decided, and now neither again
      entry = {"first_at": now, "count": 0, "notified_at": 0}
    waiting = (entry.get("waiting") or []) + [
      {"channel": msg.channel, "ts": msg.ts, "thread_ts": msg.thread_ts, "dm": msg.is_dm}]
    entry.update(who, last_at=now, where=where, count=entry["count"] + 1,
                 waiting=waiting[-WAITING_KEEP:])
    requests[who["id"]] = entry
    notify = now - entry.get("notified_at", 0) > REQUEST_RENOTIFY_SECONDS
    if notify:
      entry["notified_at"] = now
    self.state.save()
    await self.react(True, msg.channel, msg.ts, WAITING_REACTION)
    await self.publish_requests()
    if notify:
      await asyncio.to_thread(self.api.request, "POST", "/api/notifications/send", {
        "title": "Slack access request",
        "body": f"{who['name']} asked to use the Möbius bot in {where}. Allow or block them in Slack Bridge.",
        "source_type": "app", "source_id": str(self.api.app_id),
        "target": f"/shell/?app={self.api.app_id}",
        "tag": f"slack-access.{who['id']}",
      })

  async def record_member(self, user: dict, where: str, via: str = "message", at: int = 0) -> None:
    """Note a workspace member who used the bot through workspace access, so
    the owner can see them and raise them to Full or block them. Quiet: no
    notification, since every member is let in at Limited. ``via`` is
    "button" when all they did was press an Approve or Decline button they
    may not press: the owner still sees them, so they can give them Full."""
    members = self.state.data.setdefault("members", {})
    who = core.person(user)
    now = at or int(time.time())
    entry = members.get(who["id"]) or {"first_at": now, "count": 0}
    entry.update(who, last_at=now, where=where, via=via, count=entry["count"] + 1)
    members[who["id"]] = entry
    self.state.save()
    await self.publish_requests()

  async def adopt_refused_pressers(self) -> None:
    """Once: list workspace members whose button press was refused before
    refused presses were recorded, so the owner can raise them to Full."""
    if self.state.data.get("refused_pressers_adopted"):
      return
    access = await self.access()
    if access is None:
      return  # try again next run
    members = self.state.data.get("members") or {}
    pressed = {}
    for entry in self.state.data.get("activity") or []:
      if entry.get("outcome") == "button refused" and entry.get("user") not in members:
        pressed.setdefault(entry["user"], entry)   # activity is newest first
    for uid, entry in pressed.items():
      try:
        user = await self.user(uid)
      except Exception:  # noqa: BLE001 - someone Slack can't find stays off the list
        continue
      if core.decide_access(user, access, requested=False, team=self.team_id).member:
        await self.record_member(user, entry.get("where") or "", via="button", at=entry.get("at") or 0)
    self.state.data["refused_pressers_adopted"] = True
    self.state.save()

  async def publish_requests(self) -> None:
    requests = self.state.data.get("requests") or {}
    members = self.state.data.get("members") or {}
    await asyncio.to_thread(
      self.api.request, "PUT", f"/api/storage/apps/{self.api.app_id}/{REQUESTS_FILE}",
      {"requests": [r for r in requests.values() if not r.get("resolved")],
       "members": list(members.values()),
       "updated_at": int(time.time())})

  async def settle_requests(self) -> None:
    """Pass on the owner's answer: an allowed person gets a direct message from
    the bot, a blocked one hears nothing; either way the waiting mark comes off."""
    requests = self.state.data.get("requests") or {}
    open_ids = [uid for uid, r in requests.items() if not r.get("resolved")]
    if not open_ids:
      return
    decisions = await self.access()
    if decisions is None:
      return
    allowed, blocked = core.allowed_ids(decisions), core.blocked_ids(decisions)
    # Members of this workspace are let in at Limited, so any of them still
    # waiting from before is let in and told so.
    allowed = allowed | {uid for uid in open_ids if uid not in blocked
                         and self.team_id and requests[uid].get("team_id") == self.team_id}
    changed = False
    for uid in open_ids:
      if uid not in allowed and uid not in blocked:
        continue
      entry = requests[uid]
      entry["resolved"] = "allowed" if uid in allowed else "blocked"
      changed = True
      self.state.save()  # never tell anyone twice, even if posting fails below
      waiting = entry.get("waiting") or []
      for place in waiting:
        await self.react(False, place["channel"], place["ts"], WAITING_REACTION)
      if entry["resolved"] == "allowed":  # a decline is not announced
        # A direct message from the bot, wherever they asked.
        notice = {"channel": uid, "text": core.ACCESS_GRANTED}
        try:
          await self.slack("chat.postMessage", notice, as_json=True)
        except SlackError as exc:
          self.state.log(user=uid, where=uid, outcome="access notice failed",
                         detail=str(exc)[:200])
      self.state.log(user=uid, name=entry.get("name"), where=entry.get("where"),
                     outcome=entry["resolved"])
    if changed:
      self.state.save()
      await self.publish_requests()

  async def post(self, channel: str, thread_ts: str, markdown: str, replace_ts: str = "",
                 *, invite_replies: bool = False) -> None:
    """Post an answer into the thread. With ``replace_ts`` its first message
    takes the place of that one (the answer's in-progress message).
    A scheduled post can invite replies to each new root Slack creates."""
    markdown = core.absolute_links(markdown, self.origin)
    for part in core.split_markdown(markdown) or ["(empty reply)"]:
      messages = core.message_blocks(part)
      if not any(b["type"] == "table" for blocks, _ in messages for b in blocks):
        messages = [([{"type": "markdown", "text": part}], "")]
      for blocks, source in messages:
        message = {
          "channel": channel, "text": core.fallback_text(source or part),
          "blocks": blocks, "unfurl_links": False,
        }
        if thread_ts:  # none for a scheduled post: it starts its own message
          message["thread_ts"] = thread_ts
        if replace_ts:
          ts, replace_ts = replace_ts, ""
          if await self.replace(ts, message, source):
            continue
        try:
          posted = await self.slack("chat.postMessage", message, as_json=True)
        except SlackError as exc:
          if not source or "ratelimited" in str(exc):
            raise
          # Slack refused a table block: that message as Markdown instead.
          self.state.log(where=channel, outcome="table post refused", detail=str(exc)[:200])
          message["blocks"] = [{"type": "markdown", "text": source}]
          posted = await self.slack("chat.postMessage", message, as_json=True)
        if invite_replies and not thread_ts and posted.get("ts") and self.team_id:
          # Slack can open a DM for a user ID and return its actual channel ID.
          self.state.invite_replies(self.team_id, posted.get("channel") or channel, posted["ts"])

  async def replace(self, ts: str, message: dict, source: str) -> bool:
    """Edit the in-progress message into ``message``. When Slack won't, the
    in-progress message is removed and the caller posts ``message`` anew."""
    update = {"channel": message["channel"], "ts": ts, "text": message["text"]}
    tries = [message["blocks"]] + ([[{"type": "markdown", "text": source}]] if source else [])
    for blocks in tries:
      try:
        await self.slack("chat.update", {**update, "blocks": blocks}, as_json=True)
        return True
      except SlackError as exc:
        self.state.log(where=message["channel"], outcome="stream update refused",
                       detail=str(exc)[:200])
        if "ratelimited" in str(exc):
          break
    try:
      await self.slack("chat.delete", {"channel": message["channel"], "ts": ts})
    except SlackError:
      pass  # the half-written message stays; the answer still follows it
    return False

  async def stream(self, thread: dict, chat: dict) -> None:
    """Show what the agent has written so far in the thread's in-progress
    message: posted when it first writes something, then edited as it goes."""
    live = thread.get("stream") or {}
    if live.get("off"):
      return
    text = core.live_text(chat, int(thread.get("since") or 0), set(thread.get("posted") or []))
    shown = core.absolute_links(core.stream_preview(text), self.origin)
    if not shown or shown == live.get("text"):
      return
    if live.get("ts") and time.time() - float(live.get("at") or 0) < STREAM_EVERY_SECONDS:
      return
    message = {"channel": thread["channel"], "text": core.fallback_text(text),
               "blocks": [{"type": "markdown", "text": shown}]}
    try:
      if live.get("ts"):
        await self.slack("chat.update", {**message, "ts": live["ts"]}, as_json=True)
      else:
        if thread.get("thread_ts"):
          message["thread_ts"] = thread["thread_ts"]
        sent = await self.slack("chat.postMessage", {**message, "unfurl_links": False}, as_json=True)
        live = {"ts": sent["ts"]}
    except SlackError as exc:
      if "ratelimited" not in str(exc):
        # Stop streaming this answer; it is still posted in full when done.
        live = {**live, "off": True}
        self.state.log(where=thread["channel"], chat_id=thread["chat_id"],
                       outcome="stream stopped", detail=str(exc)[:200])
      thread["stream"] = live
      self.state.save()
      return
    thread["stream"] = {**live, "text": shown, "at": time.time()}
    self.state.save()

  async def post_files(self, thread: dict, files) -> None:
    """Upload the files an answer delivered into its thread, after its text.

    Slack's upload is three steps: ask for a one-time address, send the
    bytes there, then share the uploaded files into the thread. Anything
    that can't be uploaded is said in the thread, never silently dropped."""
    chosen, problems = core.files_to_upload(files)
    shared = []
    for item in chosen:
      try:
        data = await asyncio.to_thread(self.api.generated_file, thread["chat_id"], item["name"])
        slot = await self.slack("files.getUploadURLExternal",
                                {"filename": item["name"], "length": len(data)})
        await asyncio.to_thread(self.api.upload_bytes, slot["upload_url"], data)
        shared.append({"id": slot["file_id"], "title": item["name"]})
      except SlackError as exc:
        if "missing_scope" in str(exc):
          problems = [core.FILES_SCOPE_MISSING]
          shared = []
          break
        problems.append(f"{item['name']} couldn't be uploaded ({str(exc)[:80]})")
      except Exception as exc:  # noqa: BLE001 - say so in the thread, keep running
        problems.append(f"{item['name']} couldn't be read from Möbius")
        self.state.log(where=thread["channel"], chat_id=thread["chat_id"],
                       outcome="file read failed", detail=f"{type(exc).__name__}: {str(exc)[:150]}")
    if shared:
      try:
        # Form-encoded, with files as a JSON string, as Slack documents it.
        await self.slack("files.completeUploadExternal", {
          "files": json.dumps(shared), "channel_id": thread["channel"],
          "thread_ts": thread["thread_ts"]})
        self.state.log(where=thread["channel"], chat_id=thread["chat_id"],
                       outcome=f"uploaded {len(shared)} file{'s' if len(shared) > 1 else ''}")
      except SlackError as exc:
        problems = [core.FILES_SCOPE_MISSING] if "missing_scope" in str(exc) else [
          f"Slack refused to share the files ({str(exc)[:80]})"]
    if problems:
      note = "_" + "; ".join(problems) + "._" + self.link_suffix(thread["chat_id"])
      try:
        await self.post(thread["channel"], thread["thread_ts"], note)
      except SlackError:
        pass

  def completion_posts(self, result: dict, threads: dict):
    for review in result["completions"]:
      thread = threads.get(review["chat_id"])
      if thread and not thread.get("watching"):
        verdict = REVIEW_VERDICTS[review["verdict"]]
        yield (review["key"], thread["channel"], thread["thread_ts"],
               f"**{verdict}** · [{review['pr']}]({review['url']})")
    for decision in result.get("lesson_decisions", []):
      if not self.team_id or decision["team"] != self.team_id:
        continue
      if "chat_id" in decision:
        thread = threads.get(decision["chat_id"])
        if not thread or thread.get("watching"):
          continue
      else:
        thread = decision
      yield (decision["key"], thread["channel"], thread["thread_ts"],
             LESSON_DECISION_MESSAGES[decision["status"]])

  async def thread_deleted(self, channel: str, thread_ts: str) -> bool:
    """Whether a thread's root message is gone. Slack doesn't refuse a reply
    to a deleted root; it posts the reply to the channel instead. Only a
    clear answer counts: if Slack won't say, the thread is assumed to be there."""
    try:
      got = await self.slack("conversations.replies",
                             {"channel": channel, "ts": thread_ts, "limit": 1})
    except SlackError as exc:
      if str(exc) == "ratelimited":
        raise
      return str(exc).endswith(("thread_not_found", "message_not_found"))
    root = next(iter(got.get("messages") or []), None)
    return bool(root) and (root.get("ts") != thread_ts or root.get("subtype") == "tombstone")

  async def deliver_review_completions(self) -> None:
    # The original chat may have gone idle hours ago. Its persisted thread
    # mapping, not a model-chosen channel or a guessed PR match, is the address.
    team_scope = f"slack:{self.team_id}:"
    threads = {t["chat_id"]: t for scope, t in self.state.threads.items()
               if not t.get("watching") and (not self.team_id or scope.startswith(team_scope))}
    receipts = self.state.data.setdefault("review_completion_receipts", [])
    chat_ids = list(threads)
    if not chat_ids and not receipts and not self.team_id:
      return
    for offset in range(0, max(1, len(chat_ids)), 100):
      acknowledged = receipts[:100]
      query = {"chat_ids": chat_ids[offset:offset + 100], "delivered": acknowledged}
      if self.team_id:
        query["team"] = self.team_id
      status, _, raw = await asyncio.to_thread(self.api.request, "POST", REVIEW_COMPLETIONS_PATH, query)
      if status in (403, 404):  # optional integration, not enabled on every instance
        self.review_bot = False
        return
      if status != 200:
        raise RuntimeError(f"Review Bot completion check returned HTTP {status}.")
      self.review_bot = True
      result = json.loads(raw)
      self.status["review_completions_checked_at"] = int(time.time())
      if self.team_id and "lesson_decisions" in result:
        self.status["review_lesson_decisions_checked_at"] = self.status["review_completions_checked_at"]
      if acknowledged:
        del receipts[:len(acknowledged)]
        self.state.save()
      for key, channel, thread_ts, message in self.completion_posts(result, threads):
        if key in receipts:
          continue
        try:
          if await self.thread_deleted(channel, thread_ts):
            # Slack turns a reply to a deleted root into a new channel
            # message, so a notice for a vanished thread is settled unsent.
            self.state.log(where=channel, outcome="review reply skipped",
                           detail="the Slack thread it belonged to was deleted")
          else:
            await self.post(channel, thread_ts, message)
        except SlackError as exc:
          self.state.log(outcome="review reply failed", detail=str(exc)[:200])
          self.state.save()
          if str(exc) == "ratelimited":
            return
          continue
        receipts.append(key)
        self.state.save()

  async def react(self, add: bool, channel: str, ts: str, name: str = "eyes") -> None:
    try:
      await self.slack("reactions.add" if add else "reactions.remove",
                       {"channel": channel, "timestamp": ts, "name": name})
    except SlackError:
      pass  # a reaction is a courtesy, never a reason to fail the turn

  def chat_link(self, chat_id: str) -> str:
    return f"{self.origin}/shell/?chat={chat_id}" if self.origin else ""

  async def create_chat(self, body: dict, wanted: dict | None) -> str:
    """Create a scoped chat without a turn, confined to ``wanted`` when given.

    A confined chat must have Möbius echo the confined access back before any
    turn goes to it: an older Möbius ignores the request, and a turn must
    never run in a chat the limit does not hold for. Such a Möbius is
    remembered for a few hours, so confined requests are refused without
    leaving an empty chat behind each time."""
    if wanted and "scope" not in wanted:
      return await self.create_chat_with_some_integrations(body, wanted)
    if wanted:
      if time.time() - float(self.state.data.get("confine_unavailable_at") or 0) < CONFINE_RETRY_SECONDS:
        raise LimitUnavailable()
      body = {**body, "agent_access": wanted}
    created = await asyncio.to_thread(self.api.json, "POST", "/api/app-chats", {
      k: v for k, v in body.items() if k not in ("content", "cid")})
    if wanted and created.get("agent_access") != wanted:
      self.state.data["confine_unavailable_at"] = int(time.time())
      self.state.save()
      if created.get("id"):  # never used: keep it out of the owner's chat list
        try:
          await asyncio.to_thread(self.api.json, "PATCH", f"/api/app-chats/{created['id']}",
                                  {"owner_visible": False})
        except Exception:  # noqa: BLE001 - tidying only
          pass
      raise LimitUnavailable()
    if wanted:
      self.state.data.pop("confine_unavailable_at", None)
    return created["id"]

  async def create_chat_with_some_integrations(self, body: dict, wanted: dict) -> str:
    """Create a Full chat that may use only the integrations ``wanted``
    names. Like confinement, Möbius must echo it back before any turn goes
    to the chat; a Möbius that refuses it or doesn't echo it can't keep the
    others from the person, so nothing is started."""
    try:
      created = await asyncio.to_thread(self.api.json, "POST", "/api/app-chats", {
        **{k: v for k, v in body.items() if k not in ("content", "cid")}, "agent_access": wanted})
    except RuntimeError as exc:
      if "-> 422" in str(exc):
        raise IntegrationsLimitUnavailable() from exc
      raise
    if created.get("agent_access") != wanted:
      if created.get("id"):  # never used: keep it out of the owner's chat list
        try:
          await asyncio.to_thread(self.api.json, "PATCH", f"/api/app-chats/{created['id']}",
                                  {"owner_visible": False})
        except Exception:  # noqa: BLE001 - tidying only
          pass
      raise IntegrationsLimitUnavailable()
    return created["id"]

  async def start_chat(self, body: dict, level: str, access: dict | None = None) -> dict:
    """Start a scoped chat and its first turn at this level, or with exactly
    ``access`` when given (a watched channel's web-only looks, a learning
    run)."""
    wanted = access or core.start_access(level, self.api.slug).get("agent_access")
    if wanted:
      await self.create_chat(body, wanted)
      body = {**body, "agent_access": wanted}
    return await asyncio.to_thread(self.api.json, "POST", "/api/app-chats/start", body)

  def _not_passed_on(self, msg: core.Incoming, where: str, name: str, why: str,
                     exc: Exception) -> str:
    """Log one file that won't reach the agent; returns how it is named to it."""
    reason = str(exc).removeprefix("files.info: ") or type(exc).__name__
    if reason == "missing_scope":
      reason = "the app needs the files:read scope"
    self.state.log(user=msg.user, where=where, outcome="file not passed on",
                   detail=f"{name}: {why}: {reason[:150]}")
    return f"{name} ({why}: {reason[:120]})"

  async def choose_files(self, msg: core.Incoming, where: str) -> tuple[list, list[str]]:
    """The images and documents a message carries that can be passed on, and every file
    that can't, named with why. Nothing is downloaded yet.

    A file Slack sent without details (Slack Connect's check_file_info) is
    looked up first, so the type and size limits apply to what it really is."""
    files, skipped = [], []
    for item in msg.files:
      if core.needs_lookup(item):
        try:
          info = await self.slack("files.info", {"file": item["id"]})
          item = core.file_entry(info.get("file")) or item
        except Exception as exc:  # noqa: BLE001 - one file's lookup never loses the message
          skipped.append(self._not_passed_on(msg, where, item["name"], "couldn't look it up", exc))
          continue
      files.append(item)
    chosen, refused = core.files_to_fetch(files)
    return chosen, skipped + refused

  async def attach(self, chat_id: str, chosen: list, msg: core.Incoming,
                   where: str) -> tuple[list, list[str]]:
    """Download each chosen file from Slack and save it into the chat, one
    at a time. Returns the message's attachments and, named with why, any
    file that didn't make it: one file failing never loses the message."""
    attachments, failed = [], []
    for item in chosen:
      try:
        path = core.slack_file_path(item["url"])
        if path is None:
          raise SlackError("Slack gave an unexpected file address")
        mime, data = await asyncio.to_thread(self.api.slack_file, path, item["mimetype"])
      except Exception as exc:  # noqa: BLE001 - e.g. a truncated transfer (IncompleteRead)
        failed.append(self._not_passed_on(msg, where, item["name"], "couldn't download it", exc))
        continue
      try:
        saved = await asyncio.to_thread(
          self.api.upload_to_chat, chat_id, {"name": item["name"], "mime_type": mime, "data": data})
      except Exception as exc:  # noqa: BLE001 - the text still goes, the file is named
        self._not_passed_on(msg, where, item["name"], "upload", exc)
        failed.append(f"{item['name']} (Möbius couldn't save it)")
        continue
      attachments.append({"name": saved["name"], "size": saved.get("size", 0),
                          "mime_type": saved.get("mime_type", "")})
    return attachments, failed

  # Events ---------------------------------------------------------------------

  async def channel_replies_require_mention(self) -> bool:
    try:
      settings = await asyncio.to_thread(
        self.api.json, "GET", f"/api/storage/apps/{self.api.app_id}/{THREAD_REPLIES_OWNER_FILE}")
      return not isinstance(settings, dict) or settings.get("require_mention") is not False
    except (OSError, RuntimeError, ValueError):
      return True  # missing/unavailable settings must not start unsolicited replies

  async def on_event(self, payload: dict) -> None:
    msg = core.parse_event(payload, self.bot_user)
    if msg is None:
      return
    if self.state.seen(f"{msg.channel}:{msg.ts}"):
      return  # Slack retried, or delivered the same message twice
    if not msg.mentioned and self.state.thread_is_quiet(msg.channel, msg.thread_ts):
      return
    known = core.thread_is_known(self.state.threads, msg.scope) or msg.scope in self.state.data["offered"]
    if not core.wants_turn(msg, known):
      if not msg.is_dm and msg.thread_ts != msg.ts and msg.channel in self.watched():
        await self.collect(msg)  # a thread reply: history reading only sees top-level messages
      return
    require_mention = (
      not msg.is_dm and not msg.mentioned and await self.channel_replies_require_mention()
    )
    if require_mention and not self.state.thread_replies_enabled(msg.channel, msg.thread_ts):
      return
    user = await self.user(msg.user)
    policy = await self.policy(msg.user, user)
    access, decisions = policy.access, policy.decisions
    if policy.problem == "reset":
      self.state.log(user=msg.user, name=core.display_name(user), where=await self.where(msg),
                     outcome="refused", detail=RESETTING)
      self.state.save()
      return
    if access.member:
      await self.record_member(user, await self.where(msg))
    if not access.allowed:
      where = await self.where(msg)
      if access.request:
        await self.record_request(user, where, msg)
      self.state.log(user=msg.user, name=core.display_name(user), where=where,
                     outcome="refused", detail=access.reason or "bot or deactivated user")
      self.state.save()
      if access.reason == CHECK_FAILED and (msg.mentioned or not self.state.thread_is_quiet(
        msg.channel, msg.thread_ts,
      )):  # a fault, not a decision: say so unless the thread is quiet
        await self.post(msg.channel, msg.thread_ts, CHECK_FAILED)
      return
    # The routing decision and forwarding are ordered against quiet/resume,
    # even when different senders get different chats for this thread.
    route_lock = self.locks.setdefault(f"route:{msg.channel}:{msg.thread_ts}", asyncio.Lock())
    async with route_lock:
      command = core.thread_command(msg, self.bot_user)
      if command:
        policy = await self.policy(msg.user, user)
        if policy.access.allowed and not policy.problem:
          await self.set_thread_quiet(msg.channel, msg.thread_ts, command == "quiet")
      elif msg.mentioned or (
        not self.state.thread_is_quiet(msg.channel, msg.thread_ts)
        and (not require_mention or self.state.thread_replies_enabled(msg.channel, msg.thread_ts))
      ):
        await self.route(msg, user, policy)

  async def set_thread_quiet(self, channel: str, thread_ts: str, quiet: bool) -> None:
    self.state.set_thread_quiet(channel, thread_ts, quiet)
    if not quiet:
      return
    watch = self.state.data["watch"].get(channel)
    if watch:
      watch["buffer"] = [m for m in watch.get("buffer", [])
                         if (m.get("thread_ts") or m["ts"]) != thread_ts]
    # Stop delivering replies already owed before the quiet command. Their
    # Möbius chats still exist; an explicit new Slack request can reuse them.
    scopes = [key for key, thread in self.state.threads.items()
              if thread["channel"] == channel and thread["thread_ts"] == thread_ts and thread.get("watching")]
    watchers = []
    for key in scopes:
      thread = self.state.threads[key]
      thread.update(watching=False, directed_reply=False)
      if watcher := self.watchers.get(key):
        watcher.cancel()
        watchers.append(watcher)
    self.state.save()
    if watchers:
      await asyncio.gather(*watchers, return_exceptions=True)
    for key in scopes:
      await self.finish(key, "")

  async def route(self, msg: core.Incoming, user: dict, policy: Policy) -> None:
    # The chat (and so its level and integrations) is chosen from one current
    # decision; forward makes that decision again just before it sends, and a
    # change while it waited decides again here.
    for _ in range(AUDIENCE_TRIES):
      refused = ("" if policy.access.allowed and not policy.problem
                 else RESETTING if policy.problem == "reset"
                 else "couldn't read who may use integrations" if policy.problem == "audience"
                 else policy.access.reason or "no longer allowed")
      if refused:  # a fault or a change, not a new decision: never hand out what may be kept
        self.state.log(user=msg.user, name=core.display_name(user), where=await self.where(msg),
                       outcome="refused", detail=refused)
        self.state.save()
        if policy.problem != "reset" and (policy.problem or policy.access.reason == CHECK_FAILED):
          await self.post(msg.channel, msg.thread_ts, CHECK_FAILED)
        return
      key = core.known_thread_key(self.state.threads, msg.scope, policy.access.level, policy.withheld)
      lock = self.locks.setdefault(key, asyncio.Lock())
      try:
        async with lock:
          await self.forward(msg, user, policy.access.level, policy.decisions, policy.withheld)
        return
      except AudienceChanged:
        policy = await self.policy(msg.user, user)
    self.state.log(user=msg.user, name=core.display_name(user), where=await self.where(msg),
                   outcome="refused", detail="access or who may use integrations kept changing")
    self.state.save()
    await self.post(msg.channel, msg.thread_ts, CHECK_FAILED)

  async def policy(self, uid: str, user: dict) -> Policy:
    """The current decision for this Slack user, read fresh: a deleted Slack
    app's reset under way first (nothing is sent until it is done, so a
    half-cleared Team list or audience never decides), then the Team page's
    access, then at Full who may use each integration. Every path that
    admits someone (a message, a schedule edit) goes through here."""
    if await self.reset_pending():
      return Policy(core.Access(False, CHECK_FAILED), None, problem="reset")
    decisions = await self.access()
    if decisions is None:
      return Policy(core.Access(False, CHECK_FAILED), None)
    asked = (self.state.data.get("requests") or {}).get(uid) or {}
    pending = bool(asked) and not asked.get("resolved")
    access = core.decide_access(user, decisions, requested=pending, team=self.team_id)
    if not access.allowed or access.level != core.FULL:
      return Policy(access, decisions)
    audiences = await self.integration_audiences()
    if audiences is None:
      return Policy(access, decisions, problem="audience")
    return Policy(access, decisions, core.withheld_integrations(audiences, uid))

  async def reset_pending(self) -> bool:
    """Whether TEAM_RESET_FILE names a reset the job hasn't finished (no
    done_at). The window writes it before clearing the Team list or the
    audiences, so dispatch is closed through the whole change. Unreadable
    counts as pending."""
    def read() -> bool:
      status, _, payload = self.api.request("GET", f"/api/storage/apps/{self.api.app_id}/{TEAM_RESET_FILE}")
      if status == 404:
        return False
      if status != 200:
        return True
      try:
        reset = json.loads(payload)
      except ValueError:
        return True
      return isinstance(reset, dict) and bool(reset.get("at")) and not reset.get("done_at")
    return await asyncio.to_thread(read)

  async def forward(self, msg: core.Incoming, user: dict, level: str,
                    decisions: dict | None = None, withheld=()) -> None:
    key = core.known_thread_key(self.state.threads, msg.scope, level, withheld)
    names = {}
    for uid in {m for m in core._MENTION.findall(msg.text) if m != self.bot_user}:
      try:
        names[uid] = core.display_name(await self.user(uid))
      except SlackError:
        pass
    text = core.clean_text(msg.text, self.bot_user, names)
    lesson = core.review_lesson(text)
    if lesson is not None and await self.propose_review_lesson(msg, lesson, key):
      return
    where = await self.where(msg)
    await self.react(True, msg.channel, msg.ts)
    thread = self.state.threads.get(key)
    # A new chat learns who it is with from its standing instructions; after
    # that, only someone other than the last person to write is named.
    newcomer = thread is not None and (thread.get("asker") or {}).get("id") != msg.user
    content = core.agent_message(text, core.sender(user, msg.user) if newcomer else "")
    background = await self.background(msg, where, decisions) if thread is None else ""

    def compose(problems: list[str]) -> str:
      # The sender's words, then what came attached, then the channel context.
      return (content + core.file_note(problems)
              + (f"\n\n{background}" if background else ""))

    async def still_chosen() -> None:
      # Lookups and attachments may have taken a while: a turn goes only
      # under the access and integrations its person has at the moment it is sent.
      now = await self.policy(msg.user, user)
      if (now.problem or not now.access.allowed or now.access.level != level
          or now.withheld != tuple(withheld)):
        raise AudienceChanged()

    async def send(chat_id: str) -> None:
      attachments, failed = await self.attach(chat_id, chosen, msg, where)
      await still_chosen()
      payload = {"content": compose(skipped + failed), "cid": cid}
      if attachments:
        payload["attachments"] = attachments
      await asyncio.to_thread(self.api.json, "POST", f"/api/chats/{chat_id}/messages", payload)

    since = int(time.time() * 1000) - 1000
    cid = str(uuid.uuid4())
    try:
      chosen, skipped = await self.choose_files(msg, where) if msg.files else ([], [])
      if thread is None:
        label = f"{where} · {core.display_name(user)}"[:120]
        title = (f"Slack: {text}" if text else core.untitled(chosen))[:80]
        body = {
          "scope": key, "scope_label": label, "title": title,
          "system_prompt": core.conversation_prompt(
            self.api.app_id, level, who=core.sender(user, msg.user), where=where,
            notes=[] if msg.is_dm else core.notes_for(self.notes(msg.channel), level),
            shared=core.shared_skills_for(await self.shared_skills(), level),
            personal=core.personal_for(self.personal(msg.user), level, msg.is_dm),
            slug=self.api.slug, withheld=withheld),
          "owner_visible": await self.shown_in_chat_list("slack"),
        }
        await still_chosen()
        if chosen:
          # Files need the chat to exist first, so it is created empty and
          # its first turn sent as an ordinary message carrying them. The
          # thread is kept from here, so a retry reuses the chat. Creating
          # it also settles confinement, so nothing is downloaded for a
          # turn that can't run.
          chat_id = await self.create_chat(
            body, core.start_access(level, self.api.slug, withheld).get("agent_access"))
        else:
          started = await self.start_chat({**body, "content": compose(skipped), "cid": cid}, level,
                                          core.start_access(level, self.api.slug, withheld).get("agent_access"))
          chat_id = started.get("chat_id")
          if not chat_id:
            raise RuntimeError(f"no chat started: {started}")
        # The starter's personal skills are in its instructions, so only
        # they can be saved to or dropped from; "people" is everyone who has
        # written to this chat, which decides whether that's still safe.
        thread = {"chat_id": chat_id, "channel": msg.channel, "dm": msg.is_dm,
                  "thread_ts": msg.thread_ts, "posted": [], "level": level, "withheld": list(withheld),
                  "starter": {"id": msg.user, "name": core.display_name(user)}, "people": [msg.user]}
        self.state.threads[key] = thread
        if chosen:
          await send(chat_id)
      else:
        await send(thread["chat_id"])
    except AudienceChanged:
      await self.react(False, msg.channel, msg.ts)
      raise
    except Exception as exc:  # noqa: BLE001 - tell the sender, keep running
      await self.react(False, msg.channel, msg.ts)
      unenforced = isinstance(exc, LimitUnavailable)
      kept = isinstance(exc, IntegrationsLimitUnavailable)
      self.state.log(user=msg.user, where=where, outcome="failed",
                     detail="limited access not enforced by this Möbius" if unenforced
                     else "integration choices not enforced by this Möbius" if kept
                     else str(exc)[:200])
      self.state.save()
      await self.post(msg.channel, msg.thread_ts, LIMIT_UNAVAILABLE if unenforced else
                      INTEGRATIONS_LIMIT_UNAVAILABLE if kept else
                      "Möbius couldn't take this request right now. Please try again shortly.")
      return
    thread.setdefault("pending", []).append({
      "ts": msg.ts, "cid": cid, "user": msg.user, "name": core.display_name(user),
    })
    if "people" in thread and msg.user not in thread["people"]:
      thread["people"].append(msg.user)
    # Who asked last and where: a schedule set up in this turn posts there.
    thread["where"] = where
    thread["asker"] = {"id": msg.user, "name": core.display_name(user)}
    if not thread.get("watching"):
      thread["since"] = since  # a follow-up joins the answer already owed
      thread["watch_started"] = time.time()
    thread["watching"] = True
    thread["directed_reply"] = msg.mentioned and self.state.thread_is_quiet(msg.channel, msg.thread_ts)
    self.state.log(user=msg.user, name=core.display_name(user), where=where,
                   chat_id=thread["chat_id"], outcome="sent", level=level)
    self.state.save()
    self.watch(key)

  async def propose_review_lesson(self, msg: core.Incoming, lesson: str, key: str) -> bool:
    if not lesson:
      answer = "Write your suggestion after **teach Review Bot:** and I’ll save it for approval."
    elif len(lesson) > 2000:
      answer = "Keep a suggestion under 2,000 characters and send it again."
    else:
      thread = self.state.threads.get(key) or {}
      try:
        status, _, payload = await asyncio.to_thread(
          self.api.request, "POST", REVIEW_LESSON_PATH,
          {"text": lesson, "team": msg.team, "channel": msg.channel, "ts": msg.ts,
           "thread_ts": msg.thread_ts, "user": msg.user, "chat_id": thread.get("chat_id")},
        )
        if status in (403, 404):  # optional integration; use normal chat when absent
          return False
        if status != 200:
          raise RuntimeError(f"Review Bot lesson submission returned HTTP {status}.")
        answer = ("Suggestion saved. It’s waiting for approval in Review Bot."
                  if json.loads(payload)["status"] == "pending"
                  else "Review Bot already received this suggestion.")
      except (OSError, RuntimeError, ValueError, KeyError) as exc:
        self.state.log(outcome="review suggestion failed", detail=str(exc)[:200])
        answer = "I couldn’t confirm that Review Bot saved the suggestion. Check its approval queue before resending."
    self.state.save()
    await self.post(msg.channel, msg.thread_ts, answer)
    return True

  # Replies ----------------------------------------------------------------------

  def watch(self, scope: str) -> None:
    task = self.watchers.get(scope)
    if task and not task.done():
      return
    self.watchers[scope] = asyncio.create_task(self.follow(scope))

  async def follow(self, scope: str) -> None:
    """Post the chat's answers into the thread until it is idle and answered."""
    thread = self.state.threads[scope]
    chat_id = thread["chat_id"]
    # Saved with the thread, so the job restarting every RUN_SECONDS
    # doesn't restart the GIVE_UP_SECONDS clock.
    if "watch_started" not in thread:  # saved before 0.5.1
      thread["watch_started"] = time.time()
      self.state.save()
    started = float(thread["watch_started"])
    last_busy = time.time()
    failures = 0
    running = False
    while time.time() - started < GIVE_UP_SECONDS:
      # Read more often while the agent is writing, so the thread streams.
      await asyncio.sleep(min(POLL_SECONDS, STREAM_POLL_SECONDS) if running else POLL_SECONDS)
      if not thread.get("directed_reply") and self.state.thread_is_quiet(thread["channel"], thread["thread_ts"]):
        await self.finish(scope, "")
        return
      try:
        chat = await asyncio.to_thread(self.api.read_chat, chat_id)
        running = bool(chat.get("running"))
        failures = 0
      except Exception as exc:  # noqa: BLE001 - transient unless it persists
        failures += 1
        if failures == READ_FAILURES_BEFORE_GIVING_UP:
          self.state.log(where=thread["channel"], chat_id=chat_id, outcome="read failed",
                         detail=f"{type(exc).__name__}: {str(exc)[:200]}")
          await self.finish(scope, "Möbius is working on this, but the bridge can't read "
                            "the answer back." + self.link_suffix(chat_id))
          return
        continue
      idle = core.chat_is_idle(chat)
      waiting_for_approval = any(
        r.get("kind") == "approval" and not r.get("muted")
        for r in chat.get("owner_requests") or []
      )
      owner_pending = waiting_for_approval or chat.get("pending_question_id")
      if not idle or owner_pending:
        last_busy = time.time()  # working, or waiting on the owner's card
      hold = None
      try:
        hold = core.owner_hold(chat)
        await self.tell_owner_hold(thread, chat, hold)
      except Exception as exc:  # noqa: BLE001 - a best-effort notice must not cost the reply
        self.state.log(where=thread["channel"], chat_id=chat_id, outcome="approval notice failed",
                       detail=type(exc).__name__)
      if hold or not idle:
        # In a quiet thread, even a directed @mention gets only a final
        # answer: streaming could expose an older turn the mention queued behind.
        if running and not self.state.thread_is_quiet(thread["channel"], thread["thread_ts"]):
          await self.stream(thread, chat)
        continue
      posted = set(thread.get("posted") or [])
      reply = core.finished_reply(chat, int(thread.get("since") or 0), posted)
      if reply is None:
        if time.time() - last_busy > NO_ANSWER_SECONDS:
          await self.finish(scope, "Möbius finished without a written answer."
                            + self.link_suffix(chat_id))
          return
        continue
      text = await self.apply_schedule_blocks(thread, reply.text, request_cid=reply.request_cid)
      text = await self.apply_memory_blocks(thread, text)
      text, asked = await self.apply_ask_blocks(thread, text)
      text, suggested = self.apply_suggest_blocks(scope, thread, text)
      cards = [(core.APPROVAL, item) for item in asked] + [(core.SUGGESTION, item) for item in suggested]
      if waiting_for_approval:
        text += ("\n\n_Waiting for the Möbius owner to approve this in Möbius._"
                 + self.approval_link_suffix(chat_id))
      if reply.asks_owner or chat.get("pending_question_id"):
        text += ("\n\n_Waiting for the Möbius owner to answer a question in Möbius._"
                 + self.link_suffix(chat_id))
      if not text and not cards and not reply.files and reply.failed:
        text = "Möbius couldn't finish this request." + self.link_suffix(chat_id)
      thread["posted"] = (list(posted) + [reply.message_id])[-50:]
      if reply.asks_owner or owner_pending:
        thread["owner_wait"] = True  # this answer's time is the owner's, not the bot's
        live = thread.pop("stream", None) or {}
        await self.post(thread["channel"], thread["thread_ts"], text.strip(),
                        replace_ts=live.get("ts", ""))
        if reply.files:
          await self.post_files(thread, reply.files)
        await self.post_cards(thread, cards)
        thread["since"] = int(time.time() * 1000) - 1000
        self.state.save()
        continue  # the owner's answer starts another turn; keep following it
      await self.finish(scope, text, reply.files, cards,
                        answered_by=((chat.get("effective_agent_settings") or {}).get("model") or "")
                        if (text or cards or reply.files) and not reply.failed else None)
      return
    await self.finish(scope, "Stopped waiting for Möbius to answer." + self.link_suffix(chat_id))

  def link_suffix(self, chat_id: str) -> str:
    link = self.chat_link(chat_id)
    return f" [Open in Möbius]({link})" if link else ""

  def approval_link_suffix(self, chat_id: str) -> str:
    link = self.chat_link(chat_id)
    return f"\n\n[Open approval in Möbius]({link})" if link else ""

  async def finish(self, scope: str, text: str, files=(), cards=(), *,
                   answered_by: str | None = None) -> None:
    """Post the last of the thread's answer and stop following it.
    ``answered_by`` (the model, or "" when unknown) marks a written answer,
    which the Usage page times; every finish queues the chat's runs for
    their tokens and cost, answered or not."""
    thread = self.state.threads[scope]
    if answered_by is not None:
      started = thread.get("watch_started")
      self.state.tally_reply(None if thread.get("owner_wait") or not started
                             else time.time() - float(started), answered_by)
    thread.pop("owner_wait", None)
    self.note_spend(thread["chat_id"], "requests", scope)
    live_ts = (thread.pop("stream", None) or {}).get("ts", "")
    if text:
      try:
        await self.post(thread["channel"], thread["thread_ts"], text, replace_ts=live_ts)
      except SlackError as exc:
        self.state.log(where=thread["channel"], outcome="reply failed", detail=str(exc)[:200])
    elif live_ts:  # nothing written to keep: the in-progress message goes
      try:
        await self.slack("chat.delete", {"channel": thread["channel"], "ts": live_ts})
      except SlackError:
        pass
    if files:
      await self.post_files(thread, files)
    if cards:
      await self.post_cards(thread, cards)
    for item in thread.get("pending") or []:
      await self.react(False, thread["channel"], item["ts"])
    thread["pending"] = []
    thread["watching"] = False
    thread.pop("directed_reply", None)
    self.state.save()

  def resume(self) -> None:
    for scope, thread in self.state.threads.items():
      if thread.get("watching"):
        self.watch(scope)

  # Tokens and cost ----------------------------------------------------------------

  def note_spend(self, chat_id: str | None, kind: str, scope: str | None = None) -> None:
    """Queue a chat whose turn just ended, so settle_spend counts its runs'
    tokens and cost for the Usage page (saved with the caller's save).
    ``scope`` names the Slack thread a request chat answers: a follow-up
    there revisits the same chat, so how far its runs are counted is kept
    on the thread and picked up here. Every other chat runs once and is
    forgotten once settled."""
    if chat_id:
      item = self.state.data["spend_due"].setdefault(chat_id, {})  # a re-queued chat keeps its mark
      item.update(kind=kind, at=time.time())
      thread = self.state.threads.get(scope or "")
      if thread is not None and thread.get("chat_id") == chat_id:
        item["scope"] = scope
        item.setdefault("spend_runs", int(thread.get("spend_runs") or 0))

  async def settle_spend(self) -> None:
    """Count the tokens and cost of every finished run of the queued chats,
    each run once. A chat's runs come one after another, so how far they are
    counted is one number on its queued entry, written back to its thread
    while the thread still uses that chat. A run still reporting keeps its
    chat queued for up to SPEND_SETTLE_SECONDS. When every read is refused,
    this Möbius doesn't show apps their chats' usage: the page says so, and
    nothing is counted until it does."""
    due = self.state.data["spend_due"]
    if not due:
      return
    usage = self.state.data["usage"]
    refused, read_any = [], False
    for chat_id, item in list(due.items()):
      expired = time.time() - float(item.get("at") or 0) > SPEND_SETTLE_SECONDS
      try:
        report = await asyncio.to_thread(self.api.chat_usage, chat_id)
      except Exception:  # noqa: BLE001 - transient; try again next minute
        if expired:
          due.pop(chat_id)
        continue
      if report is None:
        refused.append(chat_id)
        if expired:
          due.pop(chat_id)
        continue
      read_any = True
      usage.pop("spend_unavailable", None)
      usage.setdefault("spend_since", int(time.time()))
      runs = report.get("runs") or []
      counted = int(item.get("spend_runs") or 0)
      while counted < len(runs):
        run = runs[counted]
        ended = run_ended_at(run)
        if ended is None:
          break  # still reporting; the runs after it wait for it
        self.state.tally_spend(ended, item.get("kind") or "requests",
                               int(run.get("input_tokens") or 0), int(run.get("output_tokens") or 0),
                               float(run["cost_usd"]) if run.get("cost_usd") is not None else None)
        counted += 1
      item["spend_runs"] = counted
      thread = self.state.threads.get(item.get("scope") or "")
      if thread is not None and thread.get("chat_id") == chat_id:  # not once it moved on to a new chat
        thread["spend_runs"] = counted
      if counted >= len(runs) or expired:
        due.pop(chat_id)
    if refused and not read_any:
      usage["spend_unavailable"] = True
      for chat_id in refused:
        due.pop(chat_id, None)
    self.state.save()

  # Scheduled posts -----------------------------------------------------------------

  @property
  def schedules(self) -> list:
    return self.state.data["schedules"]

  def schedule_run(self, sid: str) -> dict:
    return self.state.data["schedule_runs"].setdefault(sid, {})

  async def schedule_editor(self, thread: dict, request_cid: str) -> core.ScheduleEditor | None:
    """Bind the edit to an actual Slack sender, never to the last person in a
    shared thread or to the approver of a different action."""
    request = next((p for p in thread.get("pending") or [] if request_cid
                    and p.get("cid") == request_cid), None)
    if thread.get("approval") or not request or not request.get("user"):
      return None
    uid = request["user"]
    # Möbius splits a turn when someone writes mid-answer, so the answer is
    # credited to whoever spoke last. Edit only when one person asked it all.
    if any(p.get("user") != uid for p in thread.get("pending") or []):
      return None
    policy = await self.policy(uid, await self.user(uid))
    if not policy.access.allowed or policy.problem:
      return None
    choices = await self.owner_schedule_choices()
    if choices is None:
      return None
    level = core.FULL if policy.access.level == thread.get("level") == core.FULL else core.LIMITED
    return core.ScheduleEditor(uid, level, choices, request["name"])

  async def apply_schedule_blocks(self, thread: dict, text: str, *, request_cid: str = "") -> str:
    """Carry out the schedule blocks in an answer before it reaches Slack."""
    if "mobius-schedule" not in text:
      return text
    asker = thread.get("asker") or {}
    where = thread.get("where")
    if not where:  # a thread from before 0.4 never saved its place
      channel = thread["channel"]
      where = await self.where(core.Incoming(
        team="", channel=channel, channel_type="im" if channel.startswith("D") else "channel",
        user="", text="", ts="", thread_ts="", mentioned=False))
    origin = core.ScheduleOrigin(
      channel=thread["channel"], where=where,
      user=asker.get("id") or "", user_name=asker.get("name") or "someone in Slack",
      level=core.LIMITED if thread.get("approval") else thread.get("level") or core.FULL)
    targets = {raw: await self.schedule_target(raw, origin.user)
               for raw in core.requested_channels(text)}
    people = {raw: await self.schedule_person(raw, origin) for raw in core.requested_people(text)}
    editor = None
    if core.requested_schedule_edit(text):
      try:
        editor = await self.schedule_editor(thread, request_cid)
      except (SlackError, OSError):
        pass  # An unverifiable sender or owner decision cannot authorize an edit.
    edit_targets, edit_people = {}, {}
    if editor is not None:
      # Moving a schedule is checked for the person who asked for the edit.
      as_editor = core.ScheduleOrigin(channel=origin.channel, where=origin.where,
                                      user=editor.user, user_name=editor.name, level=editor.level)
      edit_targets = {raw: await self.schedule_target(raw, editor.user)
                      for raw in core.requested_channels(text, "edit")}
      edit_people = {raw: await self.schedule_person(raw, as_editor)
                     for raw in core.requested_people(text, "edit")}
    text, schedules, changes = core.apply_schedule_blocks(
      text, origin, self.schedules, lambda: uuid.uuid4().hex[:8], int(time.time() * 1000),
      targets, people, editor=editor, edit_targets=edit_targets, edit_people=edit_people)
    if not changes:
      return text
    self.state.data["schedules"] = schedules
    for change in changes:
      item = change.schedule
      if change.kind == "removed":
        self.state.data["schedule_runs"].pop(item["id"], None)
        self.stop_schedule_task(item["id"])
      actor = editor.name if change.kind == "edited" else origin.user_name
      self.state.log(name=actor, where=origin.where, outcome=f"schedule {change.kind}",
                     detail=f"{item['title']}: {core.describe_when(item)}")
    self.state.save()
    await self.publish_schedules()
    for change in changes:
      item = change.schedule
      verb = {"added": "scheduled", "edited": "edited", "removed": "stopped"}[change.kind]
      actor = editor.name if change.kind == "edited" else origin.user_name
      body = f"{actor} {verb} “{item['title']}” in {item.get('where')}"
      if change.moved_from:
        body += f" (moved from {change.moved_from})"
      if change.kind == "added" and change.elsewhere:
        body += f" (from {item.get('asked_where')})"
      body += f": {core.describe_when(item)}." if change.kind == "added" else "."
      if change.kind == "added":
        body += " It runs with web access only; give it full access in Slack Bridge if it needs more."
      await asyncio.to_thread(self.api.request, "POST", "/api/notifications/send", {
        "title": "Slack schedule " + change.kind, "body": body[:900],
        "source_type": "app", "source_id": str(self.api.app_id),
        "target": f"/shell/?app={self.api.app_id}", "tag": f"slack-schedule.{item['id']}",
      })
    return text

  async def bot_channels(self) -> dict:
    """Channels the bot is in, id -> name (public and private)."""
    found, cursor = {}, ""
    for _ in range(20):
      params = {"types": "public_channel,private_channel", "exclude_archived": "true",
                "limit": "200"}
      if cursor:
        params["cursor"] = cursor
      data = await self.slack("users.conversations", params)
      for ch in data.get("channels") or []:
        found[ch.get("id")] = ch.get("name") or ch.get("id")
      cursor = (data.get("response_metadata") or {}).get("next_cursor") or ""
      if not cursor:
        break
    return found

  async def is_member(self, channel: str, user: str) -> bool:
    cursor = ""
    for _ in range(50):
      params = {"channel": channel, "limit": "1000"}
      if cursor:
        params["cursor"] = cursor
      data = await self.slack("conversations.members", params)
      if user in (data.get("members") or []):
        return True
      cursor = (data.get("response_metadata") or {}).get("next_cursor") or ""
      if not cursor:
        return False
    return False

  async def schedule_target(self, raw: str, user: str):
    """The channel a schedule block names, checked with Slack: a ScheduleTarget
    when the bot is in it and ``user`` is a member, else the reason it isn't."""
    ref = core.channel_ref(raw)
    if ref is None:
      return f"{raw} isn't a Slack channel; name it like #dev-team"
    if not user:
      return "the bridge couldn't tell who asked"
    try:
      channels = await self.bot_channels()
      kind, value = ref
      if kind == "id":
        channel = value if value in channels else ""
      else:
        channel = next((cid for cid, name in channels.items() if name.lower() == value), "")
      if not channel:
        return (f"the Möbius bot isn't in {raw}; invite it there first "
                "(it can only post in channels it's in)")
      if not await self.is_member(channel, user):
        return f"you're not a member of #{channels[channel]}, so you can't schedule posts there"
    except SlackError as exc:
      self.state.log(outcome="schedule channel check failed", detail=str(exc)[:200])
      return f"Slack couldn't confirm {raw} right now; try again shortly"
    return core.ScheduleTarget(channel=channel, where=f"#{channels[channel]}")

  async def schedule_person(self, raw: str, origin: core.ScheduleOrigin | None = None):
    """The person a schedule block sends direct messages to, checked with
    Slack: a ScheduleTarget when exactly one person matches and they may use
    the bot, else the reason it can't go to them. Someone without full access
    may only send to themselves, so for them only their own name is looked
    up: the reply never lists, or says anything about, anyone else."""
    ref = core.person_ref(raw)
    if ref is None:
      return f"{raw} isn't a Slack person; name them like @Ben"
    own_only = origin is not None and origin.level != core.FULL
    try:
      kind, value = ref
      if own_only:
        me = await self.user(origin.user) if origin.user else {}
        mine = value == origin.user if kind == "id" else bool(core.people_named([me], value))
        if not origin.user or not mine:
          return "only someone with full access can send direct messages to other people"
        found = [me]
      elif kind == "id":
        found = [await self.user(value)]
      else:
        found = core.people_named(await self.workspace_people(), value)
      decisions = await self.access()
    except SlackError as exc:
      self.state.log(outcome="schedule person check failed", detail=str(exc)[:200])
      return f"Slack couldn't confirm who {raw} is right now; try again shortly"
    if decisions is None:
      return "Möbius couldn't check who may use the bot right now; try again shortly"
    if not found or not found[0].get("id"):
      return f"nobody in this Slack workspace is called {raw}"
    if len(found) > 1:
      names = ", ".join(core.person(u)["name"] for u in found[:5])
      return f"more than one person matches {raw} ({names}); use their full name"
    user = found[0]
    if not core.decide_access(user, decisions, False, team=self.team_id).allowed:
      return f"{core.person(user)['name']} can't use the Möbius bot, so it can't message them"
    who = core.person(user)
    return core.ScheduleTarget(channel=who["id"], where=f"a direct message to {who['name']}",
                               to={"id": who["id"], "name": who["name"]})

  async def workspace_people(self) -> list:
    """Everyone in the bot's Slack workspace, kept for a while."""
    if self._people and time.time() - self._people[0] < CACHE_SECONDS:
      return self._people[1]
    found, cursor = [], ""
    for _ in range(50):
      params = {"limit": "200"}
      if cursor:
        params["cursor"] = cursor
      data = await self.slack("users.list", params)
      found.extend(data.get("members") or [])
      cursor = (data.get("response_metadata") or {}).get("next_cursor") or ""
      if not cursor:
        break
    self._people = (time.time(), found)
    return found

  async def publish_schedules(self) -> None:
    """The window's copy: every schedule with how its last run went."""
    runs = self.state.data["schedule_runs"]
    listed = []
    for item in self.schedules:
      run = runs.get(item["id"]) or {}
      listed.append({**item, "when": core.describe_when(item), "last": run.get("last"),
                     "running": bool(run.get("pending")), "run_now_seen": run.get("run_now") or 0})
    await asyncio.to_thread(
      self.api.request, "PUT", f"/api/storage/apps/{self.api.app_id}/{core.SCHEDULES_FILE}",
      {"schedules": listed, "updated_at": int(time.time())})

  async def chat_list_choices(self) -> dict | None:
    """The owner's chat-list switches from the window; None if unreadable."""
    def read() -> dict | None:
      status, _, payload = self.api.request(
        "GET", f"/api/storage/apps/{self.api.app_id}/{core.CHAT_LIST_OWNER_FILE}")
      if status == 404:
        return core.chat_list_choices({})
      if status != 200:
        return None
      try:
        return core.chat_list_choices(json.loads(payload))
      except ValueError:
        return None
    return await asyncio.to_thread(read)

  async def shown_in_chat_list(self, kind: str) -> bool:
    """Whether a new chat of this kind goes in the owner's chat list. An
    unreadable choice falls back to the default, and the next sync corrects it."""
    try:
      choices = await self.chat_list_choices()
    except Exception:  # noqa: BLE001 - never blocks a request
      choices = None
    return (choices or core.CHAT_LIST_DEFAULTS)[kind]

  async def sync_chat_list(self) -> None:
    """When the owner flips a chat-list switch, move the bridge's existing
    chats of that kind into or out of their chat list. Only runs when the
    choice differs from the one last carried out."""
    choices = await self.chat_list_choices()
    if choices is None or self.state.data.get("chat_list_applied") == choices:
      return
    chats = await asyncio.to_thread(self.api.json, "GET", "/api/app-chats")
    if not isinstance(chats, list):  # an unexpected answer: try again next round
      return
    failed = 0
    for chat_id, show in core.chat_list_changes(chats, choices):
      try:
        await asyncio.to_thread(self.api.json, "PATCH", f"/api/app-chats/{chat_id}",
                                {"owner_visible": show})
      except Exception:  # noqa: BLE001 - the rest still move; this one is tried again
        failed += 1
    if failed:
      self.state.log(outcome="error", detail=f"moving {failed} chats in your chat list; trying again")
      return
    self.state.data["chat_list_applied"] = choices
    self.state.save()

  async def owner_schedule_choices(self) -> dict | None:
    """The owner's pauses and deletions from the window; None if unreadable."""
    def read() -> dict | None:
      status, _, payload = self.api.request(
        "GET", f"/api/storage/apps/{self.api.app_id}/{SCHEDULE_OWNER_FILE}")
      if status == 404:
        return {}
      if status != 200:
        return None
      try:
        data = json.loads(payload)
      except ValueError:
        return None
      return data if isinstance(data, dict) else None
    return await asyncio.to_thread(read)

  async def tick_schedules(self, now: float | None = None) -> None:
    """Drop what the owner deleted, then start every scheduled post now owed."""
    choices = await self.owner_schedule_choices()
    if choices is None:
      return  # can't tell what the owner paused, so post nothing this round
    deleted = set(choices.get("deleted") or [])
    paused = set(choices.get("paused") or [])
    now = time.time() if now is None else now
    for item in self.schedules:  # a one-time post a day after its moment is over
      task = self.schedule_tasks.get(item["id"])
      if (core.one_time_over(item, self.schedule_run(item["id"]), now) and not (task and not task.done())
          and not self.schedule_run(item["id"]).get("pending")):
        deleted.add(item["id"])
    if any(s["id"] in deleted for s in self.schedules):
      self.state.data["schedules"] = [s for s in self.schedules if s["id"] not in deleted]
      for sid in deleted:
        self.state.data["schedule_runs"].pop(sid, None)
        self.stop_schedule_task(sid)  # a post being written is never posted
      self.state.save()
      await self.publish_schedules()
    for sid in [item["id"] for item in self.schedules]:
      # Publishing another schedule's status can yield to a Slack edit.
      item = next((s for s in self.schedules if s["id"] == sid), None)
      if item is None:
        continue
      task = self.schedule_tasks.get(sid)
      if task and not task.done():
        continue  # it checks the owner's choices again just before posting
      if await self.take_run_now(item, choices, sid in paused, now):
        continue
      missed = core.one_time_missed(item, float(self.schedule_run(sid).get("slot") or 0), now)
      if missed is not None and not self.schedule_run(sid).get("pending"):
        await self.schedule_missed(item, missed, now=now)
        continue
      if sid in paused:
        run = self.schedule_run(sid)
        owed = core.schedule_due(item, float(run.get("slot") or 0), now)
        if owed is not None and run.get("paused_slot") != owed:
          run["paused_slot"] = owed  # paused at its moment: a miss is the owner's own choice
          self.state.save()
        if run.pop("pending", None):  # owed from an earlier run: drop it, never post it late
          run["last"] = {"outcome": "stopped", "detail": "Paused before the post went out.",
                         "at": int(now)}
          self.state.save()
          await self.publish_schedules()
        continue
      run = self.schedule_run(sid)
      if run.get("pending"):
        self.start_schedule_task(item)  # a post owed from an earlier run of the bridge
        continue
      slot = core.schedule_due(item, float(run.get("slot") or 0), now)
      if slot is None:
        continue
      run["slot"] = slot  # claimed before it starts, so it is never posted twice
      self.state.save()
      self.start_schedule_task(item)
    self.schedules_checked = True

  async def take_run_now(self, item: dict, choices: dict, paused: bool, now: float) -> bool:
    """Start one extra run when the owner pressed Run now in the window. Each
    press runs at most once; a press while the schedule is paused or already
    running, or one the bridge only sees long after (it wasn't running), is
    dropped. The schedule itself is unchanged, except that a one-time post
    that went out early is not sent again at its moment."""
    sid = item["id"]
    asked = core.run_now_asked(choices, sid)
    run = self.schedule_run(sid)
    if asked <= float(run.get("run_now") or 0):
      return False
    run["run_now"] = asked  # seen before anything else: one press is one run
    # A new press seen after a full check was made since then, while this
    # bridge ran, whatever the device's clock said. Only one waiting when it
    # starts may be from while it was off, so only that one is timed by the
    # press, which is the device's clock.
    late = not self.schedules_checked and now - asked / 1000 > core.SCHEDULE_CATCH_UP_SECONDS
    if paused or run.get("pending") or late:
      self.state.log(where=item.get("where"), outcome="run now dropped",
                     detail=f"{item['title']}: " + ("it is paused" if paused else "it was already running"
                                                   if run.get("pending") else "Slack Bridge wasn't running then"))
      self.state.save()
      await self.publish_schedules()
      return False
    moment = core.one_time_slot(item)
    if moment is not None:
      run["slot"] = max(float(run.get("slot") or 0), moment)
    self.state.log(where=item.get("where"), outcome="run now", detail=item["title"])
    self.state.save()
    self.start_schedule_task(item)
    return True

  async def schedule_missed(self, item: dict, slot: float, now: float) -> None:
    """Record a one-time post whose moment went by without it running, so it
    shows as missed for a day. The owner hears about it unless it was paused
    at its moment (noted then by ``tick_schedules``): that was their choice."""
    run = self.schedule_run(item["id"])
    paused = run.pop("paused_slot", None) == slot
    run["slot"] = slot
    detail = ("It was paused at its time, so it wasn't sent." if paused else
              "Slack Bridge wasn't running at its time, so it wasn't sent.")
    run["last"] = {"outcome": "missed", "detail": detail, "at": int(now)}
    self.state.log(where=item.get("where"), outcome="scheduled post missed",
                   detail=f"{item['title']}: {detail}")
    self.state.save()
    await self.publish_schedules()
    if not paused:
      await asyncio.to_thread(self.api.request, "POST", "/api/notifications/send", {
        "title": f"“{item['title']}” didn't post",
        "body": f"One-time post for {item.get('where')}: {detail}"[:900],
        "source_type": "app", "source_id": str(self.api.app_id),
        "target": f"/shell/?app={self.api.app_id}", "tag": f"slack-schedule.{item['id']}",
      })

  def schedule_access(self, item: dict, choices: dict) -> dict | None:
    """What a run may reach: the web only, unless the owner gave this schedule
    full access in the window (None: the bridge's own access)."""
    return None if item["id"] in (choices.get("full") or []) else core.SCHEDULE_ACCESS

  async def may_use_bot(self, uid: str, who: str) -> bool:
    """Whether this Slack person may use the bot now (blocked, or no longer
    let in, means no). ``who`` names them in the problem when it can't be told."""
    decisions = await self.access()
    if decisions is None:
      raise ScheduleProblem("Möbius couldn't check who may use the bot right now.")
    try:
      user = await self.user(uid) if uid else {}
    except SlackError:
      raise ScheduleProblem(f"Slack couldn't confirm that {who} still has access.") from None
    return bool(uid) and core.decide_access(user, decisions, False, team=self.team_id).allowed

  async def check_creator(self, item: dict) -> None:
    """A schedule waits while the person who set it up can't use the bot (blocked,
    or no longer let in): it posts again once they can."""
    if not await self.may_use_bot((item.get("created_by") or {}).get("id") or "", "its creator"):
      raise ScheduleHeld("the person who set it up no longer has access")

  async def check_recipient(self, item: dict) -> None:
    """A direct-message schedule waits while the person it messages can't use
    the bot: the bot never messages someone the owner blocked."""
    to = item.get("to") or {}
    if to and not await self.may_use_bot(to.get("id") or "", to.get("name") or "the person it messages"):
      raise ScheduleHeld(f"{to.get('name') or 'the person it messages'} can't use the bot any more")

  async def schedule_stopped(self, item: dict) -> str:
    """Why a post that is ready must not go out ('' when it may): the owner
    deleted or paused the schedule, or someone stopped it from Slack, while
    it was being written. Unreadable choices count as stopped."""
    if all(s["id"] != item["id"] for s in self.schedules):
      return "It was stopped while the post was being written."
    choices = await self.owner_schedule_choices()
    if choices is None:
      return "Möbius couldn't confirm it was still on."
    if item["id"] in (choices.get("deleted") or []):
      return "It was deleted while the post was being written."
    if item["id"] in (choices.get("paused") or []):
      return "It was paused while the post was being written."
    return ""

  def start_schedule_task(self, item: dict) -> None:
    self.schedule_tasks[item["id"]] = asyncio.create_task(self.run_schedule(item))

  def stop_schedule_task(self, sid: str) -> None:
    task = self.schedule_tasks.pop(sid, None)
    if task and not task.done():
      task.cancel()

  async def run_schedule(self, item: dict) -> None:
    sid = item["id"]
    run = self.schedule_run(sid)
    record: dict = {}
    try:
      if not run.get("pending"):
        await self.check_creator(item)
        await self.check_recipient(item)
        choices = await self.owner_schedule_choices()
        if choices is None:
          raise ScheduleProblem("Möbius couldn't read your schedule choices right now.")
        when = f"{datetime.now(core._zone(item['tz'])):%A %-d %B %Y, %H:%M} ({item['tz']})"
        since = int(time.time() * 1000) - 1000
        access = self.schedule_access(item, choices)
        try:
          started = await self.start_chat({
            "scope": f"schedule:{sid}:{since}",
            "scope_label": f"{item.get('where')} · scheduled",
            "title": f"Scheduled: {item['title']}"[:80],
            "system_prompt": core.SCHEDULED_SYSTEM_PROMPT,
            "owner_visible": await self.shown_in_chat_list("scheduled"),
            "content": core.scheduled_request(item, when, run.get("last_text") or ""),
            "cid": str(uuid.uuid4()),
          }, core.FULL if access is None else core.LIMITED, access=access)
        except LimitUnavailable:
          raise ScheduleProblem("This Möbius can't keep a scheduled post to web access yet; "
                                "update Möbius, or give this schedule full access.") from None
        if not started.get("chat_id"):
          raise ScheduleProblem("Möbius couldn't start writing the post.")
        run["pending"] = {"chat_id": started["chat_id"], "since": since, "started": time.time()}
        self.state.save()
        await self.publish_schedules()
      pending = run["pending"]
      record["chat_id"] = pending["chat_id"]
      text = await self.scheduled_text(pending)
      stopped = await self.schedule_stopped(item)
      if stopped:
        record.update(outcome="stopped", detail=stopped)
      elif text.upper().startswith(core.SCHEDULE_SKIP):
        record.update(outcome="skipped", detail=text[len(core.SCHEDULE_SKIP):].strip()[:200])
      else:
        # Writing the post takes a while: it may have been moved meanwhile.
        item = next((s for s in self.schedules if s.get("id") == sid), item)
        await self.check_recipient(item)
        await self.post(item["channel"], "", core.post_text(item, text), invite_replies=True)
        record["outcome"] = "posted"
        run["last_text"] = text[:6000]
    except asyncio.CancelledError:
      raise  # the bridge is handing over (or the schedule was deleted)
    except ScheduleHeld as exc:
      reason = str(exc)
      if core._one_day(item) is not None:  # its moment is claimed: it can't come back later
        record.update(outcome="missed", detail=f"{reason[:1].upper()}{reason[1:]}, so it wasn't sent.")
      else:
        record.update(outcome="waiting", detail=f"Waiting: {reason}. It posts again if they get "
                      "access back; delete it if it should stop.")
    except ScheduleProblem as exc:
      record.update(outcome="failed", detail=str(exc))
    except SlackError as exc:
      record.update(outcome="failed", detail=f"Slack refused the post ({str(exc)[:150]}).")
    except Exception as exc:  # noqa: BLE001 - recorded for the owner, never fatal
      record.update(outcome="failed", detail=f"{type(exc).__name__}: {str(exc)[:150]}")
    record["at"] = int(time.time())
    run.pop("pending", None)
    held_before = run.get("last", {}).get("outcome") == "waiting"
    run["last"] = record
    self.note_spend(record.get("chat_id"), "scheduled")
    self.state.log(where=item.get("where"), chat_id=record.get("chat_id"),
                   outcome=f"scheduled post {record['outcome']}",
                   detail=f"{item['title']}" + (f": {record['detail']}" if record.get("detail") else ""))
    self.state.save()
    await self.publish_schedules()
    if record["outcome"] in ("failed", "missed") or (record["outcome"] == "waiting" and not held_before):
      await asyncio.to_thread(self.api.request, "POST", "/api/notifications/send", {
        "title": f"“{item['title']}” didn't post",
        "body": f"Scheduled post for {item.get('where')}: {record['detail']}"[:900],
        "source_type": "app", "source_id": str(self.api.app_id),
        "target": f"/shell/?app={self.api.app_id}", "tag": f"slack-schedule.{sid}",
      })

  async def scheduled_text(self, pending: dict) -> str:
    """Wait for the scheduled chat's finished post."""
    chat_id, since = pending["chat_id"], int(pending["since"])
    began = float(pending.get("started") or time.time())
    last_busy = time.time()
    while time.time() - began < SCHEDULE_AGENT_SECONDS:
      await asyncio.sleep(POLL_SECONDS)
      try:
        chat = await asyncio.to_thread(self.api.read_chat, chat_id)
      except Exception:  # noqa: BLE001 - transient; the deadline bounds it
        continue
      if not core.chat_is_idle(chat):
        last_busy = time.time()
        continue
      reply = core.finished_reply(chat, since, set())
      if (reply and reply.asks_owner) or chat.get("pending_question_id"):
        raise ScheduleProblem("Möbius asked a question instead of writing the post.")
      if reply is None:
        if time.time() - last_busy > NO_ANSWER_SECONDS:
          raise ScheduleProblem("Möbius finished without writing the post.")
        continue
      if not reply.text.strip():
        raise ScheduleProblem("Möbius finished without writing the post.")
      return reply.text.strip()
    raise ScheduleProblem("Möbius took too long to write the post.")


  # Requests for the owner's OK ----------------------------------------------------------

  def new_approval_id(self) -> str:
    # Random, never a counter: the owner's decisions live in app storage, so a
    # reset job state must not let a new request inherit an old "approve".
    return "a" + uuid.uuid4().hex[:12]

  async def apply_ask_blocks(self, thread: dict, text: str) -> tuple[str, list]:
    """Turn a Limited chat's request for the owner into a pending approval."""
    if "mobius-ask-owner" not in (text or ""):
      return text, []
    asker = thread.get("asker") or {}
    approvals = self.state.data["approvals"]
    waiting = sum(1 for a in approvals.values()
                  if a.get("status") == "pending" and (a.get("person") or {}).get("id") == asker.get("id"))
    origin = {"person": asker, "where": thread.get("where") or "", "channel": thread["channel"],
              "thread_ts": thread["thread_ts"]}
    cleaned, made = core.apply_ask_blocks(text, thread.get("level") or core.FULL, waiting,
                                          self.new_approval_id, int(time.time()), origin)
    for item in made:
      approvals[item["id"]] = item
      self.state.log(user=asker.get("id"), name=asker.get("name"), where=item["where"],
                     outcome="asked the owner", detail=item["task"][:200])
    if made:
      self.state.save()
      await self.publish_approvals()
      for item in made:
        await asyncio.to_thread(self.api.request, "POST", "/api/notifications/send", {
          "title": "A Slack request needs your OK",
          "body": f"{asker.get('name') or 'Someone'} in {item['where'] or 'Slack'}: {item['task']}"[:900],
          "source_type": "app", "source_id": str(self.api.app_id),
          "target": f"/shell/?app={self.api.app_id}", "tag": f"slack-approval.{item['id']}",
        })
    return cleaned, made

  async def publish_approvals(self) -> None:
    items = sorted(self.state.data["approvals"].values(), key=lambda a: a.get("asked_at", 0), reverse=True)
    await asyncio.to_thread(
      self.api.request, "PUT", f"/api/storage/apps/{self.api.app_id}/{APPROVALS_FILE}",
      {"approvals": items[:50], "updated_at": int(time.time())})

  async def owner_approval_choices(self) -> dict | None:
    def read() -> dict | None:
      status, _, payload = self.api.request(
        "GET", f"/api/storage/apps/{self.api.app_id}/{APPROVALS_OWNER_FILE}")
      if status == 404:
        return {}
      if status != 200:
        return None
      try:
        data = json.loads(payload)
      except ValueError:
        return None
      return data if isinstance(data, dict) else None
    return await asyncio.to_thread(read)

  async def settle_approvals(self, now: float | None = None) -> None:
    """Carry out the owner's answers: an approved task runs once with full
    access and answers in its thread; a declined or expired one is said there."""
    approvals = self.state.data["approvals"]
    waiting = [a for a in approvals.values() if a.get("status") == "pending"]
    if not waiting:
      return
    choices = await self.owner_approval_choices()
    # Unreadable answers from the window: a press in Slack still counts, but
    # nothing expires on a guess.
    decisions = (choices or {}).get("decisions") or {}
    now = time.time() if now is None else now
    for item in waiting:
      if item.get("status") != "pending":
        continue  # a press in Slack settled it while the window's answers were read
      verdict = item.get("slack_decision") or decisions.get(item["id"])
      if verdict not in ("approve", "decline"):
        if choices is None or not core.approval_expired(item, now):
          continue
        verdict = "expire"
      item["status"] = {"approve": "approved", "decline": "declined", "expire": "expired"}[verdict]
      item["decided_at"] = int(now)
      self.state.save()  # decided once, even if what follows fails
      person = item.get("person") or {}
      self.state.log(user=person.get("id"), name=person.get("name"), where=item.get("where"),
                     outcome=(f"{item['status']} by {item['decided_by']}" if item.get("slack_decision")
                              and item.get("decided_by") else f"owner {item['status']}"),
                     detail=item["task"][:200])
      await self.close_card(core.APPROVAL, item)
      try:
        if verdict == "approve":
          await self.run_approved(item)
        elif verdict == "decline":
          await self.post(item["channel"], item["thread_ts"],
                          f"{core.decider(item)} didn't approve that request, so it wasn't done.")
        else:
          await self.post(item["channel"], item["thread_ts"],
                          "The request for the Möbius owner expired without an answer, so it wasn't done. "
                          "Ask again if it's still needed.")
      except Exception as exc:  # noqa: BLE001 - recorded for the owner, said in the thread
        item["problem"] = f"{type(exc).__name__}: {str(exc)[:150]}"
        self.state.log(where=item.get("where"), outcome="approval failed", detail=item["problem"])
        if verdict == "approve":
          try:
            await self.post(item["channel"], item["thread_ts"],
                            f"{core.decider(item)} approved it, but Möbius couldn't start the task. "
                            "The owner can see what went wrong in Slack Bridge; ask again later.")
          except SlackError:
            pass
      self.state.save()
    if len(approvals) > 100:
      for aid in sorted(approvals, key=lambda k: approvals[k].get("asked_at", 0))[:len(approvals) - 100]:
        if approvals[aid].get("status") != "pending":
          approvals.pop(aid)
    await self.publish_approvals()

  async def run_approved(self, item: dict) -> None:
    """Start the one-off full-access chat for an approved task and follow its
    answer into the thread it came from."""
    key = f"approved:{item['id']}"
    person = item.get("person") or {}
    since = int(time.time() * 1000) - 1000
    started = await self.start_chat({
      "scope": key, "scope_label": f"{item.get('where') or 'Slack'} · approved for {person.get('name') or 'someone'}"[:120],
      "title": f"Approved: {' '.join(item['task'].split())}"[:80],
      "system_prompt": (core.system_prompt(self.api.app_id, core.FULL) + core.APPROVED_PROMPT
                        + core.shared_skills_text(core.shared_skills_for(await self.shared_skills(), core.FULL),
                                                  self.api.slug)),
      "owner_visible": await self.shown_in_chat_list("slack"),
      "content": core.approved_request(item), "cid": str(uuid.uuid4()),
    }, core.FULL)
    chat_id = started.get("chat_id")
    if not chat_id:
      raise RuntimeError(f"no chat started: {started}")
    item["chat_id"] = chat_id
    self.state.threads[key] = {
      "chat_id": chat_id, "channel": item["channel"], "thread_ts": item["thread_ts"], "posted": [],
      "level": core.FULL, "where": item.get("where"), "asker": person, "since": since,
      "watching": True, "watch_started": time.time(), "pending": [], "approval": item["id"],
      "no_personal": True,
    }
    self.state.save()
    await self.post(item["channel"], item["thread_ts"],
                    f"✅ {core.decider(item)} approved it. Working on it now with full access.")
    self.watch(key)

  async def run_ticket(self, item: dict, by: str, uid: str, cid: str, since: int) -> None:
    """Start the full-access chat that creates an approved read-along ticket
    and follow its answer, from ``since`` (its first try), into the thread
    the ticket came from."""
    key = item["scope"]
    body = {
      "scope": key, "scope_label": f"{item.get('where') or 'Slack'} · ticket approved by {by}"[:120],
      "title": f"Ticket: {' '.join(item['action'].split())}"[:80],
      "system_prompt": (core.system_prompt(self.api.app_id, core.FULL) + core.TICKET_PROMPT
                        + core.shared_skills_text(core.shared_skills_for(await self.shared_skills(), core.FULL),
                                                  self.api.slug)),
      "owner_visible": await self.shown_in_chat_list("slack"),
    }
    source = await self.ticket_source(item)
    chosen, skipped = await self.choose_files(source, item.get("where") or "") if source.files else ([], [])
    content = core.approved_ticket(item, by)

    def keep(chat_id: str) -> dict:
      item["chat_id"] = chat_id
      thread = self.state.threads[key] = {
        "chat_id": chat_id, "channel": item["channel"], "thread_ts": item["thread_ts"], "posted": [],
        "level": core.FULL, "where": item.get("where"), "asker": {"id": uid, "name": by}, "since": since,
        "pending": [], "no_personal": True,
      }
      self.state.save()
      return thread

    thread = self.state.threads.get(key)
    if chosen or thread:
      # Like a message with files: the chat is created empty, then its first
      # turn is sent carrying the source message's files, so the card can
      # have them too. The chat is kept as soon as it exists, so a press
      # again after a failed or lost send reuses it, and the same cid lets
      # Möbius keep one message: the ticket is never created twice.
      if thread is None:
        thread = keep(await self.create_chat(body, core.start_access(core.FULL, self.api.slug).get("agent_access")))
      attachments, failed = await self.attach(thread["chat_id"], chosen, source, item.get("where") or "")
      payload = {"content": content + core.file_note(skipped + failed), "cid": cid}
      if attachments:
        payload["attachments"] = attachments
      await asyncio.to_thread(self.api.json, "POST", f"/api/chats/{thread['chat_id']}/messages", payload)
    else:
      started = await self.start_chat({**body, "content": content + core.file_note(skipped), "cid": cid}, core.FULL)
      if not started.get("chat_id"):
        raise RuntimeError(f"no chat started: {started}")
      thread = keep(started["chat_id"])
    thread.update(watching=True, watch_started=time.time())
    self.state.save()
    self.watch(key)

  async def ticket_source(self, item: dict) -> core.Incoming:
    """The message a read-along ticket came from, with the files Slack says
    it carries now. Looks keep only text, so the files are read at approval;
    a message that can't be read leaves the ticket to go ahead without them."""
    ts = item.get("message_ts") or ""
    files = ()
    if ts:
      try:
        got = await self.slack("conversations.replies", {
          "channel": item["channel"], "ts": item["thread_ts"], "oldest": ts, "latest": ts,
          "inclusive": "true", "limit": 2})
        found = next((m for m in got.get("messages") or [] if m.get("ts") == ts), {})
        files = core.attached_files(found)
      except SlackError as exc:
        self.state.log(where=item.get("where") or "", outcome="ticket files not read",
                       detail=str(exc)[:200])
    return core.Incoming(team="", channel=item["channel"], channel_type="channel",
                         user=item.get("message_user") or "", text="", ts=ts,
                         thread_ts=item["thread_ts"], mentioned=False, files=files)

  # Approve and Decline buttons for people with Full access --------------------------------------------

  def apply_suggest_blocks(self, scope: str, thread: dict, text: str) -> tuple[str, list]:
    """Turn a full-access chat's suggested actions into pending suggestions."""
    if "mobius-suggest" not in (text or "") and "mobius-choice" not in (text or ""):
      return text, []
    level = core.LIMITED if thread.get("approval") else thread.get("level") or core.FULL
    cleaned, made = core.apply_suggest_blocks(text, level, lambda: "s" + uuid.uuid4().hex[:12],
                                              int(time.time()))
    suggestions = self.state.data["suggestions"]
    for item in made:
      item.update(scope=scope, chat_id=thread["chat_id"], channel=thread["channel"],
                  thread_ts=thread["thread_ts"], where=thread.get("where") or "")
      suggestions[item["id"]] = item
      self.state.log(where=item["where"], chat_id=item["chat_id"], outcome="suggested",
                     detail=item["action"][:200])
    self.prune_suggestions()
    if made:
      self.state.save()
    return cleaned, made

  def prune_suggestions(self) -> None:
    """Keep only the newest suggestions, whichever path made them."""
    suggestions = self.state.data["suggestions"]
    if len(suggestions) > core.SUGGESTIONS_KEEP:
      for sid in sorted(suggestions, key=lambda k: suggestions[k].get("asked_at", 0))[:len(suggestions) - core.SUGGESTIONS_KEEP]:
        suggestions.pop(sid)

  async def post_cards(self, thread: dict, cards) -> None:
    """Post each pending decision in its thread with the owner's buttons."""
    app_link = f"{self.origin}/shell/?app={self.api.app_id}" if self.origin else ""
    for kind, item in cards:
      link = app_link if kind == core.APPROVAL else ""  # approvals also wait on the app's Approvals page
      message = {"channel": thread["channel"], "text": core.card_fallback(kind, item),
                 "blocks": core.card_blocks(kind, item, link), "unfurl_links": False}
      if thread.get("thread_ts"):
        message["thread_ts"] = thread["thread_ts"]
      try:
        sent = await self.slack("chat.postMessage", message, as_json=True)
      except SlackError as exc:
        self.state.log(where=thread.get("where") or thread["channel"], outcome="buttons failed",
                       detail=str(exc)[:200])
        continue
      item["card"] = {"channel": sent.get("channel") or thread["channel"], "ts": sent.get("ts") or ""}
    self.state.save()

  async def close_card(self, kind: str, item: dict) -> None:
    """Swap a decided card's buttons for its outcome. Best effort: the
    decision itself is already kept."""
    card = item.get("card") or {}
    if not card.get("ts"):
      return
    try:
      await self.slack("chat.update", {
        "channel": card["channel"], "ts": card["ts"], "text": core.card_fallback(kind, item),
        "blocks": core.closed_card_blocks(kind, item)}, as_json=True)
    except SlackError as exc:
      self.state.log(where=item.get("where"), outcome="card update failed", detail=str(exc)[:200])

  async def tell(self, click: core.Click, text: str) -> None:
    """A note only the person who pressed the button sees."""
    params = {"channel": click.channel, "user": click.user, "text": text}
    if click.thread_ts:
      params["thread_ts"] = click.thread_ts
    try:
      await self.slack("chat.postEphemeral", params, as_json=True)
    except SlackError:
      pass

  async def on_click(self, payload: dict) -> None:
    """An Approve or Decline press. Only people with Full access count."""
    click = core.parse_click(payload)
    if click is None:
      return
    access = await self.access()
    if access is None:
      await self.tell(click, CHECK_FAILED)
      return
    try:
      user = await self.user(click.user)
    except Exception as exc:  # noqa: BLE001 - the presser hears why nothing happened
      self.state.log(user=click.user, outcome="button check failed", detail=str(exc)[:200])
      await self.tell(click, CHECK_FAILED)
      return
    by = core.display_name(user)
    if not core.can_decide(user, access, self.team_id):
      where = await self.where_channel(click.channel, click.channel.startswith("D"))
      self.state.log(user=click.user, name=by, where=where, outcome="button refused",
                     detail="no full access")
      self.state.save()
      if core.decide_access(user, access, requested=False, team=self.team_id).member:
        await self.record_member(user, where, via="button")
      await self.tell(click, core.NOT_FULL)
      return
    lock = self.locks.setdefault(f"card:{click.id}", asyncio.Lock())
    async with lock:
      if click.kind == core.SUGGESTION:
        await self.decide_suggestion(click, by, click.user)
      else:
        await self.decide_approval(click, by)

  def _card_matches(self, item: dict | None, click: core.Click) -> bool:
    card = (item or {}).get("card") or {}
    return bool(item) and card.get("ts") == click.message_ts and card.get("channel") == click.channel

  async def decide_suggestion(self, click: core.Click, by: str, uid: str) -> None:
    item = self.state.data["suggestions"].get(click.id)
    if not self._card_matches(item, click):
      await self.tell(click, "The bridge no longer has this suggestion, so nothing was done.")
      return
    if core.suggestion_expired(item, time.time()):
      item["status"] = "expired"
      self.state.save()
      await self.close_card(core.SUGGESTION, item)
    if item.get("status") != "pending":
      await self.tell(click, f"This suggestion was already {item.get('status')}.")
      return
    if not core.verdict_fits(item, click.verdict):
      await self.tell(click, "That button doesn't belong to this suggestion, so nothing was done.")
      return
    # The first hand-off is kept with the suggestion: its choice, its message
    # id and when it was sent. If its answer was lost, it may still have
    # reached the chat, so a press again can only repeat that choice; it
    # resends the same id, which Möbius takes as the message it already has,
    # and follows the chat's answer from the first send, so neither the action
    # nor its answer is lost or doubled.
    first = item.setdefault("handoff", {"verdict": click.verdict, "cid": uuid.uuid4().hex,
                                        "since": int(time.time() * 1000) - 1000})
    if first["verdict"] != click.verdict:
      tried = core.verdict_button(item, first["verdict"])
      await self.tell(click, f"{tried} was pressed first and may already have reached Möbius, "
                             f"so it can't be changed. Press {tried} again to finish passing it on.")
      return
    item.update(status="declined" if click.verdict == "decline" else "approved",
                decided_at=int(time.time()), decided_by=by)
    if click.verdict.startswith("choose:"):
      item["chosen"] = int(click.verdict.split(":", 1)[1])
    self.state.save()  # decided once, even if what follows fails
    try:
      if item.get("skill_draft"):
        await self.settle_draft(item["skill_draft"], click.verdict == "approve", by)
      elif not item.get("fresh"):
        await self.continue_thread(item["scope"], core.suggestion_verdict(item, click.verdict, by),
                                   first["cid"], first["since"])
      elif click.verdict == "approve":
        await self.run_ticket(item, by, uid, first["cid"], first["since"])
    except Exception as exc:  # noqa: BLE001 - undo, so the owner can press again
      item.update(status="pending", decided_at=None, decided_by=None, chosen=None)
      self.state.save()
      self.state.log(where=item.get("where"), outcome="suggestion failed", detail=str(exc)[:200])
      await self.tell(click, "Möbius couldn't pass that on right now. Please press again shortly.")
      return
    self.state.log(user=click.user, name=by, where=item.get("where"), chat_id=item.get("chat_id"),
                   outcome=f"{item['status']} by {by}", detail=item["action"][:200])
    self.state.save()
    await self.close_card(core.SUGGESTION, item)

  async def decide_approval(self, click: core.Click, by: str) -> None:
    item = self.state.data["approvals"].get(click.id)
    if not self._card_matches(item, click):
      await self.tell(click, "The bridge no longer has this request, so nothing was done.")
      return
    if item.get("status") != "pending":
      await self.tell(click, f"This request was already {item.get('status')}.")
      return
    if core.approval_expired(item, time.time()):
      await self.tell(click, "This request expired without an answer, so it can't be decided now.")
      await self.settle_approvals()  # marks it expired and closes the card
      return
    if click.verdict not in ("approve", "decline"):
      await self.tell(click, "That button doesn't belong to this request, so nothing was done.")
      return
    item.update(slack_decision=click.verdict, decided_by=by)
    self.state.save()
    await self.settle_approvals()

  async def continue_thread(self, scope: str, content: str, cid: str, since: int) -> None:
    """Send the bridge's own message into a thread's chat and follow its
    answer. ``cid`` and ``since`` (when it was first sent) stay the same for
    every attempt at the same message."""
    thread = self.state.threads.get(scope)
    if not thread:
      raise RuntimeError("that thread's chat is gone")
    lock = self.locks.setdefault(scope, asyncio.Lock())
    async with lock:
      await asyncio.to_thread(self.api.json, "POST", f"/api/chats/{thread['chat_id']}/messages",
                              {"content": content, "cid": cid})
      if not thread.get("watching"):
        thread["since"] = since
        thread["watch_started"] = time.time()
      thread["watching"] = True
      self.state.save()
    self.watch(scope)

  # Channel context and notes ----------------------------------------------------

  async def names_for(self, messages: list) -> dict[str, str]:
    """Display names for everyone who wrote or is mentioned in these messages."""
    ids: list[str] = []
    for m in messages:
      for uid in [m.get("user") or ""] + core._MENTION.findall(m.get("text") or ""):
        if uid and uid != self.bot_user and uid not in ids:
          ids.append(uid)
    names = {}
    for uid in ids[:30]:
      try:
        names[uid] = core.display_name(await self.user(uid))
      except SlackError:
        pass
    return names

  async def zones_for(self, messages: list) -> dict[str, str]:
    """Each writer's time zone from their Slack profile, so a look can assume
    where they are when a question leaves it out."""
    zones = {}
    for uid in dict.fromkeys(m.get("user") or "" for m in messages):
      try:
        tz = (await self.user(uid)).get("tz") if uid else ""
      except SlackError:
        tz = ""
      if tz:
        zones[uid] = tz
    return zones

  async def background(self, msg: core.Incoming, where: str,
                       decisions: dict | None = None) -> str:
    """What a new chat's first message ends with: the thread so far and the
    channel's recent messages. Any part Slack refuses is left out. (The notes
    go in its standing instructions.)

    Only messages from people who may use the bot (and the bot's own) are
    included, the same rule reading along follows."""
    thread: list = []
    recent: list = []
    if msg.thread_ts != msg.ts:
      try:
        got = await self.slack("conversations.replies", {
          "channel": msg.channel, "ts": msg.thread_ts, "limit": core.CONTEXT_THREAD + 1})
        thread = [m for m in got.get("messages") or [] if float(m.get("ts") or 0) < float(msg.ts)]
      except (SlackError, ValueError):
        pass
    if not msg.is_dm:
      # Slack can refuse conversations.replies for a channel while still
      # allowing history. For a bot invitation, recover its published root
      # from history without transferring the scheduled chat's transcript.
      include_root = (msg.thread_ts != msg.ts and msg.scope in self.state.data["offered"]
                      and not any(m.get("ts") == msg.thread_ts for m in thread))
      try:
        got = await self.slack("conversations.history", {
          "channel": msg.channel, "latest": msg.thread_ts, "inclusive": "true" if include_root else "false",
          "oldest": str(int(time.time() - core.CONTEXT_OLDEST_SECONDS)),
          "limit": core.CONTEXT_RECENT + int(include_root)})
        for m in got.get("messages") or []:
          if include_root and m.get("ts") == msg.thread_ts:
            thread.insert(0, m)
          else:
            recent.append(m)
        recent = list(reversed(recent[:core.CONTEXT_RECENT]))
      except SlackError:
        pass
    thread = await self.readable(thread, decisions)
    recent = await self.readable(recent, decisions)
    names = await self.names_for(thread + recent)
    return core.channel_context(where, recent, thread,
                                names, self.bot_user)

  def notes(self, conversation: str) -> list:
    return self.state.data["notes"].get(conversation) or []

  def new_note_id(self) -> str:
    return "n" + uuid.uuid4().hex[:10]

  async def apply_note_blocks(self, conversation: str, text: str, where: str, by: str,
                              level: str) -> str:
    """Save or drop the channel notes a look asked for, before anything reaches
    Slack. Each note keeps the level of the chat that wrote it."""
    if "mobius-channel-note" not in (text or ""):
      return text
    cleaned, notes, changes = core.apply_note_blocks(
      text, self.notes(conversation), self.new_note_id, by, int(time.time()), level)
    if changes:
      self.state.data["notes"][conversation] = notes
      if where:
        self.state.data["note_where"][conversation] = where
      for change in changes:
        self.state.log(where=where or conversation, outcome=f"note {change.kind}",
                       detail=change.note["text"][:200])
      self.state.save()
      await self.publish_channels()
    return cleaned

  async def apply_memory_blocks(self, thread: dict, text: str) -> str:
    """Save or drop the personal skills and channel notes an answer asked for,
    before it reaches Slack. Personal ones belong to the person who started
    the chat, whose skills its instructions list, and are kept only while
    nobody else has written to it; in a direct message everything is personal."""
    if "mobius-channel-note" not in (text or ""):
      return text
    channel = thread["channel"]
    where = thread.get("where") or ""
    uid, by, personal_ok = self.memory_owner(thread)
    level = core.LIMITED if thread.get("approval") else thread.get("level") or core.FULL
    dm = thread.get("dm", channel.startswith("D"))
    outcome = core.apply_memory_blocks(
      text, None if dm else self.notes(channel), self.personal(uid) if uid else [],
      self.new_note_id, by, int(time.time()), level, personal_ok=personal_ok)
    if not outcome.changes:
      return outcome.text
    scopes = {c.scope for c in outcome.changes}
    if "channel" in scopes:
      self.state.data["notes"][channel] = outcome.notes
      if where:
        self.state.data["note_where"][channel] = where
    if "personal" in scopes:
      self.set_personal(uid, by, outcome.personal)
    for change in outcome.changes:
      self.state.log(where=where or channel, outcome=f"{'skill' if change.scope == 'personal' else 'note'} {change.kind}",
                     detail=change.note["text"][:200])
    self.state.save()
    if "personal" in scopes:
      await self.write_personal_file(uid)
    await self.publish_channels()
    return outcome.text

  @staticmethod
  def memory_owner(thread: dict) -> tuple[str, str, bool]:
    """Whose personal skills a chat's note blocks act on, by what name, and
    whether that is allowed now: (user id, name, allowed). The person is the
    one who started the chat. It is allowed in a direct message (one person,
    always) and in a thread nobody else has written to; never in a chat that
    carries out an approved task or ticket. A thread from before this was
    tracked counts as shared."""
    starter = thread.get("starter") or {}
    asker = thread.get("asker") or {}
    dm = thread.get("dm", str(thread.get("channel") or "").startswith("D"))
    if not starter and dm:
      starter = asker  # one person in a direct message, then as now
    uid = starter.get("id") or ""
    by = starter.get("name") or asker.get("name") or "someone in Slack"
    alone = dm or (thread.get("people") or []) == [uid]
    return uid, by, bool(uid) and alone and not thread.get("no_personal")

  # Skills ---------------------------------------------------------------------------

  def personal(self, uid: str) -> list:
    return (self.state.data["personal"].get(uid) or {}).get("skills") or []

  def set_personal(self, uid: str, name: str, skills: list) -> None:
    entry = self.state.data["personal"].setdefault(uid, {})
    entry["name"] = name or entry.get("name") or uid
    entry["skills"] = skills

  async def write_personal_file(self, uid: str) -> None:
    """Keep skills/people/<user>.md in step with the person's skills; no file
    for someone with none."""
    entry = self.state.data["personal"].get(uid) or {}
    path = f"/api/storage/apps/{self.api.app_id}/{core.PEOPLE_SKILLS_DIR}/{uid}.md"
    if entry.get("skills"):
      body = core.personal_skills_markdown(entry.get("name") or uid, uid, entry["skills"])
      status, _, _ = await asyncio.to_thread(
        self.api.request, "PUT", path, raw=body.encode(), content_type="text/markdown; charset=utf-8")
    else:
      status, _, _ = await asyncio.to_thread(self.api.request, "DELETE", path)
      if status == 404:
        status = 204
    if status >= 300:
      self.state.log(outcome="error", detail=f"couldn't write {uid}'s skills file (HTTP {status})")

  async def shared_skills(self) -> list:
    """The owner's shared skills, read again at most once a minute. When they
    can't be read, the last ones read are kept."""
    now = time.time()
    if (now - self._shared_at < SHARED_SKILLS_SECONDS
        or now - self._shared_failed_at < SHARED_SKILLS_RETRY_SECONDS):
      return self._shared
    def read() -> list | None:
      base = f"/api/storage/apps/{self.api.app_id}"
      status, _, payload = self.api.request(
        "GET", f"/api/storage/apps-list/{self.api.app_id}/{core.SHARED_SKILLS_DIR}/?limit=200")
      if status == 404:
        return []
      if status != 200:
        return None
      files = []
      for entry in json.loads(payload).get("entries") or []:
        name = entry.get("name") or ""
        if entry.get("type") != "file" or not name.endswith(".md"):
          continue
        status, _, body = self.api.request("GET", f"{base}/{core.SHARED_SKILLS_DIR}/{name}")
        if status != 200:
          return None
        files.append((name, body.decode("utf-8", "replace")))
      return core.shared_skills_from(files)
    try:
      found = await asyncio.to_thread(read)
    except (OSError, ValueError):
      found = None
    if found is None:
      self._shared_failed_at = time.time()
    else:
      self._shared = found
      self._shared_at = time.time()
    return self._shared

  async def move_dm_notes_to_personal(self) -> None:
    """Notes saved in a direct message before personal skills existed become
    that person's personal skills, marked for direct messages only: they were
    promised to stay in that conversation, so they never reach a channel chat."""
    moved = []
    for conversation in [c for c in self.state.data["notes"] if c.startswith("D")]:
      items = self.state.data["notes"][conversation]
      uid = next((t.get("asker", {}).get("id") for t in self.state.threads.values()
                  if t.get("channel") == conversation and (t.get("asker") or {}).get("id")), "")
      if not uid:
        try:
          uid = ((await self.slack("conversations.info", {"channel": conversation})).get("channel") or {}).get("user") or ""
        except SlackError:
          continue  # try again next run
      if not uid:
        continue
      name = next((n.get("by") for n in items if n.get("by")), "")
      try:
        name = core.display_name(await self.user(uid)) or name
      except SlackError:
        pass
      skills = list(self.personal(uid))
      for item in items:
        if not any(s["text"].lower() == item["text"].lower() for s in skills):
          skills.append({**item, "dm_only": True})
      self.set_personal(uid, name, skills[-core.MAX_PERSONAL_SKILLS:])
      del self.state.data["notes"][conversation]
      self.state.data["note_where"].pop(conversation, None)
      moved.append(uid)
    if moved:
      self.state.log(outcome="skills", detail=f"moved direct-message notes of {len(moved)} people to personal skills")
      self.state.save()
      for uid in moved:
        await self.write_personal_file(uid)
      await self.publish_channels()

  # Watched channels ---------------------------------------------------------------

  def watched(self) -> set[str]:
    return set(self.channel_choices.get("watched") or [])

  def watch_state(self, channel: str) -> dict:
    w = self.state.data["watch"].setdefault(channel, {})
    today = time.strftime("%Y-%m-%d", time.gmtime())
    if w.get("day") != today:
      w.update(day=today, looks=0, offers=0, review_offers=0, tickets=0)
    w.setdefault("buffer", [])
    return w

  async def readable(self, messages: list, decisions: dict | None) -> list:
    """The messages whose authors may use the bot. Nobody else's words are read."""
    if decisions is None:
      return []
    kept = []
    for m in messages:
      uid = m.get("user") or ""
      if uid and uid == self.bot_user:
        kept.append(m)  # the bot's own earlier answers
        continue
      if not uid or m.get("bot_id"):
        continue  # other bots and integrations
      try:
        user = await self.user(uid)
      except SlackError:
        continue
      if core.decide_access(user, decisions, False, team=self.team_id).allowed:
        kept.append(m)
    return kept

  async def collect(self, msg: core.Incoming) -> None:
    """Keep a thread reply in a watched channel for the next look."""
    got = await self.readable([{"ts": msg.ts, "thread_ts": msg.thread_ts, "user": msg.user,
                                "text": msg.text[:core.CONTEXT_MESSAGE_CHARS * 2]}], await self.access())
    if got and not self.state.thread_is_quiet(msg.channel, msg.thread_ts):
      w = self.watch_state(msg.channel)
      w["buffer"] = core.merge_waiting(w["buffer"], got)
      self.state.save()

  async def read_new(self, channel: str, now: float) -> bool:
    """Read a watched channel's top-level messages since its bookmark, from
    Slack's own history, so nothing is lost to a restart or a missed event.
    Returns whether anything changed."""
    w = self.watch_state(channel)
    if not w.get("read_from"):
      w["read_from"] = core.watch_start(self.channel_choices.get("updated_at"), now)
    oldest = max(core.ts_value(w["read_from"]), core.ts_value(f"{now - core.WATCH_CATCHUP_SECONDS:.6f}"))
    try:
      got = await self.slack("conversations.history", {
        "channel": channel, "oldest": str(oldest), "inclusive": "false",
        "limit": core.WATCH_BUFFER_KEEP})
    except SlackError as exc:
      problem = f"reading the channel: {str(exc)[:150]}"
      if w.get("read_problem") != problem:  # say it once, not every minute
        w["read_problem"] = problem
        self.state.log(where=await self.where(core.Incoming(
          team="", channel=channel, channel_type="channel", user="", text="", ts="",
          thread_ts="", mentioned=False)), outcome="error", detail=problem)
        return True
      return False
    fresh, newest = core.history_since(got.get("messages") or [], str(oldest), self.bot_user)
    changed = newest != w["read_from"] or bool(w.pop("read_problem", None))
    w["read_from"] = newest
    if fresh:
      kept = await self.readable(fresh, await self.access())
      kept = [m for m in kept if not self.state.thread_is_quiet(channel, m.get("thread_ts") or m["ts"])]
      if kept:
        w["buffer"] = core.merge_waiting(w["buffer"], kept)
        changed = True
    return changed

  async def still_watched(self, channel: str) -> bool:
    """Read the owner's choices again just before an offer goes out: a look can
    take a while, and switching a channel off must stop it."""
    choices = await self.owner_channel_choices()
    if choices is None:
      return False
    self.channel_choices = choices
    return channel in self.watched()

  async def owner_channel_choices(self) -> dict | None:
    def read() -> dict | None:
      status, _, payload = self.api.request(
        "GET", f"/api/storage/apps/{self.api.app_id}/{CHANNEL_OWNER_FILE}")
      if status == 404:
        return {}
      if status != 200:
        return None
      try:
        data = json.loads(payload)
      except ValueError:
        return None
      return data if isinstance(data, dict) else None
    return await asyncio.to_thread(read)

  async def refresh_channel_list(self) -> None:
    """The channels the bot is in, for the window's list."""
    found, cursor = [], ""
    for _ in range(5):
      params = {"types": "public_channel,private_channel", "exclude_archived": "true", "limit": 200}
      if cursor:
        params["cursor"] = cursor
      got = await self.slack("users.conversations", params)
      for c in got.get("channels") or []:
        found.append({"id": c.get("id"), "name": c.get("name") or c.get("id"),
                      "private": bool(c.get("is_private"))})
      cursor = (got.get("response_metadata") or {}).get("next_cursor") or ""
      if not cursor:
        break
    self.state.data["channel_list"] = sorted(found, key=lambda c: c["name"])
    self._listed_at = time.time()

  async def publish_channels(self) -> None:
    watch = {}
    for cid, w in self.state.data["watch"].items():
      _, gap, per_day = core.PACES[core.channel_pace(self.channel_choices, cid)]
      watch[cid] = {"waiting": len(w.get("buffer") or []), "looks": w.get("looks", 0),
                    "looks_per_day": per_day, "gap_minutes": gap // 60,
                    "offers": w.get("offers", 0), "review_offers": w.get("review_offers", 0),
                    "day": w.get("day"),
                    "last_look": w.get("last_look", 0), "last": w.get("last") or {},
                    "looking": bool(w.get("pending"))}
    notes = {cid: {"where": self.state.data["note_where"].get(cid, ""), "notes": items}
             for cid, items in self.state.data["notes"].items() if items}
    people = {uid: {"name": p.get("name") or uid, "skills": p["skills"]}
              for uid, p in self.state.data["personal"].items() if p.get("skills")}
    running = bool(self.learn_task and not self.learn_task.done())
    learn = {cid: {"read_from": e.get("read_from"), "last_run": e.get("last_run", 0),
                   "more": bool(e.get("more")), "failed": bool(e.get("failed")),
                   "learning": bool(e.get("pending")) or (running and self.learning == cid),
                   "last": e.get("last") or {}}
             for cid, e in self.state.data["learn"].items()}
    await asyncio.to_thread(
      self.api.request, "PUT", f"/api/storage/apps/{self.api.app_id}/{CHANNELS_FILE}",
      {"channels": self.state.data.get("channel_list") or [], "notes": notes, "watch": watch,
       "people": people, "learn": learn,
       "learn_limits": {"backfill_days": kb.BACKFILL_SECONDS // 86400,
                        "every_hours": kb.EVERY_SECONDS // 3600},
       "limits": {"offers_per_day": core.MAX_OFFERS_PER_DAY,
                  "review_offers_per_day": core.MAX_REVIEW_OFFERS_PER_DAY},
       "updated_at": int(time.time())})

  # Release posts ------------------------------------------------------------------

  async def owner_release_choices(self) -> dict | None:
    def read() -> dict | None:
      status, _, payload = self.api.request(
        "GET", f"/api/storage/apps/{self.api.app_id}/{RELEASES_OWNER_FILE}")
      if status == 404:
        return {}
      if status != 200:
        return None
      try:
        data = json.loads(payload)
      except ValueError:
        return None
      return data if isinstance(data, dict) else None
    return await asyncio.to_thread(read)

  async def tick_releases(self, now: float | None = None, fetch=None) -> None:
    """Read each watched version endpoint and post once when its commit changes."""
    now = now or time.time()
    owner = await self.owner_release_choices()
    if owner is None:  # storage unreachable: keep what we know
      return
    watches = core.release_watches(owner)
    seen = self.state.data["releases"]
    for gone in set(seen) - {w["id"] for w in watches}:
      seen.pop(gone)
    for w in watches:
      r = seen.setdefault(w["id"], {})
      r["checked_at"] = int(now)
      try:
        live = await asyncio.to_thread(fetch or fetch_version, w["url"])
      except Exception as exc:  # noqa: BLE001 - a site down for a moment is retried
        self.release_problem(w, r, f"Couldn't read {w['url']}: {str(exc)[:120]}")
        continue
      if live is None:
        self.release_problem(w, r, f"{w['url']} didn't report a commit.")
        continue
      if not r.get("sha"):  # first read: note it, never announce old news
        r["sha"] = live["sha"]
        r["history"] = [live["sha"]]
        r.pop("problem", None)
        continue
      if live["sha"] == r["sha"]:
        r.pop("problem", None)
        continue
      history = r.get("history") or [r["sha"]]
      again = live["sha"] in history
      try:
        await self.slack("chat.postMessage", {
          "channel": w["channel"], "text": core.release_post(w["name"], live, r["sha"], again),
          "unfurl_links": False, "unfurl_media": False}, as_json=True)
      except SlackError as exc:
        reason = str(exc)
        if "not_in_channel" in reason or "channel_not_found" in reason:
          reason = "The bot isn't in that channel. Invite it there with /invite and the bot's name."
        self.release_problem(w, r, f"Couldn't post {live['sha'][:7]}: {reason[:160]}")
        continue
      r["history"] = ([s for s in history if s != live["sha"]] + [live["sha"]])[-core.RELEASE_HISTORY:]
      r["last"] = {"sha": live["sha"], "before": r["sha"], "at": int(now)}
      r["sha"], r["posted_at"] = live["sha"], int(now)
      r.pop("problem", None)
      self.state.log(outcome="release posted", detail=f"{w['name']} {live['sha'][:7]}")
    self.state.save()
    await self.publish_releases(watches)

  def release_problem(self, watch: dict, seen: dict, problem: str) -> None:
    if seen.get("problem") != problem:  # log a new problem once, not every tick
      self.state.log(outcome="release watch problem", detail=f"{watch['name']}: {problem}")
    seen["problem"] = problem

  async def tell_owner_hold(self, thread: dict, chat: dict, hold: dict | None) -> None:
    """Link to the open owner-only card; update the notice when it closes.

    Keep the existing persisted keys so a job restart can still settle notices
    posted by the previous version. Möbius itself sends the owner's push.
    """
    notice = thread.get("google_notice")
    if notice and chat.get("pending_question_id") != notice["question_id"]:
      text = core.owner_hold_closed_text(notice, core.owner_hold_answer(chat, notice["question_id"]))
      if notice.get("ts"):
        try:
          await self.slack("chat.update", {
            "channel": thread["channel"], "ts": notice["ts"], "text": core.fallback_text(text),
            "blocks": [{"type": "markdown", "text": text}],
          }, as_json=True)
        except Exception as exc:  # noqa: BLE001 - a closed card's notice is best-effort
          detail = str(exc)[:200] if isinstance(exc, SlackError) else type(exc).__name__
          self.state.log(where=thread["channel"], outcome="approval update failed", detail=detail)
      thread.pop("google_notice")
      self.state.save()

    told = thread.setdefault("google_holds", [])
    if not hold or hold["question_id"] in told:
      return
    text = core.owner_hold_text(hold) + self.approval_link_suffix(thread["chat_id"])
    fallback = core.fallback_text(text)
    if link := self.chat_link(thread["chat_id"]):
      fallback += f" <{link}|Open approval in Möbius>"
    try:
      sent = await self.slack("chat.postMessage", {
        "channel": thread["channel"], "thread_ts": thread["thread_ts"], "text": fallback,
        "blocks": [{"type": "markdown", "text": text}], "unfurl_links": False,
      }, as_json=True)
    except SlackError as exc:
      self.state.log(where=thread["channel"], outcome="approval notice failed", detail=str(exc)[:200])
      code = str(exc).removeprefix("chat.postMessage: ")
      if code not in {"not_in_channel", "channel_not_found", "is_archived"}:
        return  # try again on the next poll while the approval is open
      # Repeating this post won't make the thread reachable for this card.
    else:
      thread["google_notice"] = {**hold, "ts": (sent or {}).get("ts", "")}
    told.append(hold["question_id"])
    del told[:-20]
    self.state.save()

  async def publish_releases(self, watches: list[dict]) -> None:
    names = {c["id"]: c["name"] for c in self.state.data.get("channel_list") or []}
    items = []
    for w in watches:
      r = self.state.data["releases"].get(w["id"]) or {}
      items.append({**w, "where": f"#{names[w['channel']]}" if w["channel"] in names else "",
                    "sha": r.get("sha", ""), "checked_at": r.get("checked_at", 0),
                    "posted_at": r.get("posted_at", 0), "last": r.get("last") or {},
                    "problem": r.get("problem", "")})
    await asyncio.to_thread(
      self.api.request, "PUT", f"/api/storage/apps/{self.api.app_id}/{RELEASES_FILE}",
      {"watches": items, "every_minutes": core.RELEASE_TICK_SECONDS // 60,
       "updated_at": int(time.time())})

  async def tick_watch(self, now: float | None = None) -> None:
    """Apply the owner's channel choices, then start every look now due."""
    choices = await self.owner_channel_choices()
    if choices is None:
      return  # can't tell which channels the owner watches: read nothing this round
    self.channel_choices = choices
    changed = False
    deleted = set(choices.get("deleted_notes") or [])
    for cid, items in self.state.data["notes"].items():
      kept = [n for n in items if n["id"] not in deleted]
      if len(kept) != len(items):
        self.state.data["notes"][cid] = kept
        changed = True
    # Writing a file awaits, and a first personal skill saved meanwhile would
    # change the dict mid-loop, so loop over a copy.
    for uid, person in list(self.state.data["personal"].items()):
      skills = person.get("skills") or []
      kept = [n for n in skills if n["id"] not in deleted]
      if len(kept) != len(skills):
        person["skills"] = kept
        changed = True
        await self.write_personal_file(uid)
    watched = self.watched()
    for cid, w in self.state.data["watch"].items():
      if cid not in watched and (w.get("buffer") or w.get("read_from") or w.get("pending")):
        task = self.look_tasks.pop(cid, None)
        if task and not task.done():
          task.cancel()  # a look under way never posts its offer
        w["buffer"] = []  # switched off: forget what was waiting, and start
        w.pop("read_from", None)  # from the moment it's next switched on
        w.pop("pending", None)
        changed = True
    if time.time() - self._listed_at > CHANNEL_LIST_SECONDS:
      try:
        await self.refresh_channel_list()
        changed = True
      except SlackError as exc:
        self.state.log(outcome="error", detail=f"listing channels: {str(exc)[:150]}")
        self._listed_at = time.time()
    now = time.time() if now is None else now
    for cid in watched:
      task = self.look_tasks.get(cid)
      if task and not task.done():
        continue
      w = self.watch_state(cid)
      if not w.get("pending"):
        changed = await self.read_new(cid, now) or changed
      pace = core.channel_pace(choices, cid)
      if w.get("pending") or core.look_due(w["buffer"], float(w.get("last_look") or 0), w["looks"], now, pace):
        self.look_tasks[cid] = asyncio.create_task(self.run_look(cid))
        changed = True
    if changed:
      self.state.save()
      await self.publish_channels()

  def offered_prs(self, channel: str) -> dict:
    """The pull requests a review was already offered for in this channel."""
    return self.state.data["offered_prs"].get(channel) or {}

  def remember_offered_pr(self, channel: str, pr: str) -> None:
    prs = self.state.data["offered_prs"].setdefault(channel, {})
    prs[pr] = int(time.time())
    for old in sorted(prs, key=prs.get)[:max(0, len(prs) - core.MAX_OFFERED_PRS)]:
      prs.pop(old)

  async def run_look(self, channel: str) -> None:
    """Read a watched channel's new messages and offer help if it is clearly useful."""
    w = self.watch_state(channel)
    record: dict = {}
    where = await self.where(core.Incoming(team="", channel=channel, channel_type="channel",
                                           user="", text="", ts="", thread_ts="", mentioned=False))
    try:
      if not w.get("pending"):
        batch = w["buffer"]
        w["buffer"] = []
        w["last_look"] = time.time()
        w["looks"] = w.get("looks", 0) + 1
        since = int(time.time() * 1000) - 1000
        names = await self.names_for(batch)
        review_bot = self.review_bot is True
        started = await self.start_chat({
          "scope": f"watch:{channel}:{since}", "scope_label": f"{where} · watching",
          "title": f"Watching {where}"[:80], "system_prompt": core.watch_system_prompt(
            where, core.notes_for(self.notes(channel), core.WATCHING), review_bot,
            await self.shared_skills(), self.api.slug),
          "owner_visible": False, "cid": str(uuid.uuid4()),
          "content": core.watch_request(
            batch, names, self.bot_user, core.MAX_OFFERS_PER_DAY - w.get("offers", 0),
            await self.zones_for(batch),
            review_offers_left=(core.MAX_REVIEW_OFFERS_PER_DAY - w.get("review_offers", 0)
                                if review_bot else None),
            offered_prs=list(self.offered_prs(channel))),
        }, core.LIMITED, access=core.watch_access(self.api.slug))
        if not started.get("chat_id"):
          raise ScheduleProblem("Möbius couldn't start the look.")
        w["pending"] = {"chat_id": started["chat_id"], "since": since, "started": time.time(),
                        "review_bot": review_bot,
                        "messages": [{"ts": m["ts"], "thread_ts": m.get("thread_ts") or m["ts"],
                                      "user": m.get("user") or "", "text": (m.get("text") or "")[:300]}
                                     for m in batch]}
        self.state.save()
      pending = w["pending"]
      record["chat_id"] = pending["chat_id"]
      text = await self.scheduled_text(pending)
      await self.apply_note_blocks(channel, text, where, "watching", core.WATCHING)
      threads = {m["ts"]: m["thread_ts"] for m in pending.get("messages") or []}
      offer = core.parse_offer(text, set(threads))
      pr = offer[2] if offer else ""
      if offer is None:
        record["outcome"] = "nothing to add"
      elif pr and not pending.get("review_bot"):
        record.update(outcome="offer dropped", detail="Review Bot isn't installed here")
      elif pr and pr in self.offered_prs(channel):
        record.update(outcome="offer dropped", detail=f"a review of {pr} was already offered here")
      elif pr and w.get("review_offers", 0) >= core.MAX_REVIEW_OFFERS_PER_DAY:
        record["outcome"] = "review offer held back (daily limit)"
      elif not pr and w.get("offers", 0) >= core.MAX_OFFERS_PER_DAY:
        record["outcome"] = "offer held back (daily limit)"
      elif not await self.still_watched(channel):
        record.update(outcome="offer dropped", detail="reading along was switched off")
      elif self.state.thread_is_quiet(channel, threads[offer[0]]):
        record.update(outcome="offer dropped", detail="this thread is quiet")
      else:
        thread_ts = threads[offer[0]]
        await self.post(channel, thread_ts, offer[1] + core.OFFER_FOOTER)
        self.state.invite_replies(self.team_id, channel, thread_ts)
        if pr:
          self.remember_offered_pr(channel, pr)
          w["review_offers"] = w.get("review_offers", 0) + 1
          record["outcome"] = "offered a review"
        else:
          w["offers"] = w.get("offers", 0) + 1
          record["outcome"] = "offered help"
        record["detail"] = core.fallback_text(offer[1])
      tickets = core.parse_tickets(text, set(threads),
                                   min(core.MAX_TICKETS_PER_LOOK, core.MAX_TICKETS_PER_DAY - w.get("tickets", 0)))
      if tickets and await self.still_watched(channel):
        posted = await self.suggest_tickets(channel, where, tickets, pending.get("messages") or [])
        w["tickets"] = w.get("tickets", 0) + posted
        if posted:
          record["tickets"] = posted
          if record["outcome"] == "nothing to add":
            record.update(outcome="suggested tickets", detail=f"{posted} ticket{'s' if posted > 1 else ''}")
    except asyncio.CancelledError:
      raise  # handing over: the next run finishes this look
    except LimitUnavailable:
      record.update(outcome="failed", detail="this Möbius can't confine a watching look yet")
    except ScheduleProblem as exc:
      record.update(outcome="failed", detail=str(exc).replace("write the post", "finish the look")
                    .replace("writing the post", "finishing the look"))
    except SlackError as exc:
      record.update(outcome="failed", detail=f"Slack refused the offer ({str(exc)[:150]}).")
    except Exception as exc:  # noqa: BLE001 - recorded for the owner, never fatal
      record.update(outcome="failed", detail=f"{type(exc).__name__}: {str(exc)[:150]}")
    record["at"] = int(time.time())
    w.pop("pending", None)
    w["last"] = record
    self.note_spend(record.get("chat_id"), "reading")
    self.state.log(where=where, chat_id=record.get("chat_id"), outcome=f"watching: {record['outcome']}",
                   detail=record.get("detail", ""))
    self.state.save()
    await self.publish_channels()

  async def suggest_tickets(self, channel: str, where: str, tickets: list, messages: list) -> int:
    """Post each ticket a look suggested in its message's thread with the
    Approve and Decline buttons. Nothing is created until someone with Full
    access approves; then a fresh full-access chat creates the card."""
    by_ts = {m["ts"]: m for m in messages}
    suggestions = self.state.data["suggestions"]
    posted = 0
    for t in tickets:
      m = by_ts.get(t["reply_to"]) or {}
      author = ""
      if m.get("user"):
        try:
          author = core.display_name(await self.user(m["user"]))
        except SlackError:
          author = ""
      item = {"id": "s" + uuid.uuid4().hex[:12],
              "action": core.ticket_action(t, where, author, m.get("text") or ""),
              "why": "Looks like an action item.", "status": "pending",
              "asked_at": int(time.time()), "fresh": True, "where": where,
              "channel": channel, "thread_ts": m.get("thread_ts") or t["reply_to"],
              "message_ts": t["reply_to"], "message_user": m.get("user") or ""}
      item["scope"] = f"ticket:{item['id']}"
      thread = {"channel": channel, "thread_ts": item["thread_ts"], "where": where}
      if self.state.thread_is_quiet(channel, item["thread_ts"]):
        continue
      await self.post_cards(thread, [(core.SUGGESTION, item)])
      if not item.get("card"):
        continue
      suggestions[item["id"]] = item
      posted += 1
      self.state.log(where=where, outcome="suggested", detail=item["action"][:200])
    if posted:
      self.prune_suggestions()
      self.state.save()
    return posted

  # Learning from channels ----------------------------------------------------------
  # Every channel the bot is in learns unless the owner switches it off: a
  # locked-down chat with no web reads what people who may use the bot wrote,
  # saves the lasting facts to the owner's Memory (a channel not shared with
  # another organisation), and may draft a shared skill, added straight away
  # and followed by Full chats only once the owner keeps it.

  async def memory_slug(self) -> str | None:
    """The installed Memory app's slug, or None without one. Looked up at
    most once an hour; when the app list can't be read, nothing goes to
    Memory that run."""
    if time.time() - self._memory_at < MEMORY_LOOKUP_SECONDS:
      return self._memory
    try:
      apps = await asyncio.to_thread(self.api.json, "GET", "/api/apps/")
    except Exception as exc:  # noqa: BLE001 - learning goes on without Memory
      self.state.log(outcome="error", detail=f"finding the Memory app: {str(exc)[:150]}")
      return None
    self._memory, self._memory_at = kb.memory_slug(apps), time.time()
    return self._memory

  def learn_entry(self, channel: str) -> dict:
    return self.state.data["learn"].setdefault(channel, {})

  async def tick_learning(self, now: float | None = None) -> None:
    """Apply the owner's learning switches and skill-draft decisions, then
    start the next channel that is due, one at a time."""
    now = time.time() if now is None else now
    choices = await self.owner_channel_choices()
    if choices is None:
      return  # can't tell which channels the owner switched off: learn nothing this round
    off = kb.learning_off(choices)
    listed = [c["id"] for c in self.state.data.get("channel_list") or []]
    changed = False
    for cid in list(self.state.data["learn"]):
      if cid in off or cid not in listed:
        if self.learning == cid and self.learn_task and not self.learn_task.done():
          self.learn_task.cancel()  # switched off: what it was reading is never saved
        self.state.data["learn"].pop(cid)  # switched on again, it reads back 30 days
        changed = True
    changed = await self.settle_drafts(now) or changed
    channels = [cid for cid in listed if cid not in off]
    for cid in channels:
      entry = self.learn_entry(cid)
      if not entry.get("read_from"):
        entry["read_from"] = f"{now - kb.BACKFILL_SECONDS:.6f}"
        changed = True
    if not (self.learn_task and not self.learn_task.done()):
      pick = kb.next_due(self.state.data["learn"], channels, now)
      if pick:
        self.learning = pick
        self.learn_task = asyncio.create_task(self.run_learning(pick))
        changed = True
    if changed:
      self.state.save()
      await self.publish_channels()

  def channel_info(self, channel: str) -> dict:
    return next((c for c in self.state.data.get("channel_list") or [] if c["id"] == channel),
                {"id": channel, "name": channel, "private": True})

  async def run_learning(self, channel: str) -> None:
    """Read one stretch of a channel and keep what is worth knowing."""
    entry = self.learn_entry(channel)
    info = self.channel_info(channel)
    where = f"#{info.get('name') or channel}"
    record: dict = {}
    try:
      if not entry.get("pending"):
        pending = await self.start_learning(channel, where, bool(info.get("private", True)), entry)
        if not pending.get("chat_id"):
          entry.update(read_from=pending["upto"], more=pending["more"], failed=False, last_run=time.time())
          record["outcome"] = "nothing new"
          raise _Done()
        entry["pending"] = pending
        self.state.save()
        await self.publish_channels()
      pending = entry["pending"]
      record["chat_id"] = pending["chat_id"]
      text = await self.scheduled_text(pending)
      saved = kb.saved_count(text) if pending.get("memory") else 0
      taken = {s["title"] for s in await self.shared_skills()} | {s["name"] for s in await self.shared_skills()}
      taken |= {d["title"] for d in self.state.data["drafts"].values() if d.get("status") in ("pending", "added")}
      taken |= set(kb.dismissed_titles(self.state.data["drafts"], channel))
      drafts = kb.parse_drafts(text, taken)
      added = await self.add_learned_skills(channel, where, drafts) if drafts else 0
      entry.update(read_from=pending["upto"], more=pending["more"], failed=False, last_run=time.time())
      parts = []
      if saved:
        parts.append(f"{saved} fact{'s' if saved > 1 else ''} saved to Memory")
      if added:
        parts.append(f"{added} skill{'s' if added > 1 else ''} added")
      record.update(outcome="learned" if parts else "nothing new", detail=", ".join(parts))
    except _Done:
      pass
    except asyncio.CancelledError:
      raise  # handing over, or switched off: the next run settles it
    except LimitUnavailable:
      entry.update(failed=True, last_run=time.time())
      record.update(outcome="failed", detail="this Möbius can't confine a learning chat yet")
    except ScheduleProblem as exc:
      entry.update(failed=True, last_run=time.time())
      record.update(outcome="failed", detail=str(exc).replace("write the post", "finish learning")
                    .replace("writing the post", "finishing"))
    except Exception as exc:  # noqa: BLE001 - recorded for the owner, never fatal
      entry.update(failed=True, last_run=time.time())
      record.update(outcome="failed", detail=f"{type(exc).__name__}: {str(exc)[:150]}")
    record["at"] = int(time.time())
    entry.pop("pending", None)
    entry["last"] = record
    self.learning = ""
    self.note_spend(record.get("chat_id"), "learning")
    if record["outcome"] != "nothing new" or record.get("chat_id"):
      self.state.log(where=where, chat_id=record.get("chat_id"), outcome=f"learning: {record['outcome']}",
                     detail=record.get("detail", ""))
    self.state.save()
    await self.publish_channels()

  async def start_learning(self, channel: str, where: str, private: bool, entry: dict) -> dict:
    """Read the next stretch since the bookmark and start a learning chat
    for it. Without anything to read, only where the bookmark moves to."""
    decisions = await self.access()
    if decisions is None:
      raise ScheduleProblem("Möbius couldn't read who may use the bot.")
    now = time.time()
    until = kb.read_until(now)
    end = float(entry.get("read_from") or now - kb.BACKFILL_SECONDS)
    taken, more_here = [], False
    while not taken and end < until - 60:  # a quiet stretch is passed over in the same run
      start, end = end, float(kb.window(f"{end:.6f}", now))
      messages, whole = await self.channel_history(channel, start, end)
      while not whole and end - start > kb.MIN_WINDOW_SECONDS:
        # Slack returns the newest first: a stretch too busy to fetch whole is
        # halved until it fits, so the oldest messages are never skipped.
        end = start + max((end - start) / 2, kb.MIN_WINDOW_SECONDS)
        messages, whole = await self.channel_history(channel, start, end)
      usable = await self.readable(kb.learnable(messages, self.bot_user), decisions)
      taken, more_here = kb.chunk(usable)
    upto = taken[-1]["ts"] if more_here else f"{end:.6f}"
    more = more_here or end < until - 60
    if not taken:
      return {"upto": upto, "more": more}
    lines, threads, used = [], 0, 0
    for m in taken:
      replies = []
      if m.get("reply_count") and threads < kb.MAX_THREADS and used < kb.CHUNK_CHARS * 1.5:
        threads += 1
        try:
          got = await self.slack("conversations.replies", {"channel": channel, "ts": m["ts"],
                                                            "limit": kb.MAX_REPLIES})
          replies = [r for r in kb.learnable(got.get("messages") or [], self.bot_user)
                     if r.get("ts") != m["ts"]]
          replies = await self.readable(replies, decisions)
        except SlackError:
          replies = []
      m["_replies"] = replies
      used += len(m.get("text") or "") + sum(len(r.get("text") or "") for r in replies)
    names = await self.names_for(taken + [r for m in taken for r in m["_replies"]])
    for m in taken:
      lines.append(core.message_line(m, names, self.bot_user, with_ts=True))
      lines += ["    ↳ " + core.message_line(r, names, self.bot_user, with_ts=True) for r in m.pop("_replies")]
    waiting = [d["title"] for d in self.state.data["drafts"].values() if d.get("status") in ("pending", "added")]
    # Memory can't limit who reads a fact, so a channel shared with another
    # organisation never feeds it: its run only drafts skills.
    memory = await self.memory_slug() if await self.internal(channel) else None
    since = int(time.time() * 1000) - 1000
    started = await self.start_chat({
      "scope": f"learn:{channel}:{since}", "scope_label": f"{where} · learning",
      "title": f"Learning from {where}"[:80],
      "system_prompt": kb.learn_system_prompt(
        where, private, await self.shared_skills(), waiting,
        kb.dismissed_titles(self.state.data["drafts"], channel),
        remember=core.tool_name(memory, "remember") if memory else None),
      "owner_visible": False, "cid": str(uuid.uuid4()),
      "content": kb.learn_request(lines, start, float(taken[-1]["ts"]) if more_here else end, more),
    }, core.LIMITED, access=kb.learn_access(memory))
    if not started.get("chat_id"):
      raise ScheduleProblem("Möbius couldn't start the learning chat.")
    return {"chat_id": started["chat_id"], "since": since, "started": time.time(),
            "upto": upto, "more": more, "messages": len(taken), "memory": bool(memory)}

  async def channel_history(self, channel: str, start: float, end: float) -> tuple[list, bool]:
    """A channel's messages between two moments, and whether that is all of
    them (False when there were more than the pages one run fetches)."""
    messages, cursor = [], ""
    for _ in range(kb.FETCH_PAGES):
      params = {"channel": channel, "oldest": f"{start:.6f}", "latest": f"{end:.6f}",
                "inclusive": "false", "limit": 200}
      if cursor:
        params["cursor"] = cursor
      got = await self.slack("conversations.history", params)
      messages += got.get("messages") or []
      cursor = (got.get("response_metadata") or {}).get("next_cursor") or ""
      if not got.get("has_more") or not cursor:
        return messages, True
    return messages, False

  async def add_learned_skills(self, channel: str, where: str, drafts: list) -> int:
    """Add each drafted skill straight away as a learned shared skill, with
    no card, like an AI coworker writing its own skills. Until the owner keeps
    it in the window only confined chats get it (core.shared_skills_for), and
    its title stays remembered so learning is told not to draft one the owner
    deleted again. One that can't be saved is left out, to be drafted again
    by a later run."""
    now = int(time.time())
    added = 0
    for d in drafts:
      did = "d" + uuid.uuid4().hex[:12]
      draft = {**d, "id": did, "channel": channel, "where": where, "asked_at": now}
      try:
        draft["skill"] = await self.add_shared_skill(draft, auto=True)
      except Exception as exc:  # noqa: BLE001 - drafted again by a later run
        self.state.log(where=where, outcome="skill not added", detail=f"{d['title'][:120]}: {str(exc)[:150]}")
        continue
      draft.update(status="added", auto=True, decided_at=now, decided_by="")
      self.state.data["drafts"][did] = draft
      self.state.log(where=where, outcome="skill added automatically", detail=d["title"][:200])
      added += 1
    self.state.save()
    await self.publish_drafts()
    return added

  async def settle_draft(self, did: str, add: bool, by: str = "") -> None:
    """Add a drafted skill to the shared skills, or dismiss it. ``by`` is who
    pressed in Slack; empty when the owner decided in the window."""
    draft = self.state.data["drafts"].get(did)
    if not draft or draft.get("status") != "pending":
      return
    if add:
      draft["skill"] = await self.add_shared_skill(draft)
    draft.update(status="added" if add else "dismissed", decided_at=int(time.time()), decided_by=by)
    self.state.log(where=draft.get("where"), outcome=f"skill {draft['status']}" + (f" by {by}" if by else ""),
                   detail=draft["title"][:200])
    self.state.save()
    await self.publish_drafts()

  async def add_shared_skill(self, draft: dict, auto: bool = False) -> str:
    """Write the draft as a new shared skill file, never over one that exists.
    A file with exactly this text is this draft, written by an earlier try
    whose answer was lost: it is used, not copied under another name."""
    self._shared_at = 0.0
    text = kb.learned_skill_markdown(draft, auto).encode()
    listed = {s["name"] for s in await self.shared_skills()}
    for name in kb.skill_file_names(draft["title"]):
      path = f"/api/storage/apps/{self.api.app_id}/{core.SHARED_SKILLS_DIR}/{name}.md"
      if name not in listed:
        status, _, payload = await asyncio.to_thread(
          self.api.request, "PUT", path, raw=text, content_type="text/markdown; charset=utf-8",
          headers={"If-None-Match": "*"})
        if status < 400:
          self._shared_at = 0.0
          return name
        if status != 412:
          raise RuntimeError(f"saving the skill -> {status}: {payload[:150]!r}")
      status, _, existing = await asyncio.to_thread(self.api.request, "GET", path)
      if status == 200 and existing == text:
        self._shared_at = 0.0
        return name
    raise RuntimeError("couldn't find a free name for the skill")

  async def owner_draft_choices(self) -> dict | None:
    def read() -> dict | None:
      status, _, payload = self.api.request(
        "GET", f"/api/storage/apps/{self.api.app_id}/{kb.DRAFTS_OWNER_FILE}")
      if status == 404:
        return {}
      if status != 200:
        return None
      try:
        data = json.loads(payload)
      except ValueError:
        return None
      return data if isinstance(data, dict) else None
    return await asyncio.to_thread(read)

  async def settle_drafts(self, now: float) -> bool:
    """Carry out the owner's Add and Dismiss from the window, and let drafts
    nobody answered expire with their cards."""
    pending = {did: d for did, d in self.state.data["drafts"].items() if d.get("status") == "pending"}
    if not pending:
      return False
    choices = await self.owner_draft_choices()
    decisions = (choices or {}).get("decisions") or {}
    changed = False
    for did, draft in pending.items():
      item = self.state.data["suggestions"].get(draft.get("suggestion") or "")
      verdict = decisions.get(did)
      if verdict in ("add", "dismiss"):
        try:
          await self.settle_draft(did, verdict == "add")
        except Exception as exc:  # noqa: BLE001 - tried again next round
          self.state.log(where=draft.get("where"), outcome="skill not added", detail=str(exc)[:200])
          continue
        if item and item.get("status") == "pending":
          item.update(status="approved" if verdict == "add" else "declined", decided_at=int(now))
          await self.close_card(core.SUGGESTION, item)
        changed = True
      elif now - float(draft.get("asked_at") or 0) > core.SUGGESTION_EXPIRE_SECONDS:
        draft["status"] = "expired"
        if item and item.get("status") == "pending":
          item["status"] = "expired"
          await self.close_card(core.SUGGESTION, item)
        changed = True
    if changed:
      self.state.save()
      await self.publish_drafts()
    return changed

  async def publish_drafts(self) -> None:
    """The window's copy: every draft waiting, and the newest decided."""
    drafts = self.state.data["drafts"]
    decided = sorted((d for d in drafts.values() if d.get("status") != "pending"),
                     key=lambda d: d.get("decided_at") or d.get("asked_at") or 0, reverse=True)
    dismissed = kb.drafts_to_keep_short(drafts)
    for old in decided[50:]:
      if old["id"] in dismissed:
        old.pop("body", None)  # kept by title only, so it isn't suggested again
      else:
        drafts.pop(old["id"], None)
    shown = [d for d in drafts.values() if d.get("status") == "pending"] + decided[:20]
    await asyncio.to_thread(
      self.api.request, "PUT", f"/api/storage/apps/{self.api.app_id}/{kb.DRAFTS_FILE}",
      {"drafts": [{k: d.get(k) for k in ("id", "title", "when", "body", "where", "channel", "status",
                                         "asked_at", "decided_at", "decided_by", "skill", "auto")} for d in shown],
       "updated_at": int(time.time())})


# Status shown in the app's window --------------------------------------------

def fetch_version(url: str) -> dict | None:
  """What a site's public version endpoint says is live (None: not a version)."""
  req = urllib.request.Request(url, headers={"User-Agent": RELEASE_USER_AGENT,
                                             "Accept": "application/json"})
  with urllib.request.urlopen(req, timeout=20) as res:
    return core.live_version(res.read(256 * 1024))


def running_version() -> str:
  """The version of the code this job is actually running (its own manifest)."""
  try:
    return json.loads((Path(__file__).resolve().parent / "mobius.json").read_text()).get("version", "")
  except (OSError, ValueError):
    return ""


VERSION = running_version()


def write_status(api: Mobius, bridge: Bridge | None, **status) -> None:
  status["updated_at"] = int(time.time())
  status["version"] = VERSION
  if bridge is not None:
    # key: what the bot answers with, so the window never replaces that sign-in (CreateApp.jsx).
    # app: the Slack app's id, which Settings offers to delete.
    # app: only once the socket's app is shown to be the bot key's, so the
    # window never takes the key and an unconfirmed app for one pair.
    status.setdefault("bot", {"name": bridge.bot_name, "team": bridge.team_name, "key": api.bot_key,
                              "app": bridge.verified_app, "verified": bool(bridge.verified_app)})
    status["threads"] = len(bridge.state.threads)
    if bridge.state.data.get("confine_unavailable_at"):
      status["confinement"] = "unavailable"
    status["activity"] = bridge.state.data["activity"][:ACTIVITY_KEEP]
    status["usage"] = bridge.state.data["usage"]
  try:
    api.request("PUT", f"/api/storage/apps/{api.app_id}/status.json", status)
  except Exception:  # noqa: BLE001 - the window is informational
    pass


async def socket_loop(bridge: Bridge, deadline: float, connect=None) -> None:
  """Hold the Socket Mode connection, reconnecting until the run's deadline."""
  if connect is None:
    from websockets.asyncio.client import connect  # noqa: PLW0621
  backoff = 1
  while time.time() < deadline:
    try:
      opened = await bridge.slack("apps.connections.open", key=APP_KEY)
      async with connect(opened["url"], ping_interval=30, open_timeout=20,
                         max_size=4 * 1024 * 1024) as ws:
        backoff = 1
        while time.time() < deadline:
          try:
            raw = await asyncio.wait_for(ws.recv(), timeout=max(1, deadline - time.time()))
          except asyncio.TimeoutError:
            return
          envelope = json.loads(raw)
          if envelope.get("envelope_id"):
            await ws.send(json.dumps({"envelope_id": envelope["envelope_id"]}))
          kind = envelope.get("type")
          if kind == "hello":
            app = hello_app(envelope)
            if app and app != bridge.state.data.get("slack_app"):
              bridge.state.data["slack_app"] = app
              bridge.state.save()
            if app and app != bridge.bot_app:
              bridge.verified_app = ""
              raise AppMismatch(APP_MISMATCH)
            if app:
              bridge.verified_app = app
            bridge.status = {"state": "connected", "since": int(time.time())}
            await asyncio.to_thread(write_status, bridge.api, bridge, **bridge.status)
          elif kind == "disconnect":
            break
          elif kind in ("events_api", "interactive") and not bridge.verified_app:
            bridge.state.log(outcome="refused", detail="the Slack app this socket belongs to isn't confirmed yet")
          elif kind in ("events_api", "interactive"):
            handler = bridge.on_event if kind == "events_api" else bridge.on_click
            task = asyncio.create_task(guard(bridge, envelope.get("payload") or {}, handler))
            bridge.inflight.add(task)
            task.add_done_callback(bridge.inflight.discard)
    except (VaultDenied, AppMismatch):
      raise
    except SlackError as exc:
      if dead_token(exc):  # its Slack app was deleted, say: reconnecting can't help
        raise
      bridge.status = {"state": "reconnecting", "detail": str(exc)[:200]}
      write_status(bridge.api, bridge, **bridge.status)
      await asyncio.sleep(min(backoff, 60))
      backoff *= 2
    except Exception as exc:  # noqa: BLE001 - reconnect after any socket failure
      bridge.status = {"state": "reconnecting", "detail": str(exc)[:200]}
      write_status(bridge.api, bridge, **bridge.status)
      await asyncio.sleep(min(backoff, 60))
      backoff *= 2


async def watch_setup(bridge: Bridge, start) -> None:
  """Return once the window's Slack setup changes from ``start`` (see
  Mobius.setup_marks): a new app added to Slack, signed in, deleted, or a
  token newly allowed. The run then ends and the next one, a minute later,
  connects with the new setup and greets whoever added it, instead of the
  old connection holding on until the run's end. A read that fails is
  skipped; with no ``start`` the first good read becomes it."""
  while True:
    await asyncio.sleep(SETUP_POLL_SECONDS)
    try:
      now = await asyncio.to_thread(bridge.api.setup_marks)
    except Exception:  # noqa: BLE001 - can't tell: look again next round
      continue
    if start is None:
      start = now
    elif now != start:
      return


def applied_version(api) -> str | None:
  """Which accepted copy of the app's code Möbius starts jobs from now, or None
  when it can't be read. A run keeps the copy it started with, and a file
  merely saved mid-edit never changes this: only an applied version does."""
  try:
    status, _, payload = api.request("GET", f"/api/apps/{api.app_id}/job-context", timeout=15)
    found = json.loads(payload).get("runtime_dir") if status == 200 else None
  except Exception:  # noqa: BLE001 - unknown: never a reason to hand over
    return None
  return found if isinstance(found, str) and found else None


async def watch_update(bridge: Bridge, start: str | None) -> None:
  """Return once a newer version of the app is applied, so the next run, a
  minute later, runs the new code instead of this one holding on to the old
  code until the run's end. A read that fails is skipped."""
  while True:
    await asyncio.sleep(SETUP_POLL_SECONDS)
    now = await asyncio.to_thread(applied_version, bridge.api)
    if start is None:
      start = now
    elif now is not None and now != start:
      return


async def hold(bridge: Bridge, deadline: float, setup, connect=None, version: str | None = None) -> str:
  """Hold the Socket Mode connection until the run's deadline (""), until the
  window's Slack setup changes ("setup"), or until a newer version of the app
  is applied ("update"). The socket's own errors raise."""
  socket = asyncio.create_task(socket_loop(bridge, deadline, connect))
  watchers = {asyncio.create_task(watch_setup(bridge, setup)): "setup",
              asyncio.create_task(watch_update(bridge, version)): "update"}
  try:
    await asyncio.wait({socket, *watchers}, return_when=asyncio.FIRST_COMPLETED)
  finally:
    for task in (socket, *watchers):
      task.cancel()
    await asyncio.gather(socket, *watchers, return_exceptions=True)
  if not socket.cancelled() and socket.exception():
    raise socket.exception()
  return next((why for task, why in watchers.items() if task.done() and not task.cancelled()), "")


async def heartbeat(bridge: Bridge) -> None:
  """Refresh the window's status each minute so a stopped bridge shows as stopped."""
  while True:
    await asyncio.sleep(HEARTBEAT_SECONDS)
    if bridge.status.get("state") == "connected":
      try:
        await bridge.deliver_review_completions()
      except Exception as exc:  # a completion check must not take replies offline
        bridge.state.log(outcome="review delivery check failed", detail=str(exc)[:200])
        bridge.state.save()
    try:
      await bridge.settle_spend()
    except Exception as exc:  # noqa: BLE001 - counted on a later round
      bridge.state.log(outcome="error", detail=f"counting tokens and cost: {str(exc)[:200]}")
    await asyncio.to_thread(write_status, bridge.api, bridge, **bridge.status)


async def watch_decisions(bridge: Bridge) -> None:
  """Pass the owner's Allow/Block on to the people waiting for it."""
  while True:
    await asyncio.sleep(DECISION_POLL_SECONDS)
    try:
      await bridge.settle_requests()
    except Exception as exc:  # noqa: BLE001 - try again on the next round
      bridge.state.log(outcome="error", detail=f"settling requests: {str(exc)[:200]}")
    try:
      await bridge.settle_approvals()
    except Exception as exc:  # noqa: BLE001 - try again on the next round
      bridge.state.log(outcome="error", detail=f"settling approvals: {str(exc)[:200]}")


async def run_schedules(bridge: Bridge) -> None:
  """Post each schedule's message when it is due."""
  try:
    await bridge.publish_schedules()
  except Exception:  # noqa: BLE001 - the window's copy refreshes on the next change
    pass
  while True:
    try:
      await bridge.tick_schedules()
    except Exception as exc:  # noqa: BLE001 - try again on the next round
      bridge.state.log(outcome="error", detail=f"schedules: {str(exc)[:200]}")
    try:
      await bridge.sync_chat_list()
    except Exception as exc:  # noqa: BLE001 - try again on the next round
      bridge.state.log(outcome="error", detail=f"chat list: {str(exc)[:200]}")
    await asyncio.sleep(SCHEDULE_TICK_SECONDS)


async def watch_channels(bridge: Bridge) -> None:
  """Keep the channel list, notes and watched channels' looks going."""
  while True:
    try:
      await bridge.tick_watch()
    except Exception as exc:  # noqa: BLE001 - try again on the next round
      bridge.state.log(outcome="error", detail=f"watching: {str(exc)[:200]}")
    await asyncio.sleep(WATCH_TICK_SECONDS)


async def learn_channels(bridge: Bridge) -> None:
  """Learn from the channels the bot is in, one at a time."""
  await asyncio.sleep(20)  # let the first watch tick list the channels
  while True:
    try:
      await bridge.tick_learning()
    except Exception as exc:  # noqa: BLE001 - try again on the next round
      bridge.state.log(outcome="error", detail=f"learning: {str(exc)[:200]}")
    await asyncio.sleep(WATCH_TICK_SECONDS)


async def watch_releases(bridge: Bridge) -> None:
  """Post in the owner's chosen channel when a watched site goes live on a new commit."""
  while True:
    try:
      await bridge.tick_releases()
    except Exception as exc:  # noqa: BLE001 - try again on the next round
      bridge.state.log(outcome="error", detail=f"release posts: {str(exc)[:200]}")
    await asyncio.sleep(core.RELEASE_TICK_SECONDS)


async def guard(bridge: Bridge, payload: dict, handler=None) -> None:
  try:
    await (handler or bridge.on_event)(payload)
  except Exception as exc:  # noqa: BLE001 - one bad event never ends the bridge
    bridge.state.log(outcome="error", detail=f"{type(exc).__name__}: {str(exc)[:200]}")
    bridge.state.save()


SLACK_APP_ID = re.compile(r"A[A-Z0-9]{1,31}")


def socket_app(opened: dict) -> str:
  """The Slack app whose app-level token opened this socket: Slack names it
  in the address apps.connections.open answers (``...&app_id=A0123``)."""
  try:
    found = urllib.parse.parse_qs(urllib.parse.urlsplit(str(opened.get("url") or "")).query).get("app_id")
  except ValueError:
    return ""
  return found[0] if found and SLACK_APP_ID.fullmatch(found[0]) else ""


def hello_app(hello: dict) -> str:
  """The Slack app this socket belongs to, as its hello names it
  (connection_info.app_id). Real socket addresses carry a hashed app_id
  that socket_app rejects, so this is what tells the window which app the
  bridge answers with, and what Delete Slack app gives up the tokens of."""
  info = hello.get("connection_info")
  found = info.get("app_id") if isinstance(info, dict) else None
  return found if isinstance(found, str) and SLACK_APP_ID.fullmatch(found) else ""


async def peek_hello_app(url: str) -> str:
  """The Slack app a socket address belongs to, read from its hello on a
  short-lived connection ("" when it can't say). For a run whose remembered
  app has no sign-in: the remembered app may be gone (deleted, replaced), and
  waiting for socket_loop's hello can't correct it, since the run stops at
  the bot key check before connecting."""
  from websockets.asyncio.client import connect
  try:
    async with connect(url, open_timeout=20, max_size=4 * 1024 * 1024) as ws:
      return hello_app(json.loads(await asyncio.wait_for(ws.recv(), timeout=20)))
  except Exception:  # noqa: BLE001 - unknown: the run keeps the app it remembers
    return ""


async def run(api: Mobius, state: State, origin: str) -> int:
  bridge = Bridge(api, state, origin=origin)
  # The Slack setup this run starts from: when it changes, the run hands over (watch_setup).
  try:
    setup = await asyncio.to_thread(api.setup_marks)
  except Exception:  # noqa: BLE001 - watch_setup takes its first good read instead
    setup = None
  # The app-level token's Slack app as last seen: choosing with it before the
  # wait below needs no borrow.
  known_app = state.data.get("slack_app", "")
  bot_key = await asyncio.to_thread(api.resolve_bot_key, known_app)
  retry_at = state.data.get("key_retry_at", 0)
  # A new or renewed Add to Slack sign-in changes the bot key: try it now, not after the wait.
  choice = bot_key if api.bot_ready else f"{bot_key}?"
  # Keys just allowed in the window: try now, not after the wait.
  waiting = time.time() < retry_at and state.data.get("key_retry_bot", BOT_KEY) == choice
  if waiting and await asyncio.to_thread(api.keys_allowed_at) > retry_at - KEY_RETRY_SECONDS:
    waiting = False
  if waiting:
    # Waiting before asking the vault again; keep the window's status fresh.
    write_status(api, None, **(state.data.get("last_status") or {"state": "needs_keys"}))
    return 0
  try:
    # Proves the app key and names its Slack app, which the bot key must match.
    app_problem = None
    try:
      opened = await bridge.slack("apps.connections.open", key=APP_KEY)
      slack_app = socket_app(opened)
      if not slack_app and api.signin_other_app:
        slack_app = await peek_hello_app(str(opened.get("url") or ""))
    except (VaultDenied, SlackError) as exc:
      app_problem, slack_app = exc, ""
    if slack_app and slack_app != known_app:
      state.data["slack_app"] = slack_app
      bot_key = await asyncio.to_thread(api.resolve_bot_key, slack_app)
    choice = bot_key if api.bot_ready else f"{bot_key}?"
    try:
      await bridge.whoami()
    except VaultDenied as exc:
      # A sign-in recorded but not done yet: say that, not "paste a token".
      if bot_key == BOT_KEY and api.signin_other_app:
        raise VaultDenied(SIGNIN_OTHER_APP) from exc
      if bot_key == BOT_KEY and api.signin_key:
        raise VaultDenied(SIGNIN_NEEDED["not_signed_in"]) from exc
      raise
    if app_problem:
      raise app_problem
    if slack_app and slack_app != bridge.bot_app:
      raise AppMismatch(APP_MISMATCH)
    bridge.verified_app = slack_app or ""
  except (VaultDenied, SlackError, AppMismatch) as exc:
    code = dead_token(exc)
    status = {
      "state": "needs_keys" if isinstance(exc, VaultDenied) else "error",
      "detail": (APP_GONE.format(code=code) if code else str(exc))[:200],
    }
    state.data["key_retry_at"] = time.time() + KEY_RETRY_SECONDS
    state.data["key_retry_bot"] = choice
    state.data["last_status"] = status
    state.save()
    write_status(api, None, **status)
    return 0
  state.data.pop("key_retry_at", None)
  state.data.pop("key_retry_bot", None)
  state.data.pop("last_status", None)
  state.save()
  bridge.status = {"state": "connecting"}
  write_status(api, bridge, **bridge.status)
  bridge.resume()
  try:
    await bridge.move_dm_notes_to_personal()
  except Exception as exc:  # noqa: BLE001 - notes stay where they are until the next run
    state.log(outcome="error", detail=f"moving notes to skills: {str(exc)[:200]}")
  try:
    await bridge.adopt_refused_pressers()
  except Exception as exc:  # noqa: BLE001 - tried again next run
    state.log(outcome="error", detail=f"listing refused button presses: {str(exc)[:200]}")
  try:
    await bridge.greet_installer()
  except Exception as exc:  # noqa: BLE001 - tried again next run
    state.log(outcome="error", detail=f"greeting who added the app: {str(exc)[:200]}")
  # The app version this run's code came from: a newer one applied hands over (watch_update).
  version = await asyncio.to_thread(applied_version, api)
  beat = asyncio.create_task(heartbeat(bridge))
  decisions = asyncio.create_task(watch_decisions(bridge))
  scheduled = asyncio.create_task(run_schedules(bridge))
  watching = asyncio.create_task(watch_channels(bridge))
  releasing = asyncio.create_task(watch_releases(bridge))
  learning = asyncio.create_task(learn_channels(bridge))
  stopped = None  # the status a run that can't go on leaves for the window
  try:
    why = await hold(bridge, time.time() + RUN_SECONDS, setup, version=version)
    if why == "setup":
      state.log(outcome="reconnecting", detail="The Slack app setup changed in the window; connecting with it.")
    elif why == "update":
      state.log(outcome="reconnecting", detail="A new version of Slack Bridge was applied; reconnecting with it.")
  except VaultDenied as exc:
    stopped = {"state": "needs_keys", "detail": str(exc)[:200]}
  except SlackError as exc:  # a dead token: the next run reports it again and waits
    stopped = {"state": "error", "detail": APP_GONE.format(code=dead_token(exc))[:200]}
  except AppMismatch as exc:  # the next run chooses the bot key for the socket's app again
    stopped = {"state": "error", "detail": str(exc)[:200]}
  finally:
    beat.cancel()
    decisions.cancel()
    scheduled.cancel()
    watching.cancel()
    releasing.cancel()
    learning.cancel()
  if bridge.inflight:  # let requests already taken reach Möbius before handing over
    await asyncio.wait(bridge.inflight, timeout=60)
  if stopped:
    write_status(api, bridge, **stopped)
  else:
    write_status(api, bridge, state="restarting",
                 detail="Reconnecting with a fresh run; replies in progress continue.")
  tasks = [*bridge.watchers.values(), *bridge.schedule_tasks.values(), *bridge.look_tasks.values()]
  if bridge.learn_task:
    tasks.append(bridge.learn_task)
  for task in tasks:
    task.cancel()
  state.save()
  return 0


def main() -> int:
  app_id = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("APP_ID", "")
  api = Mobius(os.environ.get("API_BASE_URL", "http://localhost:8000"),
               os.environ["APP_TOKEN"], app_id)
  state_dir = Path(os.environ.get("APP_JOB_STATE_DIR") or ".")
  state = State(state_dir / "bridge-state.json")
  try:
    origin = api.json("GET", f"/api/apps/{app_id}/job-context").get("public_origin", "")
  except Exception:  # noqa: BLE001 - links back are optional
    origin = ""
  learn_slug(api, state)
  reset_team(api, state)
  return asyncio.run(run(api, state, origin))


def reset_team(api: Mobius, state: State) -> None:
  """After the window deleted a Slack app (it writes TEAM_RESET_FILE first,
  which closes dispatch (Bridge.reset_pending), then clears the Team page's
  access and the integration audiences and marks the file cleared), forget
  the workspace members and access requests this job remembers, publish the
  emptied list, and turn off every optional connection the app was allowed
  (Gmail, Google Calendar). Once per reset; anything that fails is tried
  again on the next run. When it is all done the job marks the file done
  ({"at", "op", "done_at"}): until then Integrations offers no Turn on, so a
  connection allowed after the delete is never one this reset withdraws. The
  note's op (the window's delete operation) is what makes it a new reset."""
  path = f"/api/storage/apps/{api.app_id}/{TEAM_RESET_FILE}"
  try:
    status, headers, payload = api.request("GET", path)
    reset = json.loads(payload) if status == 200 else None
  except Exception:  # noqa: BLE001 - storage can't say: try next run
    return
  at = reset.get("at") if isinstance(reset, dict) else None
  if not isinstance(at, (int, float)) or isinstance(at, bool) or reset.get("done_at"):
    return
  if reset.get("cleared") is not True:
    return  # the window is still clearing its side: dispatch stays closed meanwhile
  # The delete operation's id names the reset (the window's clock need not
  # move forward); a note without one, from before ids, goes by its time.
  op = reset.get("op") if isinstance(reset.get("op"), str) and reset.get("op") else None
  handled = state.data.get("team_reset_op") == op if op else at <= state.data.get("team_reset_at", 0)
  if not handled:
    state.data["members"] = {}
    state.data["requests"] = {}
    state.save()
    done = True
    try:
      status, _, _ = api.request(
        "PUT", f"/api/storage/apps/{api.app_id}/{REQUESTS_FILE}",
        {"requests": [], "members": [], "updated_at": int(time.time())})
      done = status < 300
      status, _, payload = api.request("GET", f"/api/apps/{api.app_id}/connections")
      allowed = [c.get("connection") for c in (json.loads(payload).get("connections") or [])
                 if c.get("allowed")] if status == 200 else None
      if allowed is None:
        done = False
      for connection in allowed or []:
        status, _, _ = api.request("DELETE", f"/api/apps/{api.app_id}/connections", {"connection": connection})
        done = done and status < 300
    except Exception as exc:  # noqa: BLE001 - try again next run
      state.log(outcome="error", detail=f"forgetting the deleted app's team: {str(exc)[:200]}")
      done = False
    if not done:
      state.save()
      return
    state.data["team_reset_at"] = at
    if op:
      state.data["team_reset_op"] = op
    state.log(outcome="team reset", detail="Forgot the Team list and turned off integrations after the Slack app was deleted.")
    state.save()
  # Only the marker this run read: a newer delete's marker is left for the next run.
  etag = {k.lower(): v for k, v in (headers or {}).items()}.get("etag")
  try:
    api.request("PUT", path, {"at": at, **({"op": op} if op else {}), "cleared": True,
                              "done_at": int(time.time() * 1000)},
                headers={"If-Match": etag} if etag else None)
  except Exception:  # noqa: BLE001 - marked done on the next run
    pass


def learn_slug(api: Mobius, state: State) -> None:
  """Set the slug Möbius gave this install, which names its tools. A slug
  never changes while the app lives, so the last one learned is kept for a
  run that can't ask."""
  try:
    slug = api.json("GET", f"/api/apps/{api.app_id}").get("slug") or ""
  except Exception as exc:  # noqa: BLE001 - fall back to the last one learned
    state.log(outcome="error", detail=f"reading this app's slug: {str(exc)[:200]}")
    slug = ""
  if slug:
    state.data["slug"] = slug
    state.save()
  api.slug = slug or state.data.get("slug") or core.DEFAULT_SLUG


if __name__ == "__main__":
  sys.exit(main())
