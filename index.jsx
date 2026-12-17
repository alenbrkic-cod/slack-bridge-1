import React, { useCallback, useEffect, useRef, useState } from 'react'
import {
  Analytics, CheckCircleFilled, Play, Copy, ExclamationMarkCircle, Key, Reload, Chat, ChevronDown, ChevronRight, Chats, Calendar, Clock, ConnectApps, History, Home, Lightbulb, Members, Plus, Settings,
} from '@openai/apps-sdk-ui/components/Icon'
import { People, PEOPLE_CSS, usePeople } from './People.jsx'
import { DeleteAppCard, DELETE_APP_CSS, DELETED_FILE, SlackApp, SLACK_APP_CSS, stillDeleted, useOwedCleanup } from './SlackApp.jsx'
import { CreateApp, CREATE_APP_CSS } from './CreateApp.jsx'
import { Channels, CHANNELS_CSS, useChannels } from './Channels.jsx'
import { Approvals, APPROVALS_CSS, useApprovals } from './Approvals.jsx'
import { Skills, SKILLS_CSS, useDrafts, useSharedSkills } from './Skills.jsx'
import { Usage, USAGE_CSS } from './Usage.jsx'
import { AddToSlack, BOT_SITES, useBotSignin } from './SignIn.jsx'
import { Integrations, INTEGRATIONS_CSS, useAudiences, useIntegrations } from './Integrations.jsx'

const BOT_KEY = 'slack-bot-token'
const APP_KEY = 'slack-app-token'
// Logs shows this many requests at first, and this many more per Show more.
const LOG_PAGE = 20
const KEY_REQUESTS = [
  {
    key: BOT_KEY,
    label: 'Bot token',
    hint: 'Starts with xoxb-. Slack › OAuth & Permissions › Bot User OAuth Token.',
    reason: 'Reads and answers Slack messages sent to the Möbius bot, and downloads the images people send it.',
    sites: BOT_SITES,
  },
  {
    key: APP_KEY,
    label: 'App-level token',
    hint: 'Starts with xapp-. Slack › Basic Information › App-Level Tokens (scope connections:write).',
    reason: 'Opens the live Slack connection, with no public address needed.',
    sites: [{ host: 'slack.com', methods: ['POST'], paths: ['/api/apps.connections.open'] }],
  },
]
const BOT_SCOPES = [
  'app_mentions:read', 'chat:write', 'im:history', 'channels:history',
  'groups:history', 'channels:read', 'groups:read', 'users:read', 'reactions:write', 'files:write',
  'files:read',
]
const BOT_EVENTS = ['app_mention', 'message.im', 'message.channels', 'message.groups']
// What the bridge needs from its Slack app (SlackApp.jsx checks and adds these).
const NEEDS = { scopes: BOT_SCOPES, events: BOT_EVENTS }
const STALE_SECONDS = 180
// Key answers that turn into 'granted' only when the owner has just allowed the key.
const JUST_ALLOWED = new Set(['pending', 'denied', 'paused', 'sites-pending'])
// The bridge job writes schedules.json (it alone adds and runs schedules);
// this window writes only schedule-owner.json, the owner's pauses, deletions,
// the schedules given full access (every other schedule runs with the web only)
// and run_now: {id: ms} for Run now presses (the bridge runs each press once and
// reports the newest one it took as run_now_seen).
const SCHEDULES = 'schedules.json'
const SCHEDULE_OWNER = 'schedule-owner.json'
const CHAT_LIST_OWNER = 'chat-list-owner.json'
const CHAT_LIST_DEFAULTS = { slack: false, scheduled: false }
const CHAT_LIST_KINDS = [
  { kind: 'slack', label: 'Slack conversations',
    hint: 'Threads people start with the bot, and the tasks and tickets you approve from Slack.' },
  { kind: 'scheduled', label: 'Scheduled posts',
    hint: 'Every run of a scheduled post starts its own chat, so these add up quickly.' },
]
const LAST_RUN = {
  posted: 'Posted', skipped: 'Skipped (nothing to post)', failed: 'Didn’t post',
  stopped: 'Stopped before posting', waiting: 'Waiting',
}

// The window's pages, in menu order. The menu follows Contribute's: a side
// menu on wide windows with Settings at its foot, and below 980px a header
// with Settings plus one segmented bar of views.
const PAGES = [
  { id: 'home', label: 'Home', Icon: Home },
  { id: 'channels', label: 'Channels', Icon: Chats },
  { id: 'scheduled', label: 'Scheduled tasks', Icon: Calendar },
  { id: 'skills', label: 'Skills', Icon: Lightbulb },
  { id: 'team', label: 'Team', Icon: Members },
  { id: 'integrations', label: 'Integrations', Icon: ConnectApps },
  { id: 'usage', label: 'Usage', Icon: Analytics },
  { id: 'logs', label: 'Logs', Icon: History },
]
const PAGE_TITLES = { settings: 'Settings' }
for (const p of PAGES) PAGE_TITLES[p.id] = p.label

const STATES = {
  connected: { tone: 'ok', title: 'Connected to Slack' },
  connecting: { tone: 'busy', title: 'Connecting to Slack…' },
  reconnecting: { tone: 'busy', title: 'Reconnecting to Slack…' },
  restarting: { tone: 'busy', title: 'Refreshing the connection…' },
  starting: { tone: 'busy', title: 'Starting…' },
  needs_keys: { tone: 'warn', title: 'Waiting for Slack keys' },
  error: { tone: 'bad', title: 'Slack refused the connection' },
  offline: { tone: 'warn', title: 'Not running' },
}

const CSS = `
  * { box-sizing: border-box; }
  .sb-root { height: 100dvh; display: flex; flex-direction: column; overflow: hidden; background: var(--bg); color: var(--text); font-family: var(--font);
    --sb-control: 44px; --sb-meta: 14px; --sb-body: 16px;
    --sb-edge: color-mix(in srgb, var(--text) 32%, var(--border));
    --sb-you-text: color-mix(in srgb, var(--accent) 65%, var(--text)); }
  .sb-header { position: relative; flex: none; display: flex; align-items: center; justify-content: space-between; gap: 16px;
    padding: max(14px, env(safe-area-inset-top)) 36px 14px; }
  .sb-header::after { content: ''; position: absolute; left: 44px; right: 44px; bottom: 0; height: 1px; background: var(--border); }
  .sb-brand { display: flex; align-items: center; gap: 12px; min-width: 0; }
  .sb-brand img, .sb-brand-fallback { width: 34px; height: 34px; border-radius: 9px; flex: none; object-fit: cover; }
  .sb-brand-fallback { display: flex; align-items: center; justify-content: center; font-weight: 700;
    background: color-mix(in srgb, var(--accent) 16%, transparent); color: var(--accent-text, var(--accent)); }
  .sb-brand-name { margin: 0; font-size: var(--sb-body); font-weight: 650; letter-spacing: -.015em; white-space: nowrap; }
  .sb-toolbar { display: flex; align-items: center; gap: 8px; }
  .sb-conn { display: inline-flex; align-items: center; gap: 8px; color: var(--muted); font-size: var(--sb-meta); white-space: nowrap; }
  .sb-conn strong { color: var(--text); font-weight: 600; }
  .sb-conn-dot { width: 9px; height: 9px; border-radius: 50%; background: var(--sb-tone); flex: none; }
  .sb-head-settings { display: none; min-height: var(--sb-control); padding: 0 10px; border: 0; border-radius: 10px;
    background: none; color: var(--muted); font: 600 var(--sb-meta) var(--font); cursor: pointer; align-items: center; gap: 6px; }
  .sb-head-settings[aria-current="page"] { color: var(--accent-text, var(--accent)); background: var(--accent-dim, var(--surface-2)); }
  .sb-head-settings:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  /* Pinned header; the side menu and the page scroll independently under it. */
  .sb-layout { flex: 1; min-height: 0; display: grid; grid-template-columns: 232px minmax(0, 1fr);
    grid-template-rows: minmax(0, 1fr); gap: 28px; padding-left: 44px; }
  .sb-main { min-width: 0; min-height: 0; overflow-y: auto; overflow-x: hidden; padding: 22px 44px 48px 0; }
  .sb-rail { min-height: 0; overflow-y: auto; display: flex; flex-direction: column; gap: 2px; padding: 22px 2px 20px; }
  .sb-rail-views { display: flex; flex-direction: column; gap: 2px; }
  .sb-rail-item { display: flex; align-items: center; gap: 10px; width: 100%; min-height: var(--sb-control); padding: 6px 10px;
    border: 0; border-radius: 10px; background: none; color: var(--text); font: 500 var(--sb-body) var(--font);
    text-align: left; cursor: pointer; }
  @media (hover: hover) { .sb-rail-item:hover { background: var(--surface-2); } }
  .sb-rail-item[aria-current] { background: var(--accent-dim, var(--surface-2)); color: var(--accent-text, var(--accent)); font-weight: 600; }
  .sb-rail-item svg { color: var(--muted); flex: none; }
  .sb-rail-item[aria-current] svg { color: var(--accent-text, var(--accent)); }
  .sb-rail-item:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .sb-rail-label { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .sb-rail-total { flex: none; padding-right: 7px; color: var(--muted); font: 500 var(--sb-meta)/22px var(--font);
    font-variant-numeric: tabular-nums; }
  .sb-rail-count { flex: none; min-width: 22px; padding: 0 7px; border-radius: 999px; text-align: center;
    background: var(--accent-dim, var(--surface-2)); color: var(--sb-you-text); font: 600 var(--sb-meta)/22px var(--font); }
  .sb-rail-foot { margin-top: auto; padding-top: 8px; border-top: 1px solid var(--border); }
  .sb-seg-bar { display: none; position: sticky; top: 0; z-index: 5; margin: 0 0 10px; padding: 8px 0 6px;
    background: var(--bg); container: sb-views / inline-size; }
  .sb-seg { display: flex; flex-wrap: wrap; gap: 2px; padding: 3px; border: 1px solid var(--sb-edge);
    border-radius: 12px; background: var(--surface); }
  .sb-seg button { flex: 1 1 0; min-width: 0; display: inline-flex; align-items: center; justify-content: center; gap: 5px;
    min-height: var(--sb-control); padding: 0 4px; border: 0; border-radius: 10px; background: none; color: var(--muted);
    font: 600 var(--sb-meta) var(--font); white-space: nowrap; cursor: pointer; position: relative; }
  .sb-seg button[aria-pressed="true"] { background: var(--accent-dim, var(--surface-2)); color: var(--text);
    box-shadow: inset 0 0 0 1px var(--accent); }
  .sb-seg button[aria-pressed="true"] svg { color: var(--accent-text, var(--accent)); }
  .sb-seg-badge { position: absolute; top: 4px; left: calc(50% + 6px); min-width: 18px; padding: 0 5px; border-radius: 999px;
    background: var(--accent-fill, var(--accent)); color: var(--accent-fg, #fff); font: 700 11px/18px var(--font);
    text-align: center; font-variant-numeric: tabular-nums; }
  .sb-seg button:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  @media (max-width: 980px) {
    .sb-layout { grid-template-columns: minmax(0, 1fr); gap: 0; padding: 0; }
    .sb-main { padding: 0 18px 48px; }
    .sb-rail { display: none; }
    .sb-seg-bar { display: block; }
    .sb-head-settings { display: inline-flex; }
    .sb-header { padding: max(12px, env(safe-area-inset-top)) 18px 10px; }
    .sb-header::after { left: 18px; right: 18px; }
    .sb-page-head h1 { position: absolute; width: 1px; height: 1px; margin: -1px; overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; }
  }
  @media (max-width: 680px) {
    .sb-root { --sb-control: 38px; --sb-meta: 13px; --sb-body: 15px; }
    .sb-seg button::after { content: ''; position: absolute; inset: -3px 0; }
    .sb-head-settings { min-width: 44px; justify-content: center; }
    .sb-head-settings-word { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; }
    .sb-conn-word { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; }
  }
  .sb-pills { display: flex; gap: 6px; flex-wrap: wrap; }
  .sb-pill { min-height: 44px; padding: 0 16px; border: 0; border-radius: 10px; background: transparent;
    color: var(--muted); font: inherit; font-size: 14.5px; font-weight: 500; cursor: pointer;
    display: inline-flex; align-items: center; gap: 8px; transition: background .15s, color .15s; }
  @media (hover: hover) { .sb-pill:hover { color: var(--text); background: color-mix(in srgb, var(--surface-2) 60%, transparent); } }
  .sb-pill[aria-current="page"], .sb-pill[aria-selected="true"], .sb-pill[aria-pressed="true"] { background: var(--surface-2); color: var(--text); font-weight: 600; }
  .sb-pill:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .sb-pill-count { font-size: 12px; font-weight: 600; min-width: 22px; padding: 1px 7px; border-radius: 99px;
    background: color-mix(in srgb, var(--text) 8%, transparent); color: var(--muted); text-align: center; }
  .sb-pill-count.alert { background: var(--accent-fill); color: var(--accent-fg); }
  .sb-page-head h1 { font-size: 22px; margin: 4px 0 6px; font-weight: 650; }
  .sb-wrap { max-width: 860px; display: flex; flex-direction: column; gap: 16px; }
  .sb-hero { display: flex; gap: 16px; align-items: center; padding: 20px; border-radius: 16px;
    background: var(--surface); border: 1px solid var(--border); }
  .sb-orb { width: 48px; height: 48px; border-radius: 50%; flex: none; position: relative;
    background: color-mix(in srgb, var(--sb-tone) 18%, transparent); }
  .sb-orb::after { content: ''; position: absolute; inset: 15px; border-radius: 50%; background: var(--sb-tone); }
  .sb-orb.busy::before { content: ''; position: absolute; inset: 0; border-radius: 50%;
    border: 2px solid var(--sb-tone); opacity: .5; animation: sb-pulse 1.6s ease-out infinite; }
  @keyframes sb-pulse { from { transform: scale(.7); opacity: .7 } to { transform: scale(1.15); opacity: 0 } }
  .tone-ok { --sb-tone: var(--green); } .tone-busy { --sb-tone: var(--accent); }
  .tone-warn { --sb-tone: var(--warning); } .tone-bad { --sb-tone: var(--danger); }
  .sb-hero h1 { font-size: 19px; margin: 0 0 4px; font-weight: 650; }
  .sb-sub { color: var(--muted); font-size: 14px; line-height: 1.45; margin: 0; }
  .sb-version { color: var(--muted); font-size: 12.5px; margin: 6px 0 0; }
  .sb-card { background: var(--surface); border: 1px solid var(--border); border-radius: 16px; padding: 18px 20px; }
  .sb-card h2 { font-size: 15px; margin: 0 0 12px; font-weight: 650; }
  .sb-warn { border-color: color-mix(in srgb, var(--warning) 45%, var(--border)); }
  .sb-warn h2 { display: flex; align-items: center; gap: 8px; color: var(--warning-text); }
  .sb-row { display: flex; align-items: center; gap: 12px; padding: 10px 0; border-top: 1px solid var(--border); }
  .sb-row:first-of-type { border-top: 0; }
  .sb-row-main { flex: 1; min-width: 0; }
  .sb-row-title { font-size: 14px; font-weight: 600; }
  .sb-row-hint { font-size: 12.5px; color: var(--muted); margin-top: 2px; line-height: 1.4; }
  .sb-badge { font-size: 12px; font-weight: 600; padding: 3px 9px; border-radius: 99px; white-space: nowrap;
    background: var(--surface-2); color: var(--muted); }
  .sb-badge.ok { color: var(--green-text); background: color-mix(in srgb, var(--green) 14%, transparent); }
  .sb-badge.warn { color: var(--warning-text); background: color-mix(in srgb, var(--warning) 14%, transparent); }
  .sb-badge.bad { color: var(--danger-text); background: color-mix(in srgb, var(--danger) 14%, transparent); }
  .sb-btn { min-height: 44px; padding: 0 18px; border-radius: 12px; border: 0; font: inherit; font-size: 15px;
    font-weight: 600; cursor: pointer; display: inline-flex; align-items: center; gap: 8px;
    background: var(--accent-fill); color: var(--accent-fg); }
  .sb-btn:hover { background: var(--accent-fill-hover); }
  .sb-btn.quiet { background: var(--surface-2); color: var(--text); }
  .sb-btn:focus-visible, .sb-link:focus-visible, .sb-copy:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .sb-actions { display: flex; gap: 10px; flex-wrap: wrap; margin-top: 14px; }
  .sb-steps { margin: 0; padding-left: 20px; display: flex; flex-direction: column; gap: 10px;
    font-size: 14px; line-height: 1.5; }
  .sb-steps b { font-weight: 600; }
  .sb-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; align-items: center; }
  .sb-chip { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12.5px;
    background: var(--surface-2); border-radius: 6px; padding: 2px 7px; }
  .sb-copy { min-height: 32px; border: 1px solid var(--border); background: transparent; color: var(--accent-text);
    border-radius: 8px; font: inherit; font-size: 12.5px; padding: 0 10px; cursor: pointer;
    display: inline-flex; align-items: center; gap: 4px; }
  .sb-empty { color: var(--muted); font-size: 14px; margin: 0; }
  .sb-link { border: 0; background: none; color: var(--accent-text); font: inherit; font-size: 13px;
    cursor: pointer; padding: 6px 0; min-height: 44px; display: inline-flex; align-items: center; gap: 4px; }
  .sb-note { font-size: 13px; color: var(--muted); line-height: 1.5; margin: 12px 0 0; }
  .sb-sched-list { display: flex; flex-direction: column; gap: 10px; }
  .sb-sched { border: 1px solid var(--border); border-radius: 12px; background: var(--bg);
    transition: background .15s, border-color .15s; }
  .sb-sched.open { border-color: var(--sb-edge); }
  .sb-sched-toggle { width: 100%; display: flex; align-items: center; gap: 14px; min-height: 76px; padding: 16px 20px 16px 16px;
    border: 0; border-radius: 12px; background: none; color: inherit; font: inherit; text-align: left; cursor: pointer; }
  @media (hover: hover) { .sb-sched:not(.open):hover { background: var(--surface); } }
  .sb-sched-toggle:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .sb-sched-chev { flex: none; color: var(--muted); transition: transform .18s ease; }
  .sb-sched.open .sb-sched-chev { transform: rotate(90deg); }
  .sb-sched-text { flex: 1; min-width: 0; }
  .sb-sched-title { display: block; font-size: var(--sb-body); font-weight: 500; line-height: 1.35; overflow-wrap: anywhere; }
  .sb-sched.paused .sb-sched-title { color: var(--muted); }
  .sb-sched-when { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-top: 4px;
    color: var(--muted); font-size: var(--sb-meta); }
  .sb-sched-when > span { display: inline-flex; align-items: center; gap: 6px; }
  .sb-tag { font-size: 12px; font-weight: 650; letter-spacing: .06em; text-transform: uppercase; padding: 1px 7px;
    border-radius: 5px; background: var(--surface-2); color: var(--muted); }
  .sb-tag.busy { color: var(--accent-text, var(--accent)); background: color-mix(in srgb, var(--accent) 14%, transparent); }
  .sb-tag.bad { color: var(--danger-text); background: color-mix(in srgb, var(--danger) 14%, transparent); }
  .sb-sched-body { padding: 4px 20px 18px 54px; display: flex; flex-direction: column; gap: 14px; }
  .sb-facts { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 8px 18px; margin: 0; font-size: 14px; }
  .sb-facts dt { color: var(--muted); }
  .sb-facts dd { margin: 0; overflow-wrap: anywhere; }
  .sb-sched-label { font-size: 12px; font-weight: 650; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); margin: 0 0 6px; }
  .sb-sched pre { white-space: pre-wrap; font: 14px/1.5 var(--font); margin: 0; color: var(--text);
    background: var(--surface-2); border-radius: 10px; padding: 10px 12px; max-height: 320px; overflow: auto; }
  .sb-sched-actions { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  @media (max-width: 680px) {
    .sb-sched-toggle { padding: 14px 14px 14px 10px; gap: 10px; min-height: 68px; }
    .sb-sched-body { padding: 2px 14px 16px 14px; }
    .sb-facts { grid-template-columns: minmax(0, 1fr); gap: 2px; }
    .sb-facts dd { margin-bottom: 8px; }
  }
  @media (prefers-reduced-motion: reduce) { .sb-sched, .sb-sched-chev { transition: none; } }
  .sb-small { min-height: 44px; padding: 0 14px; border-radius: 10px; border: 1px solid var(--border);
    background: transparent; color: var(--text); font: inherit; font-size: 13.5px; font-weight: 600; cursor: pointer;
    display: inline-flex; align-items: center; gap: 6px; }
  .sb-small.danger { color: var(--danger-text); }
  .sb-small:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .sb-small:disabled { opacity: .5; cursor: default; }
  @media (prefers-reduced-motion: reduce) { .sb-orb.busy::before { animation: none; opacity: .4; } .sb-pill { transition: none; } }
`

function api(token, path, options = {}) {
  return fetch(path, {
    ...options,
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', ...(options.headers || {}) },
  })
}

function ago(seconds) {
  if (!seconds) return ''
  const diff = Math.max(0, Date.now() / 1000 - seconds)
  const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' })
  if (diff < 60) return rtf.format(-Math.round(diff), 'second')
  if (diff < 3600) return rtf.format(-Math.round(diff / 60), 'minute')
  if (diff < 86400) return rtf.format(-Math.round(diff / 3600), 'hour')
  return rtf.format(-Math.round(diff / 86400), 'day')
}

function CopyList({ items }) {
  const [copied, setCopied] = useState(false)
  async function copy() {
    const ok = await window.mobius.clipboard.writeText(items.join('\n'))
    setCopied(ok)
    if (ok) setTimeout(() => setCopied(false), 1600)
  }
  return (
    <div className="sb-chips">
      {items.map((s) => <span key={s} className="sb-chip">{s}</span>)}
      <button type="button" className="sb-copy" onClick={copy} aria-label="Copy list">
        <Copy width={14} height={14} />{copied ? 'Copied' : 'Copy'}
      </button>
    </div>
  )
}

function openChat(chatId) {
  window.parent.postMessage({ type: 'moebius:open-chat', chatId }, '*')
}

function useChatList() {
  const [choices, setChoices] = useState(CHAT_LIST_DEFAULTS)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const reload = useCallback(async () => {
    try {
      const saved = await window.mobius.storage.get(CHAT_LIST_OWNER)
      const next = { ...CHAT_LIST_DEFAULTS }
      for (const key of Object.keys(next)) if (typeof saved?.[key] === 'boolean') next[key] = saved[key]
      setChoices(next)
    } catch { /* keep what is shown; the next refresh tries again */ }
  }, [])
  const set = useCallback(async (kind, show) => {
    const next = { ...choices, [kind]: show }
    setBusy(true)
    try {
      await window.mobius.storage.set(CHAT_LIST_OWNER, next)
      setChoices(next)
      setError('')
    } catch {
      setError('Couldn’t save that change. Try again.')
    }
    setBusy(false)
  }, [choices])
  return { choices, busy, error, reload, set }
}

function ThreadReplies() {
  const file = 'thread-replies-owner.json'
  const [requireMention, setRequireMention] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    window.mobius.storage.get(file).then((saved) => {
      if (active) setRequireMention(saved?.require_mention !== false)
    }).catch(() => {
      if (active) setError('Couldn’t load this setting. Reopen Settings to try again.')
    })
    return () => { active = false }
  }, [])

  async function toggle() {
    setBusy(true)
    setError('')
    try {
      await window.mobius.storage.set(file, { require_mention: !requireMention })
      setRequireMention(!requireMention)
    } catch {
      setError('Couldn’t save that change. Try again.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="sb-card">
      <h2>Channel thread replies</h2>
      <div className="sb-row">
        <div className="sb-row-main">
          <div className="sb-row-title" id="sb-require-mention">Require an @mention for each reply</div>
          <div className="sb-row-hint" id="sb-require-mention-hint">
            Applies to existing and new channel threads. Use @Möbius resume replies to opt in to
            automatic replies in one thread. Read along can still offer help; @mention the bot to accept.
            DMs are unchanged.
          </div>
        </div>
        <button type="button" role="switch" className="sbp-toggle" aria-checked={requireMention === true}
          aria-labelledby="sb-require-mention" aria-describedby="sb-require-mention-hint"
          disabled={busy || requireMention === null} onClick={toggle}>
          <span className="track"><span className="knob" /></span>
        </button>
      </div>
      {error && <p className="sb-note" role="alert">{error}</p>}
    </section>
  )
}

function ChatList({ state }) {
  const { choices, busy, error, set } = state
  return (
    <section className="sb-card">
      <h2>Your Möbius chat list</h2>
      {CHAT_LIST_KINDS.map((k) => (
        <div className="sb-row" key={k.kind}>
          <div className="sb-row-main">
            <div className="sb-row-title" id={`sb-list-${k.kind}`}>{k.label}</div>
            <div className="sb-row-hint">{k.hint}</div>
          </div>
          <button type="button" role="switch" className="sbp-toggle" aria-checked={choices[k.kind]}
            aria-labelledby={`sb-list-${k.kind}`} disabled={busy}
            onClick={() => set(k.kind, !choices[k.kind])}>
            <span className="track"><span className="knob" /></span>
          </button>
        </div>
      ))}
      {error && <p className="sbp-error" role="alert">{error}</p>}
      <p className="sb-note">
        Hidden chats keep working and still open from Logs and Scheduled tasks. They also stay out of the
        recent chats new Möbius chats are given as context. Switching moves existing chats too, within a minute.
      </p>
    </section>
  )
}

function useSchedules() {
  const [list, setList] = useState([])
  const [choices, setChoices] = useState({ paused: [], deleted: [], full: [], run_now: {} })
  const [error, setError] = useState('')
  const reload = useCallback(async () => {
    try {
      const [saved, owner] = await Promise.all([
        window.mobius.storage.get(SCHEDULES), window.mobius.storage.get(SCHEDULE_OWNER),
      ])
      setList(Array.isArray(saved?.schedules) ? saved.schedules : [])
      setChoices({
        paused: owner?.paused || [], deleted: owner?.deleted || [], full: owner?.full || [],
        run_now: owner?.run_now && typeof owner.run_now === 'object' ? owner.run_now : {},
      })
      setError('')
    } catch {
      setError('Couldn’t read the schedules. They will reload shortly.')
    }
  }, [])
  const save = useCallback(async (choice) => {
    // Drop Run now presses for schedules that are gone, such as a one-time
    // post the bridge removed a day after its moment, so the file never grows.
    const ids = new Set(list.map((s) => s.id))
    const runNow = Object.fromEntries(Object.entries(choice.run_now || {}).filter(([id]) => ids.has(id)))
    const next = { ...choice, run_now: runNow }
    try {
      await window.mobius.storage.set(SCHEDULE_OWNER, next)
      setChoices(next)
      setError('')
    } catch {
      setError('Couldn’t save that change. Try again.')
    }
  }, [list])
  return { list, choices, error, reload, save }
}

// "Every day at 3:00 PM" in the viewer's own words and clock, from the schedule's
// days/date/time; the bridge's English `when` stays the fallback. The zone is
// named only when it differs from the viewer's.
function scheduleWhen(s) {
  const m = /^(\d{1,2}):(\d{2})$/.exec(s.time || '')
  const hourly = s.cadence === 'hourly'
  if (!m && !hourly) return s.when ? s.when[0].toUpperCase() + s.when.slice(1) : ''
  const at = m && new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit', timeZone: 'UTC' })
    .format(new Date(Date.UTC(2024, 0, 1, +m[1], +m[2])))
  // 2024-01-01 was a Monday, so day d (1 = Monday) is Jan d.
  const dayName = (d, width) => new Intl.DateTimeFormat(undefined, { weekday: width, timeZone: 'UTC' })
    .format(new Date(Date.UTC(2024, 0, d)))
  let on
  if (s.date && /^\d{4}-\d{2}-\d{2}$/.test(s.date)) {
    const [y, mo, d] = s.date.split('-').map(Number)
    on = 'Once on ' + new Intl.DateTimeFormat(undefined, { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' })
      .format(new Date(Date.UTC(y, mo - 1, d)))
  } else {
    const days = [...new Set(s.days || [])].sort()
    if (days.length === 7) on = 'Every day'
    else if (days.join() === '1,2,3,4,5') on = 'Every weekday'
    else if (days.join() === '6,7') on = 'Every weekend'
    else if (days.length === 1) on = `Every ${dayName(days[0], 'long')}`
    else on = 'Every ' + new Intl.ListFormat(undefined, { type: 'conjunction' }).format(days.map((d) => dayName(d, 'short')))
  }
  const here = Intl.DateTimeFormat().resolvedOptions().timeZone
  const when = hourly
    ? on === 'Every day' ? 'Every hour' : `Every hour · ${on}`
    : `${on} at ${at}`
  return `${when}${s.tz && s.tz !== here ? ` (${s.tz.replace(/_/g, ' ')})` : ''}`
}

// Where a post lands. A direct message is sent by the bot to a person (the one
// named in `to`, or whoever set it up in their own DM with the bot), so the
// bridge's "a direct message to the Möbius bot" would read backwards here.
function scheduleDestination(s) {
  const to = s.to?.name || (String(s.channel || '').startsWith('D')
    ? (s.created_by?.name || 'the person who set it up') : '')
  return to ? `Direct message from the Möbius bot to ${to}` : s.where
}

const SCHEDULE_TABS = [
  { id: 'all', label: 'All tasks', keep: () => true },
  { id: 'active', label: 'Active', keep: (s, paused) => !paused },
  { id: 'paused', label: 'Paused', keep: (s, paused) => paused },
]

function Schedules({ state }) {
  const { list, choices, error, save } = state
  const [confirming, setConfirming] = useState('')
  const [tab, setTab] = useState('all')
  const [open, setOpen] = useState('')
  const live = list.filter((s) => !choices.deleted.includes(s.id))
  const counts = Object.fromEntries(SCHEDULE_TABS.map((t) => [t.id, live.filter((s) => t.keep(s, choices.paused.includes(s.id))).length]))
  const current = SCHEDULE_TABS.find((t) => t.id === tab) || SCHEDULE_TABS[0]
  const shown = live.filter((s) => current.keep(s, choices.paused.includes(s.id)))
  const toggle = (id) => {
    const paused = choices.paused.includes(id)
      ? choices.paused.filter((x) => x !== id) : [...choices.paused, id]
    save({ ...choices, paused })
  }
  const remove = (id) => {
    setConfirming('')
    const { [id]: _pressed, ...runNow } = choices.run_now
    save({
      ...choices, paused: choices.paused.filter((x) => x !== id),
      full: choices.full.filter((x) => x !== id), deleted: [...choices.deleted, id], run_now: runNow,
    })
  }
  const runNow = (id) => {
    setConfirming('')
    // Always above the last press, so a device whose clock is behind another's
    // is never ignored; the running bridge doesn't judge a press by its time.
    const seen = list.find((s) => s.id === id)?.run_now_seen || 0
    const pressed = Math.max(Date.now(), (choices.run_now[id] || 0) + 1, seen + 1)
    save({ ...choices, run_now: { ...choices.run_now, [id]: pressed } })
  }
  const setFull = (id, on) => {
    setConfirming('')
    save({ ...choices, full: on ? [...choices.full.filter((x) => x !== id), id] : choices.full.filter((x) => x !== id) })
  }
  return (
    <>
      <div className="sb-pills" role="group" aria-label="Show scheduled tasks">
        {SCHEDULE_TABS.map((t) => (
          <button key={t.id} type="button" className="sb-pill" aria-pressed={tab === t.id}
            onClick={() => setTab(t.id)}>
            {t.label}<span className="sb-pill-count">{counts[t.id]}</span>
          </button>
        ))}
      </div>
      {shown.length === 0 && (
        <p className="sb-empty">
          {live.length === 0
            ? 'None yet. Anyone you allow can ask the bot, for example “every morning at 9, post what’s new in AI here”, and it appears here.'
            : tab === 'paused' ? 'Nothing is paused.' : 'Every scheduled task is paused.'}
        </p>
      )}
      <div className="sb-sched-list">
        {shown.map((s) => {
          const paused = choices.paused.includes(s.id)
          const full = choices.full.includes(s.id)
          const last = s.last
          const isOpen = open === s.id
          // Pressed, and the bridge hasn't taken the press yet (it looks every half minute).
          const starting = !s.running && (choices.run_now[s.id] || 0) > (s.run_now_seen || 0)
          const bodyId = `sb-sched-${s.id}`
          return (
            <div className={`sb-sched${isOpen ? ' open' : ''}${paused ? ' paused' : ''}`} key={s.id}>
              <button type="button" className="sb-sched-toggle" aria-expanded={isOpen} aria-controls={bodyId}
                onClick={() => { setOpen(isOpen ? '' : s.id); setConfirming('') }}>
                <ChevronRight className="sb-sched-chev" width={18} height={18} aria-hidden="true" />
                <span className="sb-sched-text">
                  <span className="sb-sched-title">{s.title}</span>
                  <span className="sb-sched-when">
                    {paused && <span className="sb-tag">Paused</span>}
                    {s.running && <span className="sb-tag busy">Posting now</span>}
                    {starting && <span className="sb-tag busy">Starting</span>}
                    {!s.running && last?.outcome === 'failed' && <span className="sb-tag bad">Didn’t post</span>}
                    <span><Clock width={15} height={15} aria-hidden="true" />{scheduleWhen(s)}</span>
                  </span>
                </span>
              </button>
              {isOpen && (
                <div className="sb-sched-body" id={bodyId}>
                  <dl className="sb-facts">
                    <dt>Posts to</dt>
                    <dd>{scheduleDestination(s)}</dd>
                    <dt>Set up by</dt>
                    <dd>
                      {s.created_by?.name || 'someone'}
                      {s.asked_where && s.asked_in !== s.channel ? `, from ${s.asked_where}` : ''}
                      {s.created_at ? ` · ${ago(s.created_at)}` : ''}
                    </dd>
                    <dt>Access</dt>
                    <dd>{full ? 'Full access: runs as you, with everything your agent can reach'
                      : 'Web only: searches the web and opens public pages'}</dd>
                    <dt>Last run</dt>
                    <dd>
                      {s.running ? 'Writing a post now…'
                        : starting ? 'Starting a run now…'
                        : last ? `${LAST_RUN[last.outcome] || last.outcome} ${ago(last.at)}${last.detail ? `: ${last.detail}` : ''}`
                          : 'Hasn’t posted yet'}
                    </dd>
                  </dl>
                  <div>
                    <p className="sb-sched-label">Instructions</p>
                    <pre>{s.instructions}</pre>
                  </div>
                  <div className="sb-sched-actions">
                    {!paused && (
                      <button type="button" className="sb-small" disabled={s.running || starting}
                        title="Writes and posts it once right away. Its schedule stays the same."
                        onClick={() => runNow(s.id)}>
                        <Play width={16} height={16} aria-hidden="true" />
                        {starting ? 'Starting…' : s.running ? 'Posting now…' : 'Run now'}
                      </button>
                    )}
                    <button type="button" className="sb-small" onClick={() => toggle(s.id)}>
                      {paused ? 'Resume' : 'Pause'}
                    </button>
                    {full ? (
                      <button type="button" className="sb-small" onClick={() => setFull(s.id, false)}>Back to web only</button>
                    ) : confirming === `full:${s.id}` ? (
                      <>
                        <button type="button" className="sb-small" onClick={() => setFull(s.id, true)}>Yes, run it as me</button>
                        <button type="button" className="sb-small" onClick={() => setConfirming('')}>Keep web only</button>
                      </>
                    ) : (
                      <button type="button" className="sb-small" onClick={() => setConfirming(`full:${s.id}`)}>Give full access</button>
                    )}
                    {confirming === s.id ? (
                      <>
                        <button type="button" className="sb-small danger" onClick={() => remove(s.id)}>Delete for good</button>
                        <button type="button" className="sb-small" onClick={() => setConfirming('')}>Keep it</button>
                      </>
                    ) : (
                      <button type="button" className="sb-small danger" onClick={() => setConfirming(s.id)}>Delete</button>
                    )}
                    {last?.chat_id && (
                      <button type="button" className="sb-link" onClick={() => openChat(last.chat_id)}>
                        <Chat width={16} height={16} />Last run
                      </button>
                    )}
                  </div>
                </div>
              )}
            </div>
          )
        })}
      </div>
      {error && <p className="sbp-error" role="alert">{error}</p>}
    </>
  )
}

export default function App({ token, appId }) {
  const [status, setStatus] = useState(null)
  const [deleted, setDeleted] = useState(null) // SlackApp.jsx DELETED_FILE: the Slack app deleted from here
  const [keys, setKeys] = useState({})
  const keysSeen = useRef({}) // the last check's answers, to notice a key just allowed
  const [asking, setAsking] = useState(false)
  // An app made for Add to Slack signs its bot in instead of a pasted bot
  // token: then only the app-level token is asked for.
  const signin = useBotSignin(token)
  const keyRequests = signin.key ? KEY_REQUESTS.filter((r) => r.key !== BOT_KEY) : KEY_REQUESTS
  const [error, setError] = useState('')
  const [page, setPage] = useState('home')
  const [iconFailed, setIconFailed] = useState(false)
  const [logShown, setLogShown] = useState(LOG_PAGE)
  const mainRef = useRef(null)
  const go = useCallback((id) => { setPage(id); mainRef.current?.scrollTo?.(0, 0) }, [])
  const people = usePeople()
  const reloadPeople = people.reload
  const schedules = useSchedules()
  const reloadSchedules = schedules.reload
  const channels = useChannels()
  const reloadChannels = channels.reload
  const approvals = useApprovals()
  const integrations = useIntegrations(token, appId)
  // Back from Settings mid-way through turning on an integration, in a new
  // frame: open where the owner was, so the allow step follows.
  const resumeTo = integrations.resumeTo
  useEffect(() => { if (resumeTo) go('integrations') }, [resumeTo, go])
  // A delete whose cleanup didn't all save finishes when the app opens.
  const owedCleanup = useOwedCleanup(token)
  const audiences = useAudiences()
  const reloadAudiences = audiences.reload
  const reloadApprovals = approvals.reload
  const shared = useSharedSkills()
  const reloadShared = shared.reload
  const drafts = useDrafts()
  const reloadDrafts = drafts.reload
  const chatList = useChatList()
  const reloadChatList = chatList.reload

  const load = useCallback(async () => {
    try {
      const value = await window.mobius.storage.get('status.json')
      setStatus(value || null)
      setError('')
      setDeleted(await window.mobius.storage.get(DELETED_FILE).catch(() => null))
    } catch {
      setError('Couldn’t read the bridge status. It will retry.')
    }
    reloadPeople()
    reloadSchedules()
    reloadChannels()
    reloadApprovals()
    reloadShared()
    reloadDrafts()
    reloadChatList()
    reloadAudiences()
  }, [reloadPeople, reloadSchedules, reloadChannels, reloadApprovals, reloadShared, reloadDrafts, reloadChatList, reloadAudiences])

  const cleanupPhase = owedCleanup?.phase
  useEffect(() => { if (cleanupPhase === 'done') load() }, [cleanupPhase, load])

  // quiet: a re-check while a key waits on the owner, with no busy button.
  const checkKeys = useCallback(async (quiet = false) => {
    if (!quiet) { setAsking(true); setError('') }
    const next = {}
    for (const request of keyRequests) {
      try {
        const res = await api(token, '/api/keys/requests', {
          method: 'POST',
          body: JSON.stringify({
            key: request.key, reason: request.reason, sites: request.sites,
            inject: { type: 'header', name: 'Authorization', prefix: 'Bearer ' },
          }),
        })
        const body = await res.json().catch(() => ({}))
        // An allowed key asked for a site it lacks (image downloads) waits on
        // that ask alone; the key keeps working everywhere it already did.
        const widening = body.status === 'granted' && body.sites_not_allowed?.length
        next[request.key] = !res.ok ? 'error' : widening ? `sites-${body.sites_request}` : body.status
      } catch {
        next[request.key] = 'error'
      }
    }
    // A token the owner just allowed (seen waiting or refused before): tell
    // the bridge, which reconnects with it even while an old connection runs.
    const before = keysSeen.current
    keysSeen.current = next
    if (Object.entries(next).some(([key, value]) => value === 'granted' && JUST_ALLOWED.has(before[key]))) {
      window.mobius.storage.set('keys-allowed.json', { at: Date.now() }).catch(() => {})
    }
    setKeys(next)
    if (!quiet) setAsking(false)
  }, [token, signin.key]) // eslint-disable-line react-hooks/exhaustive-deps
  const askForKeys = useCallback(() => checkKeys(false), [checkKeys])
  // While the owner answers the window over this app, notice their answer.
  const keyWaiting = Object.values(keys).some((v) => v === 'pending' || v === 'sites-pending')
  useEffect(() => {
    if (!keyWaiting) return undefined
    const timer = setInterval(() => { if (window.mobius.visible !== false) checkKeys(true) }, 5000)
    return () => clearInterval(timer)
  }, [keyWaiting, checkKeys])

  useEffect(() => {
    load()
    const timer = setInterval(() => { if (window.mobius.visible !== false) load() }, 10000)
    const off = window.mobius.onVisibilityChange?.((visible) => { if (visible) load() })
    return () => { clearInterval(timer); off?.() }
  }, [load])
  // Keys are asked for only when the owner presses a button: every ask can
  // open the vault's window over this app, and on open it would come before
  // the steps that say where each token comes from. Until then a token's
  // answer is unknown here, and its row shows no badge.

  const fresh = status && Date.now() / 1000 - (status.updated_at || 0) < STALE_SECONDS
  // The bridge rewrites its status at least once a minute; stale means stopped.
  let stateName = status?.state || 'offline'
  if (!fresh) stateName = 'offline'
  // The Slack app was deleted from here: until another app connects, say so,
  // even while the bridge hasn't noticed yet.
  const appDeleted = stillDeleted(deleted, status, signin)
  // A deleted app reads as no app yet, as on a fresh install: no "deleted"
  // status, Home leads with Create new app.
  const view = appDeleted ? STATES.needs_keys : STATES[stateName] || STATES.offline
  // A Slack app is connected: answering now, or briefly refreshing a
  // connection the bridge already had. Home offers Create new app otherwise.
  const appConnected = !appDeleted && (stateName === 'connected' || (view.tone === 'busy' && !!status?.bot))
  // Another app connected since: the note has done its job.
  useEffect(() => {
    if (!deleted || appDeleted || stateName !== 'connected') return
    setDeleted(null)
    window.mobius.storage.set(DELETED_FILE, null).catch(() => {})
  }, [deleted, appDeleted, stateName])
  const widening = (value) => typeof value === 'string' && value.startsWith('sites-')
  // Every key allowed while the bridge waits for keys: tell it, so it checks
  // on its next run instead of finishing its 10-minute wait. Once per wait.
  const keysAllowed = keyRequests.length > 0 && keyRequests.every((r) => keys[r.key] === 'granted' || widening(keys[r.key]))
  const toldAllowed = useRef(false)
  useEffect(() => {
    if (stateName !== 'needs_keys') { toldAllowed.current = false; return }
    if (!keysAllowed || toldAllowed.current) return
    toldAllowed.current = true
    window.mobius.storage.set('keys-allowed.json', { at: Date.now() }).catch(() => { toldAllowed.current = false })
  }, [stateName, keysAllowed])
  // A declined site is settled: asking again only gets the same refusal, so
  // it counts as ready and the owner changes it in Settings › Keys.
  const imagesDeclined = (value) => value === 'sites-denied'
  const imagesWaiting = keyRequests.some((r) => widening(keys[r.key]) && !imagesDeclined(keys[r.key]))
  const signinNeeded = !!signin.key && signin.signedIn === false
  const keysReady = ((keyRequests.every((r) => keys[r.key] === 'granted' || imagesDeclined(keys[r.key]))
    && !(signin.key && signin.signedIn !== true)) || stateName === 'connected') && !imagesWaiting
  const activity = status?.activity || []
  // The menu's numbers: Team's waiting people ask for the owner (accent), the
  // others are quiet totals, as in Contribute.
  const scheduledCount = schedules.list.filter((x) => !schedules.choices.deleted.includes(x.id)).length
  const menuCounts = {
    channels: channels.channels.length ? { value: channels.channels.length } : null,
    scheduled: scheduledCount ? { value: scheduledCount } : null,
    skills: shared.loaded && shared.skills.length ? { value: shared.skills.length } : null,
    team: people.pending?.length ? { value: people.pending.length, you: true } : null,
  }

  // Waiting for keys shows on Settings, above the tokens it waits for; Home
  // then leads with Create new app.
  const waitingForKeys = stateName === 'needs_keys' || appDeleted
  let sub = 'Möbius checks for the connection every minute.'
  if (waitingForKeys && signinNeeded) {
    sub = 'Press Add to Slack below to sign the bridge in to your Slack workspace. It connects within a few minutes.'
  } else if (waitingForKeys && signin.key) {
    sub = 'Add the app-level token below. The bridge connects within a few minutes of approval.'
  } else if (waitingForKeys) {
    sub = 'Add the two Slack tokens below. The bridge connects within a few minutes of approval.'
  } else if (stateName === 'connected') {
    sub = `Answering as @${status.bot?.name || 'bot'} in ${status.bot?.team || 'your workspace'}${status.since ? `, since ${ago(status.since)}` : ''}.`
  } else if (stateName === 'error') {
    sub = status?.detail || 'Check your Slack app setup in Settings.'
  } else if (stateName === 'offline') {
    sub = 'The bridge starts within a minute of installing. If this stays, check the steps in Settings.'
  }

  const badge = (value) => {
    if (value === 'granted') return <span className="sb-badge ok">Allowed</span>
    if (value === 'pending') return <span className="sb-badge warn">Waiting for you</span>
    if (value === 'denied') return <span className="sb-badge bad">Declined</span>
    if (value === 'paused') return <span className="sb-badge warn">Paused</span>
    if (value === 'error') return <span className="sb-badge bad">Couldn’t ask</span>
    if (value === 'sites-pending') return <span className="sb-badge warn">Images: waiting for you</span>
    if (value === 'sites-denied') return <span className="sb-badge bad">Images declined</span>
    if (widening(value)) return <span className="sb-badge warn">Images: not allowed yet</span>
    // Not asked yet this visit (see checkKeys): unknown, so no claim.
    return value === undefined ? null : <span className="sb-badge">Not added</span>
  }

  return (
    <div className="sb-root">
      <style>{CSS + PEOPLE_CSS + SLACK_APP_CSS + CREATE_APP_CSS + DELETE_APP_CSS + CHANNELS_CSS + APPROVALS_CSS + SKILLS_CSS + USAGE_CSS + INTEGRATIONS_CSS}</style>
      <header className="sb-header">
        <div className="sb-brand">
          {appId && !iconFailed
            ? <img src={`/api/apps/${appId}/icon?size=64`} alt="" width={34} height={34} onError={() => setIconFailed(true)} />
            : <span className="sb-brand-fallback" aria-hidden="true">S</span>}
          <span className="sb-brand-name">Slack Bridge</span>
        </div>
        <div className="sb-toolbar">
          <span className={`sb-conn tone-${view.tone}`} role="status">
            <span className="sb-conn-dot" aria-hidden="true" />
            <span className="sb-conn-word"><strong>{view.title}</strong></span>
          </span>
          <button type="button" className="sb-head-settings" title="Settings" aria-current={page === 'settings' ? 'page' : undefined}
            onClick={() => go('settings')}>
            <Settings width={20} height={20} aria-hidden="true" /><span className="sb-head-settings-word">Settings</span>
          </button>
        </div>
      </header>
      <div className="sb-layout">
      <aside className="sb-rail">
        <nav className="sb-rail-views" aria-label="Slack Bridge">
          {PAGES.map(({ id, label, Icon }) => (
            <button key={id} type="button" className="sb-rail-item" aria-current={page === id ? 'page' : undefined}
              onClick={() => go(id)}>
              <Icon width={18} height={18} aria-hidden="true" />
              <span className="sb-rail-label">{label}</span>
              {menuCounts[id]?.you
                ? <b className="sb-rail-count" aria-label={`${menuCounts[id].value} waiting`}>{menuCounts[id].value}</b>
                : menuCounts[id] ? <span className="sb-rail-total">{menuCounts[id].value}</span> : null}
            </button>
          ))}
        </nav>
        <div className="sb-rail-foot">
          <button type="button" className="sb-rail-item" aria-current={page === 'settings' ? 'page' : undefined}
            onClick={() => go('settings')}>
            <Settings width={18} height={18} aria-hidden="true" /><span className="sb-rail-label">Settings</span>
          </button>
        </div>
      </aside>
      <main className="sb-main" ref={mainRef}>
      <div className="sb-seg-bar">
        <div className="sb-seg" role="group" aria-label="Slack Bridge views">
          {PAGES.map(({ id, label, Icon }) => {
            // Icons only in the bar; the name is the button's label and tooltip,
            // and only a count waiting on the owner shows.
            const c = menuCounts[id]?.you ? menuCounts[id] : null
            return (
              <button key={id} type="button" aria-pressed={page === id} title={label}
                aria-label={c ? `${label}, ${c.value} waiting` : label} onClick={() => go(id)}>
                <Icon width={22} height={22} aria-hidden="true" />
                {c ? <b className="sb-seg-badge" aria-hidden="true">{c.value}</b> : null}
              </button>
            )
          })}
        </div>
      </div>
      {page === 'scheduled' ? (
        <div className="sb-wrap">
          <header className="sb-page-head">
            <h1>Scheduled tasks</h1>
            <p className="sb-sub">
              People you allow can ask the bot to post on a schedule. Each post is written fresh by
              your Möbius on your AI plan and goes to the channel where it was asked for, to another
              channel the bot is in that the person asking belongs to, or as a direct message to one
              person who may use the bot (only people with full access can message someone else). A
              schedule can run hourly, at a set time on selected days, or just once. Every schedule can only search
              the web until you give it full access below. It waits while the person who set it up
              can’t use the bot. You get a notification when one is added or fails.
            </p>
          </header>
          <Schedules state={schedules} />
        </div>
      ) : page === 'channels' ? (
        <div className="sb-wrap">
          <header className="sb-page-head">
            <h1>Channels</h1>
            <p className="sb-sub">
              Before answering, the bot reads the thread, recent messages and its notes for the channel.
              Switch a channel on to let it <b>read along</b>: it checks new talk at most every 30 minutes
              (5 at Quick pace) on your AI plan, using only the web, and offers help at most
              {' '}{channels.limits.offers_per_day || 3} times a channel a day. Every channel also <b>learns</b> unless you
              switch it off: about once a day a locked-down chat with no web reads what people wrote there,
              saves the lasting facts to your <b>Memory</b> and adds learned <b>Skills</b>; when it starts, it
              reads back 30 days. A channel shared with another organisation only adds skills.
            </p>
          </header>
          <section className="sb-card">
            <Channels state={channels} />
          </section>
        </div>
      ) : page === 'skills' ? (
        <div className="sb-wrap">
          <header className="sb-page-head">
            <h1>Skills</h1>
            <p className="sb-sub">
              What the bot knows before it answers. Every chat sees each skill’s name and when to use it,
              and opens the full instructions when a request needs them.
            </p>
          </header>
          <Skills shared={shared} channels={channels} drafts={drafts} />
        </div>
      ) : page === 'team' ? (
        <div className="sb-wrap">
          <header className="sb-page-head">
            <h1>Team</h1>
            <p className="sb-sub">
              Everyone in your workspace gets <b>Limited</b>: web research and PR reviews, nothing of
              yours. Bigger tasks wait for your OK on Home. <b>Full</b> runs as you and can approve
              suggestions in Slack. Guests are ignored; outsiders appear here as requests.
            </p>
          </header>
          <section className="sb-card">
            <People state={people} />
          </section>
        </div>
      ) : page === 'integrations' ? (
        <div className="sb-wrap">
          <header className="sb-page-head">
            <h1>Integrations</h1>
            <p className="sb-sub">
              Connect the tools you use and let the bot do tasks across them. Each stays off until you
              turn it on. Then everyone with full access can use it, or only the people you choose.
            </p>
          </header>
          <Integrations integrations={integrations} audiences={audiences} people={people.people} />
        </div>
      ) : page === 'usage' ? (
        <div className="sb-wrap">
          <header className="sb-page-head">
            <h1>Usage</h1>
            <p className="sb-sub">
              How much your team uses the bot: requests people sent it, scheduled posts, offers made while
              reading along and learning runs, day by day since counting started, with how fast it answers, which
              model answered, and the tokens and estimated cost it used on your AI plan.
            </p>
          </header>
          <Usage usage={status?.usage} />
        </div>
      ) : page === 'logs' ? (
        <div className="sb-wrap">
          <header className="sb-page-head">
            <h1>Logs</h1>
            <p className="sb-sub">
              The latest requests people sent the bot in Slack, and what happened to each.
            </p>
          </header>
          <section className="sb-card">
            <h2>Recent requests</h2>
            {activity.length === 0 && <p className="sb-empty">Nothing yet. @mention the bot in Slack to try it.</p>}
            {activity.slice(0, logShown).map((a, i) => (
              <div className="sb-row" key={`${a.at}-${i}`}>
                {a.outcome === 'sent'
                  ? <CheckCircleFilled width={20} height={20} aria-hidden="true" />
                  : <ExclamationMarkCircle width={20} height={20} aria-hidden="true" />}
                <div className="sb-row-main">
                  <div className="sb-row-title">{a.name || a.user || 'Slack'} · {a.where || ''}</div>
                  <div className="sb-row-hint">
                    {a.outcome === 'sent' ? 'Sent to Möbius' : a.outcome === 'refused' ? `Turned away (${a.detail || 'not allowed'})` : `${a.outcome}${a.detail ? `: ${a.detail}` : ''}`} · {ago(a.at)}
                  </div>
                </div>
                {a.chat_id && (
                  <button type="button" className="sb-link"
                    onClick={() => openChat(a.chat_id)}>
                    <Chat width={16} height={16} />Open
                  </button>
                )}
              </div>
            ))}
            <div className="sb-actions">
              {activity.length > logShown && (
                <button type="button" className="sb-btn quiet" onClick={() => setLogShown((n) => n + LOG_PAGE)}>
                  <ChevronDown width={16} height={16} />Show more ({activity.length - logShown} older)
                </button>
              )}
              <button type="button" className="sb-btn quiet" onClick={load}><Reload width={16} height={16} />Refresh</button>
            </div>
          </section>
        </div>
      ) : page === 'settings' ? (
        <div className="sb-wrap">
          <header className="sb-page-head">
            <h1>Settings</h1>
            <p className="sb-sub">
              The Slack tokens the bridge connects with, which of its chats show in your Möbius chat list,
              and how your Slack app needs to be set up.
            </p>
          </header>
          {waitingForKeys && (
            <section className={`sb-hero tone-${view.tone}`} aria-live="polite">
              <div className="sb-orb" aria-hidden="true" />
              <div>
                <h1>{view.title}</h1>
                <p className="sb-sub">{sub}</p>
                {status?.version && <p className="sb-version">Running version {status.version}</p>}
                {!appConnected && (
                  <div className="sb-actions">
                    <button type="button" className="sb-btn quiet" onClick={() => go('home')}>
                      <Plus width={16} height={16} aria-hidden="true" />No Slack app yet? Create one on Home
                    </button>
                  </div>
                )}
              </div>
            </section>
          )}
          <section className="sb-card">
            <h2>Slack tokens</h2>
            {signin.key && (
              <div className="sb-row">
                <Key width={20} height={20} aria-hidden="true" />
                <div className="sb-row-main">
                  <div className="sb-row-title">Slack sign-in</div>
                  <div className="sb-row-hint">
                    {signinNeeded
                      ? 'The bot’s access comes from Add to Slack. Press it to sign the bridge in to your workspace.'
                      : 'The bot’s access comes from Add to Slack, and Möbius renews it by itself.'}
                  </div>
                  {signinNeeded && <div className="sb-actions"><AddToSlack token={token} signin={signin} scopes={BOT_SCOPES} small /></div>}
                </div>
                {signin.signedIn === true ? <span className="sb-badge ok">Signed in</span>
                  : signinNeeded ? <span className="sb-badge warn">Not signed in</span> : <span className="sb-badge">Checking…</span>}
              </div>
            )}
            {keyRequests.map((r) => (
              <div className="sb-row" key={r.key}>
                <Key width={20} height={20} aria-hidden="true" />
                <div className="sb-row-main">
                  <div className="sb-row-title">{r.label}</div>
                  <div className="sb-row-hint">{r.hint}</div>
                  {imagesDeclined(keys[r.key]) ? (
                    <div className="sb-row-hint">
                      You declined image downloads for this token, so the bot tells people it couldn’t
                      open their images. To allow them, open Möbius Settings › Keys.
                    </div>
                  ) : widening(keys[r.key]) && (
                    <div className="sb-row-hint">
                      To see images people send the bot, allow this token on files.slack.com. Until then,
                      the bot answers their text and tells them it couldn’t open the image.
                    </div>
                  )}
                </div>
                {badge(widening(keys[r.key]) || stateName !== 'connected' || appDeleted ? keys[r.key] : 'granted')}
              </div>
            ))}
            {!keysReady && !keyRequests.every((r) => keys[r.key] === 'granted' || imagesDeclined(keys[r.key])) && (
              <div className="sb-actions">
                <button type="button" className="sb-btn" onClick={askForKeys} disabled={asking}>
                  <Key width={18} height={18} />{asking ? 'Asking…' : imagesWaiting ? 'Allow image downloads' : signin.key ? 'Add app-level token' : 'Add Slack tokens'}
                </button>
              </div>
            )}
            <p className="sb-note">
              Tokens go into your key vault and are only ever sent to Slack: slack.com, and files.slack.com
              to download the images people send the bot. This app never sees them.
            </p>
          </section>

          <ThreadReplies />
          <ChatList state={chatList} />

          <section className="sb-card">
            <h2>Slack app settings</h2>
            <p className="sb-sub" style={{ marginBottom: 12 }}>
              Already have a Slack app, or set one up by hand? It needs these settings. An app made with
              Create new app on Home has them all.
            </p>
            <ol className="sb-steps">
              <li><b>Socket Mode</b>: turn it on, and create an app-level token with <span className="sb-chip">connections:write</span>.</li>
              <li><b>OAuth &amp; Permissions</b>: add these bot token scopes.
                <CopyList items={BOT_SCOPES} />
              </li>
              <li><b>Event Subscriptions</b>: turn on, then under bot events add:
                <CopyList items={BOT_EVENTS} />
              </li>
              <li><b>App Home</b>: turn on the Messages tab and allow people to send messages to the app.</li>
              <li><b>Interactivity &amp; Shortcuts</b>: turn it on, for the Approve and Decline buttons. With Socket Mode on, no request URL is needed.</li>
              <li><b>Reinstall</b> the app to the workspace, then copy the Bot User OAuth Token.</li>
              <li>In Slack, <b>invite the bot</b> to the channels where you want to use it: <span className="sb-chip">/invite @Möbius</span>. Only people with access on the <b>Team</b> page get answers there.</li>
            </ol>
            <SlackApp token={token} needs={NEEDS} botKey={signin.signedIn === true ? signin.key : BOT_KEY}
              botReady={stateName === 'connected' || keys[BOT_KEY] === 'granted' || signin.signedIn === true} />
          </section>

          <DeleteAppCard token={token} status={fresh ? status : null} deleted={deleted} signin={signin}
            botKey={signin.signedIn === true ? signin.key : BOT_KEY}
            botReady={!appDeleted && (stateName === 'connected' || keys[BOT_KEY] === 'granted' || signin.signedIn === true)}
            owed={owedCleanup} onDeleted={load} />
        </div>
      ) : (
      <div className="sb-wrap">
        {!waitingForKeys && (
        <section className={`sb-hero tone-${view.tone}`} aria-live="polite">
          <div className={`sb-orb ${view.tone === 'busy' ? 'busy' : ''}`} aria-hidden="true" />
          <div>
            <h1>{view.title}</h1>
            <p className="sb-sub">{sub}</p>
            {status?.version && <p className="sb-version">Running version {status.version}</p>}
            {!appDeleted && (['error', 'offline'].includes(stateName) || imagesWaiting || signinNeeded) && (
              <div className="sb-actions">
                {/* Pasting the address back happens in Settings. */}
                {signinNeeded && !signin.paste && <AddToSlack token={token} signin={signin} scopes={BOT_SCOPES} />}
                <button type="button" className="sb-btn quiet" onClick={() => go('settings')}>
                  <Settings width={16} height={16} aria-hidden="true" />Open Settings
                </button>
              </div>
            )}
          </div>
        </section>
        )}

        {error && <p className="sb-note" role="alert">{error}</p>}

        <CreateApp token={token} needs={NEEDS} keysReady={keysReady} connected={appConnected}
          asking={asking} onAddTokens={askForKeys} signin={signin} appKey={keys[APP_KEY]} liveKey={status?.bot?.key} />

        {fresh && status?.confinement === 'unavailable' && (
          <section className="sb-card sb-warn" role="status">
            <h2><ExclamationMarkCircle width={18} height={18} aria-hidden="true" />Update Möbius to use the limited levels</h2>
            <p className="sb-sub">
              This Möbius can’t keep a chat to web access yet. Until it’s updated, the bot turns away
              Limited people, reading along doesn’t look, and only
              schedules you gave full access post. Full people work as usual.
            </p>
          </section>
        )}

        <Approvals state={approvals} />
      </div>
      )}
      </main>
      </div>
    </div>
  )
}
