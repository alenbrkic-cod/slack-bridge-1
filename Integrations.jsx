import React, { useCallback, useEffect, useRef, useState } from 'react'
import { Lock, Members } from '@openai/apps-sdk-ui/components/Icon'
import { CLEANUP_FILE, orderedGrant, ResetPending, resetPending, TEAM_RESET_FILE } from './SlackApp.jsx'

// Gmail and Google Meet are optional: mobius.json lists them in
// agent.optional_connections, so Möbius asks for neither when the app is
// first opened. This page asks for one when the owner turns it on (Möbius
// draws the confirm sheet), and Full Slack chats get it from then on. Turning
// one off needs no confirmation and stops any chat that is using it.
//
// Allowing a connection Möbius has not set up yet would grant nothing usable,
// so Turn on first walks the owner through connecting it (Settings › Google,
// which only the shell can show), remembers what they were turning on, and
// asks for the allow step once they come back connected.

// Who may use each one is the owner's choice here, saved in integrations.json
// (only this page writes it; the bridge job reads it for every Full message):
// everyone with full access, or only people the owner picks among them. A
// Full person kept from one gets a Slack chat Möbius never gives it to.
// Limited people never get any: Möbius walls their chats off from the owner's
// accounts. audienceOf reads a saved rule exactly as bridge_core.audience_rule
// does: only a rule never written is for everyone, and one that can't be
// interpreted is for nobody.
const AUDIENCES = 'integrations.json'

// What each connection does for Slack, by its Möbius name.
const FEATURES = {
  'google/calendar': {
    name: 'Google Meet',
    account: 'Google',
    what: 'People who can use it ask the bot for a meeting, and it creates it on your Google Calendar with a Meet link.',
  },
  'google/gmail': {
    name: 'Gmail',
    account: 'Google',
    what: 'People who can use it have the bot draft an email; it is sent from your Gmail only after someone presses Send on the draft. The bot can also read your mail when asked.',
    // Send is an approval, not use of Gmail: bridge.py lets anyone with Full
    // press it on a draft (README, Email), as the owner chose. Said here,
    // where the owner narrows Gmail, so the exception is never a surprise.
    sendNote: 'They can also press Send on a draft someone you chose wrote, which sends it from your Gmail.',
  },
}
const ORDER = ['google/gmail', 'google/calendar']

// Provider logos (domain identity, not interface chrome).
const LOGOS = {
  'google/gmail': (
    <svg viewBox="52 42 88 66" aria-hidden="true">
      <path fill="#4285f4" d="M58 108h14V74L52 59v43c0 3.32 2.69 6 6 6" />
      <path fill="#34a853" d="M120 108h14c3.32 0 6-2.69 6-6V59l-20 15" />
      <path fill="#fbbc04" d="M120 48v26l20-15v-8c0-7.42-8.47-11.65-14.4-7.2" />
      <path fill="#ea4335" d="M72 74V48l24 18 24-18v26L96 92" />
      <path fill="#c5221f" d="M52 51v8l20 15V48l-5.6-4.2c-5.94-4.45-14.4-.22-14.4 7.2" />
    </svg>
  ),
  'google/calendar': (
    <svg viewBox="0 0 87.5 72" aria-hidden="true">
      <path fill="#00832d" d="M49.5 36l8.53 9.75 11.47 7.33 2-17.02-2-16.64-11.69 6.44z" />
      <path fill="#0066da" d="M0 51.5V66c0 3.315 2.685 6 6 6h14.5l3-10.96-3-9.54-9.95-3z" />
      <path fill="#e94235" d="M20.5 0L0 20.5l10.55 3 9.95-3 2.95-9.41z" />
      <path fill="#2684fc" d="M20.5 20.5H0v31h20.5z" />
      <path fill="#00ac47" d="M82.6 8.68L69.5 19.42v33.66l13.16 10.79c1.97 1.54 4.85.135 4.85-2.37V11c0-2.535-2.945-3.925-4.91-2.32zM49.5 36v15.5h-29V72h43c3.315 0 6-2.685 6-6V53.08z" />
      <path fill="#ffba00" d="M63.5 0h-43v20.5h29V36l20-16.57V6c0-3.315-2.685-6-6-6z" />
    </svg>
  ),
}

function Logo({ connection, name }) {
  return (
    <span className="sbi-logo" aria-hidden="true">
      {LOGOS[connection] || <span className="sbi-logo-letter">{(name || '?').slice(0, 1)}</span>}
    </span>
  )
}

export const INTEGRATIONS_CSS = `
  .sbi-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 230px), 1fr)); gap: 12px; }
  .sbi-tile { position: relative; min-height: 76px; padding: 0 20px; display: flex; align-items: center; gap: 16px;
    border: 1px solid var(--border); border-radius: 12px; background: var(--surface); color: var(--text);
    font: inherit; font-size: 16px; font-weight: 600; text-align: left; cursor: pointer;
    transition: background .15s, border-color .15s; }
  @media (hover: hover) { .sbi-tile:hover { background: var(--surface-2); } }
  .sbi-tile[aria-expanded="true"] { border-color: var(--focus-edge, var(--accent)); box-shadow: inset 0 0 0 1px var(--focus-edge, var(--accent)); }
  .sbi-tile:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .sbi-tile-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .sbi-logo { flex: none; width: 32px; height: 32px; display: grid; place-items: center; }
  .sbi-logo svg { width: 100%; height: 100%; display: block; }
  .sbi-logo-letter { width: 32px; height: 32px; border-radius: 8px; display: grid; place-items: center;
    background: var(--surface-2); font-weight: 700; }
  .sbi-dot { flex: none; display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; font-weight: 600; color: var(--green-text); }
  .sbi-dot::before { content: ''; width: 8px; height: 8px; border-radius: 50%; background: var(--green); }
  .sbi-dot.warn { color: var(--warning-text); }
  .sbi-dot.warn::before { background: var(--warning); }
  .sbi-detail { display: flex; flex-direction: column; gap: 0; }
  .sbi-detail-head { display: flex; align-items: center; gap: 14px; }
  .sbi-detail-head .sbi-logo { width: 40px; height: 40px; }
  .sbi-detail-title { flex: 1; min-width: 0; font-size: 17px; font-weight: 650; }
  .sbi-state { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-top: 10px; }
  .sbi-what { font-size: 14px; color: var(--muted); margin: 12px 0 0; line-height: 1.5; }
  .sbi-steps { margin-top: 14px; padding: 14px; border-radius: 14px; background: var(--surface-2); }
  .sbi-steps .sbi-what { margin-top: 4px; font-size: 13.5px; }
  .sbi-steps ol { list-style: none; margin: 0; padding: 0; display: grid; gap: 12px; }
  .sbi-step { display: flex; gap: 12px; align-items: flex-start; opacity: .62; }
  .sbi-step.now { opacity: 1; }
  .sbi-num { flex: none; width: 24px; height: 24px; border-radius: 99px; display: grid; place-items: center;
    font-size: 12.5px; font-weight: 700; background: var(--border); color: var(--text); }
  .sbi-step.now .sbi-num { background: var(--accent-fill); color: var(--accent-fg); }
  .sbi-step-title { font-size: 14px; font-weight: 650; line-height: 24px; }
  .sbi-actions { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 16px; }
  .sbi-detail > .sb-row-hint { margin: 8px 0 0; }
  .sbi-error { color: var(--danger-text); font-size: 13px; margin: 8px 0 0; }
  .sbi-who { margin: 18px 0 0; padding: 0; border: 0; min-width: 0; }
  .sbi-who-label { font-size: 13px; font-weight: 650; color: var(--muted); margin: 0 0 8px; padding: 0; }
  .sbi-option { display: flex; align-items: center; gap: 14px; min-height: 64px; padding: 12px 16px;
    border: 1px solid var(--border); border-radius: 12px; background: var(--surface); cursor: pointer;
    transition: background .15s, border-color .15s; }
  .sbi-option + .sbi-option { margin-top: 8px; }
  @media (hover: hover) { .sbi-option:hover { background: var(--surface-2); } }
  .sbi-option.on { background: var(--sel-fill, var(--surface-2)); border-color: var(--focus-edge, var(--accent)); }
  .sbi-option:focus-within { outline: 2px solid var(--accent); outline-offset: 2px; }
  .sbi-option-icon { flex: none; width: 20px; height: 20px; color: var(--muted); }
  .sbi-option.on .sbi-option-icon { color: var(--text); }
  .sbi-option-body { flex: 1; min-width: 0; }
  .sbi-option-title { display: block; font-size: 14.5px; font-weight: 650; }
  .sbi-option-text { display: block; font-size: 13px; color: var(--muted); margin-top: 2px; line-height: 1.45; }
  .sbi-radio { flex: none; width: 20px; height: 20px; margin: 0; accent-color: var(--accent); cursor: pointer; }
  .sbi-people { margin: 8px 0 0; padding: 4px 0 0 16px; border-left: 2px solid var(--border); }
  .sbi-person { display: flex; align-items: center; gap: 12px; min-height: 44px; cursor: pointer;
    font-size: 14px; }
  .sbi-person input { flex: none; width: 18px; height: 18px; margin: 0; accent-color: var(--accent); cursor: pointer; }
  .sbi-person-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .sbi-person-handle { color: var(--muted); font-size: 12.5px; }
  .sbi-people .sb-row-hint { margin: 6px 0 4px; }
  @media (prefers-reduced-motion: reduce) { .sbi-tile, .sbi-option { transition: none; } }
`

function api(token, path, options = {}) {
  return fetch(path, {
    ...options,
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', ...(options.headers || {}) },
  })
}

async function reason(res) {
  try {
    const body = await res.json()
    const detail = body?.detail
    return typeof detail === 'string' ? detail : detail?.message || `Möbius answered ${res.status}.`
  } catch { return `Möbius answered ${res.status}.` }
}

function openSettings(section) {
  window.parent.postMessage({ type: 'moebius:open-settings', section }, '*')
}

// The connection being turned on while the owner connects it in Settings,
// kept in app storage: Settings may replace this frame (on a phone), and the
// frame's own browser storage doesn't last. Kept for a while.
const PENDING_FILE = 'integration-connecting.json' // { connection, at }
const PENDING_TTL_MS = 2 * 60 * 60 * 1000

async function readPending() {
  const saved = await window.mobius.storage.get(PENDING_FILE).catch(() => null)
  return saved?.connection && Date.now() - saved.at < PENDING_TTL_MS ? saved.connection : ''
}

function writePending(connection) {
  window.mobius.storage.set(PENDING_FILE, connection ? { connection, at: Date.now() } : null)
    .catch(() => { /* the walk-through still works while the page stays open */ })
}

// Whether a Slack app's delete is still under way here, read from the server
// (never a cached copy); unreadable counts as yes. For what the page shows:
// orderedGrant is what keeps a grant and a reset apart.
async function deleteUnderWay() {
  const store = window.mobius.storage
  try {
    const read = (path) => (typeof store.getWithVersion === 'function'
      ? store.getWithVersion(path, 'json').then((r) => { if (r.offline) throw new Error('offline'); return r.value })
      : store.get(path))
    const [journal, reset] = await Promise.all([read(CLEANUP_FILE), read(TEAM_RESET_FILE)])
    return !!journal?.op || resetPending(reset)
  } catch {
    return true
  }
}

// Whether Turn on must connect the account in Möbius before asking to allow it.
export function needsConnecting(item) {
  return !!item && !item.connected && !!item.settings_section
}

export function useIntegrations(token, appId) {
  // null while loading; { unsupported } on a Möbius without optional connections.
  const [state, setState] = useState(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState({})
  const [connecting, setConnectingState] = useState('')
  // Set once when the app opens with a walk-through under way, so it opens on Integrations.
  const [resumeTo, setResumeTo] = useState('')
  // A Slack app's delete still under way: its journal open (CLEANUP_FILE) or
  // the bridge job's reset not done (TEAM_RESET_FILE without done_at). The
  // reset withdraws every connection, so nothing is turned on until then.
  const [resetting, setResetting] = useState(false)
  const resuming = useRef(false)

  useEffect(() => {
    let current = true
    readPending().then((connection) => {
      if (!current || !connection) return
      setConnectingState((now) => now || connection)
      setResumeTo(connection)
    })
    return () => { current = false }
  }, [])

  const setConnecting = useCallback((connection) => {
    writePending(connection)
    setConnectingState(connection)
  }, [])

  const load = useCallback(async () => {
    if (!token || !appId) return
    setResetting(await deleteUnderWay())
    try {
      const res = await api(token, `/api/apps/${appId}/connections`)
      if (res.status === 404 || res.status === 405) { setState({ unsupported: true, connections: [] }); return }
      if (!res.ok) { setState({ failed: await reason(res), connections: [] }); return }
      setState(await res.json())
    } catch {
      setState({ failed: 'Couldn’t reach Möbius. Try again in a moment.', connections: [] })
    }
  }, [token, appId])

  useEffect(() => {
    load()
    // Connecting Google happens in Möbius Settings: look again when the window comes back.
    const off = window.mobius?.onVisibilityChange?.((visible) => { if (visible) load() })
    return () => { if (typeof off === 'function') off() }
  }, [load])

  // A delete in this frame writes these files: show it at once.
  useEffect(() => {
    const store = window.mobius?.storage
    if (typeof store?.subscribe !== 'function') return undefined
    const offs = [TEAM_RESET_FILE, CLEANUP_FILE].map((path) => store.subscribe(path, () => { load() }))
    return () => offs.forEach((off) => { if (typeof off === 'function') off() })
  }, [load])

  // The job's part of a reset takes up to a minute: look again until it's done.
  useEffect(() => {
    if (!resetting) return undefined
    const timer = setInterval(() => { if (window.mobius?.visible !== false) load() }, 5000)
    return () => clearInterval(timer)
  }, [resetting, load])

  // Ask the owner to allow one connection (the shell's confirm sheet), then save it.
  const allow = useCallback(async (connection) => {
    if (typeof window.mobius?.ownerGrant?.request !== 'function') {
      throw new Error('This Möbius can’t ask for it yet. Update Möbius, then try again.')
    }
    const body = { connection }
    const confirmed = await window.mobius.ownerGrant.request('connection', {}, body)
    if (!confirmed) return
    // The sheet may have been open while a delete began. The grant is saved in
    // order with resets (orderedGrant): refused during one, and one saved
    // before a reset is withdrawn by it.
    try {
      await orderedGrant(async () => {
        const res = await api(token, `/api/apps/${appId}/connections`, { method: 'POST', body: JSON.stringify(body) })
        if (!res.ok) throw new Error(await reason(res))
        setState(await res.json())
      }, async () => {
        const res = await api(token, `/api/apps/${appId}/connections`, { method: 'DELETE', body: JSON.stringify(body) })
        if (res.ok) setState(await res.json())
      })
    } catch (err) {
      if (err instanceof ResetPending) setResetting(true)
      throw err
    }
  }, [token, appId])

  const run = useCallback(async (connection, work) => {
    setBusy(connection)
    setError((e) => ({ ...e, [connection]: '' }))
    try {
      await work()
    } catch (err) {
      setError((e) => ({ ...e, [connection]: err?.message || 'That didn’t work. Try again.' }))
    } finally {
      setBusy('')
    }
  }, [])

  const set = useCallback((connection, on) => {
    const item = state?.connections?.find((c) => c.connection === connection)
    // Not set up in Möbius yet: start the walk-through instead of allowing nothing.
    if (on && needsConnecting(item)) { setConnecting(connection); return }
    if (on && resetting) return
    if (on) setConnecting('')
    return run(connection, async () => {
      if (on) { await allow(connection); return }
      const res = await api(token, `/api/apps/${appId}/connections`, {
        method: 'DELETE', body: JSON.stringify({ connection }),
      })
      if (!res.ok) throw new Error(await reason(res))
      setState(await res.json())
    })
  }, [state, resetting, token, appId, allow, run, setConnecting])

  // Step 1 of the walk-through: Möbius's own place for this connection.
  const connect = useCallback((item) => {
    setConnecting(item.connection)
    openSettings(item.settings_section)
  }, [setConnecting])

  const cancelConnecting = useCallback(() => setConnecting(''), [setConnecting])

  // Step 2: back from Settings with the account connected, go straight on to
  // allowing it. Only while this page is on screen (the sheet needs it), once.
  useEffect(() => {
    if (!connecting || !state?.connections || resuming.current || resetting) return
    const item = state.connections.find((c) => c.connection === connecting)
    if (!item || item.allowed) { setConnecting(''); return }
    if (!item.connected) return
    if (window.mobius?.visible === false) return
    resuming.current = true
    setConnecting('')
    run(item.connection, () => allow(item.connection)).finally(() => { resuming.current = false })
  }, [connecting, state, resetting, allow, run, setConnecting])

  return { state, busy, error, connecting, resumeTo, resetting, set, connect, cancelConnecting, reload: load }
}

// integrations.json as saved: null when there is no file (never written).
export function useAudiences() {
  const [file, setFile] = useState(null)
  const [loaded, setLoaded] = useState(false)
  const [saving, setSaving] = useState('')
  const [error, setError] = useState('')

  const reload = useCallback(async () => {
    try {
      setFile(await window.mobius.storage.get(AUDIENCES))
      setLoaded(true)
    } catch {
      setError('Couldn’t load who can use each integration. Try again in a moment.')
    }
  }, [])

  useEffect(() => { reload() }, [reload])

  // One edit, applied to the file as saved now, so other integrations' rules
  // and edits made elsewhere stay; written only if nobody wrote it since it
  // was read (If-Match, or create-only when there was no file). shown: the
  // rule the owner was looking at; if the saved one differs (another window,
  // or a deleted Slack app's reset cleared it) nothing is saved and the page
  // shows the saved one. change gets that rule and answers the new entry.
  const save = useCallback(async (connection, shown, change) => {
    const store = window.mobius.storage
    setSaving(connection)
    setError('')
    try {
      if (typeof store.getWithVersion !== 'function' || typeof store.durableWrite !== 'function') {
        throw new Error('This Möbius can’t save safely yet')
      }
      for (let tries = 0; tries < 3; tries++) {
        const read = await store.getWithVersion(AUDIENCES, 'json')
        if (read.offline) throw new Error('offline')
        const current = read.value ?? null
        // A file with no version to check against is never overwritten.
        if (current !== null && !read.version) throw new Error('no version')
        const now = audienceOf(current, connection)
        if (!sameAudience(now, shown)) {
          setFile(current)
          setError('Who can use it changed elsewhere (or your Team list was reset), so nothing was saved. This is how it’s saved now.')
          return
        }
        const table = current === null ? {} : validFile(current) ? { ...current.audiences } : nobodyBut(connection)
        table[connection] = change(now)
        const next = { audiences: table, updated_at: Date.now() }
        try {
          const done = await store.durableWrite(AUDIENCES, next, current === null ? { ifNoneMatch: true } : { ifMatch: read.version })
          if (done?.durability !== 'synced') throw new Error('not saved')
          setFile(next)
          return
        } catch (err) {
          if (err?.code !== 'conflict') throw err
        }
      }
      throw new Error('kept changing')
    } catch {
      setError('Couldn’t save that. Nothing was changed.')
      reload()
    } finally {
      setSaving('')
    }
  }, [reload])

  return { audiences: file, loaded, saving, error, save, reload }
}

const FULL_AUDIENCE = { who: 'full', people: [] }
const UNREADABLE = { who: 'invalid', people: [] }
const isObject = (value) => !!value && typeof value === 'object' && !Array.isArray(value)

// A saved file must hold an audiences table ({} included): anything else,
// a bare {} too, is a saved choice nobody can read.
function validFile(file) {
  return isObject(file) && isObject(file.audiences)
}

// A file that can't be read is rebuilt around the one rule being saved, the
// others for nobody, as the job reads them now: saving one never opens another.
function nobodyBut(connection) {
  return Object.fromEntries(ORDER.filter((c) => c !== connection).map((c) => [c, { who: 'chosen', people: [] }]))
}

// One integration's rule as saved, read as bridge_core.audience_rule reads
// it: { who: 'full' | 'chosen' | 'invalid', people }. file: null when there
// is no file, which (alone with a missing entry) means everyone with Full.
export function audienceOf(file, connection) {
  if (file === null || file === undefined) return FULL_AUDIENCE
  if (!validFile(file)) return UNREADABLE
  const table = file.audiences
  if (!(connection in table)) return FULL_AUDIENCE
  const entry = table[connection]
  if (!isObject(entry)) return UNREADABLE
  if (entry.who === 'full') return FULL_AUDIENCE
  if (entry.who !== 'chosen' || !Array.isArray(entry.people)) return UNREADABLE
  if (!entry.people.every((p) => isObject(p) && typeof p.id === 'string' && p.id)) return UNREADABLE
  return { who: 'chosen', people: entry.people }
}

function sameAudience(a, b) {
  if (a.who !== b.who) return false
  const ids = (x) => x.people.map((p) => p.id).sort().join('\n')
  return ids(a) === ids(b)
}

// The tile's short note on who it's for, when the owner narrowed it.
function audienceNote(audience) {
  if (audience.who === 'full') return ''
  if (audience.who === 'invalid') return 'Nobody until you choose'
  const n = audience.people.length
  return n === 0 ? 'Nobody chosen' : n === 1 ? `Only ${audience.people[0].name || '1 person'}` : `Only ${n} people`
}

function WhoCanUse({ item, feature, audiences, fullPeople }) {
  const audience = audienceOf(audiences.audiences, item.connection)
  const chosen = new Set(audience.people.map((p) => p.id))
  const name = `who-${item.connection}`
  const off = !audiences.loaded || audiences.saving === item.connection
  const choose = (who) => {
    if (who === audience.who) return
    audiences.save(item.connection, audience, (now) => (who === 'full' ? { who: 'full' }
      : { who: 'chosen', people: now.who === 'chosen' ? now.people : [] }))
  }
  // Adds or removes this one person from the list as saved now.
  const toggle = (person) => {
    const adding = !chosen.has(person.id)
    audiences.save(item.connection, audience, (now) => ({
      who: 'chosen',
      people: adding
        ? [...now.people.filter((p) => p.id !== person.id), { id: person.id, name: person.name || person.id }]
        : now.people.filter((p) => p.id !== person.id),
    }))
  }
  // Someone chosen earlier who no longer has full access stays saved (they
  // get it back if raised again) but isn't offered.
  return (
    <fieldset className="sbi-who">
      <legend className="sbi-who-label">Who can use it?</legend>
      {audience.who === 'invalid' && (
        <p className="sbi-error" role="alert" style={{ margin: '0 0 8px' }}>
          Couldn’t read who can use {feature.name}, so nobody in Slack can use it until you choose again.
        </p>
      )}
      <label className={`sbi-option${audience.who === 'full' ? ' on' : ''}`}>
        <Members className="sbi-option-icon" aria-hidden="true" />
        <span className="sbi-option-body">
          <span className="sbi-option-title">Everyone with full access</span>
          <span className="sbi-option-text">
            Anyone you gave Full on the Team page can use {feature.name} through the bot.
          </span>
        </span>
        <input type="radio" className="sbi-radio" name={name} checked={audience.who === 'full'}
          onChange={() => choose('full')} disabled={off} />
      </label>
      <label className={`sbi-option${audience.who === 'chosen' ? ' on' : ''}`}>
        <Lock className="sbi-option-icon" aria-hidden="true" />
        <span className="sbi-option-body">
          <span className="sbi-option-title">Only people you choose</span>
          <span className="sbi-option-text">
            Only the people you tick below. Everyone else with full access can still use the bot, without {feature.name}.
            {feature.sendNote ? ` ${feature.sendNote}` : ''}
          </span>
        </span>
        <input type="radio" className="sbi-radio" name={name} checked={audience.who === 'chosen'}
          onChange={() => choose('chosen')} disabled={off} />
      </label>
      {audience.who === 'chosen' && (
        <div className="sbi-people" role="group" aria-label={`People who can use ${feature.name}`}>
          {fullPeople.length === 0 ? (
            <p className="sb-row-hint">Nobody has full access yet. Give someone Full on the Team page to choose them here.</p>
          ) : (
            <>
              {chosen.size === 0 && <p className="sb-row-hint">Nobody in Slack can use {feature.name} until you tick someone.</p>}
              {fullPeople.map((p) => (
                <label className="sbi-person" key={p.id}>
                  <input type="checkbox" checked={chosen.has(p.id)} onChange={() => toggle(p)} disabled={off} />
                  <span className="sbi-person-name">
                    {p.name || p.id}{p.handle ? <span className="sbi-person-handle"> · @{p.handle}</span> : null}
                  </span>
                </label>
              ))}
            </>
          )}
        </div>
      )}
      {audiences.error && <p className="sbi-error" role="alert">{audiences.error}</p>}
      <p className="sb-row-hint">
        People with Limited access can’t use {feature.name} either way: Möbius keeps their chats away from your accounts.
        Tasks you approve yourself, and schedules you gave full access, can use it.
      </p>
    </fieldset>
  )
}

function Status({ item }) {
  if (item.allowed && item.connected) return <span className="sb-badge ok">On</span>
  if (item.allowed) return <span className="sb-badge warn">On, {item.name} not connected</span>
  return <span className="sb-badge">Off</span>
}

// Turn on for an account Möbius hasn't connected: connect it first, then allow.
function ConnectSteps({ item, feature, onConnect, onCancel }) {
  const account = feature.account || item.name
  const where = item.managed_in || 'Möbius Settings'
  return (
    <div className="sbi-steps" role="group" aria-label={`Turn on ${feature.name}`}>
      <ol>
        <li className="sbi-step now">
          <span className="sbi-num" aria-hidden="true">1</span>
          <div>
            <div className="sbi-step-title">Connect {account} to Möbius</div>
            <p className="sbi-what">
              {account} isn’t connected to this Möbius yet. You’ll set it up in {where}: one sign-in
              that Möbius keeps for you, so Slack Bridge never sees your password.
            </p>
          </div>
        </li>
        <li className="sbi-step">
          <span className="sbi-num" aria-hidden="true">2</span>
          <div>
            <div className="sbi-step-title">Allow Slack Bridge to use your {item.name}</div>
            <p className="sbi-what">When you come back connected, Möbius asks you to allow it.</p>
          </div>
        </li>
      </ol>
      <div className="sbi-actions">
        <button type="button" className="sb-btn" onClick={() => onConnect(item)}>Connect {account}</button>
        <button type="button" className="sb-btn quiet" onClick={onCancel}>Cancel</button>
      </div>
    </div>
  )
}

// The tile's small status mark: on, or on but the account isn't connected.
function TileState({ item, note }) {
  if (item.allowed && item.connected) return <span className="sbi-dot">{note ? `On · ${note}` : 'On'}</span>
  if (item.allowed) return <span className="sbi-dot warn">Needs {item.name}</span>
  return null
}

function Detail({ item, feature, integrations, audiences, fullPeople }) {
  const { busy, error, connecting, resetting, set, connect, cancelConnecting } = integrations
  const account = feature.account || item.name
  const walking = connecting === item.connection && needsConnecting(item) && !item.allowed
  const working = busy === item.connection
  return (
    <section className="sb-card sbi-detail" id={`sbi-detail-${item.connection}`} aria-label={feature.name}>
      <div className="sbi-detail-head">
        <Logo connection={item.connection} name={feature.name} />
        <div className="sbi-detail-title">{feature.name}</div>
        <Status item={item} />
      </div>
      {feature.what && <p className="sbi-what">{feature.what}</p>}
      {!item.connected && !walking && (
        <p className="sb-row-hint">
          {item.allowed ? `Connect ${account} so the bot can use it.` : `Turning it on connects ${account} first.`}
        </p>
      )}
      {walking && <ConnectSteps item={item} feature={feature} onConnect={connect} onCancel={cancelConnecting} />}
      {error[item.connection] && <p className="sbi-error" role="alert">{error[item.connection]}</p>}
      {!walking && (
        <div className="sbi-actions">
          {item.allowed ? (
            <>
              {needsConnecting(item) && (
                <button type="button" className="sb-btn" onClick={() => connect(item)}>Connect {account}</button>
              )}
              <button type="button" className="sb-btn quiet" disabled={working}
                onClick={() => set(item.connection, false)}>
                {working ? 'Turning off…' : 'Turn off'}
              </button>
            </>
          ) : (
            <button type="button" className="sb-btn" disabled={working || resetting}
              onClick={() => set(item.connection, true)}>
              {working ? 'Asking…' : 'Turn on'}
            </button>
          )}
        </div>
      )}
      {resetting && !item.allowed && (
        <p className="sb-row-hint" role="status">
          Slack Bridge is still turning integrations off after your Slack app was deleted. You can turn {feature.name} on again in a minute.
        </p>
      )}
      <WhoCanUse item={item} feature={feature} audiences={audiences} fullPeople={fullPeople} />
    </section>
  )
}

export function Integrations({ integrations, audiences, people }) {
  const { state, connecting } = integrations
  // The open tile; a walk-through in progress opens its own.
  const [open, setOpen] = useState(connecting || '')
  useEffect(() => { if (connecting) setOpen(connecting) }, [connecting])
  if (state === null) return <section className="sb-card"><p className="sb-empty">Loading…</p></section>
  if (state.unsupported) {
    return (
      <section className="sb-card">
        <p className="sb-empty">
          This Möbius can’t turn integrations on one at a time yet. Update Möbius to use Gmail and Google Meet from Slack.
        </p>
      </section>
    )
  }
  if (state.failed) return <section className="sb-card"><p className="sbi-error" role="alert">{state.failed}</p></section>
  if (state.connections.length === 0) return <section className="sb-card"><p className="sb-empty">No integrations are available.</p></section>
  const items = [...state.connections].sort((a, b) => ORDER.indexOf(a.connection) - ORDER.indexOf(b.connection))
  const featureOf = (item) => FEATURES[item.connection] || { name: item.name, what: '' }
  const current = items.find((item) => item.connection === open)
  const fullPeople = (people || []).filter((p) => p.level === 'full')
  return (
    <>
      <div className="sbi-grid">
        {items.map((item) => {
          const feature = featureOf(item)
          const isOpen = open === item.connection
          return (
            <button type="button" className="sbi-tile" key={item.connection}
              aria-expanded={isOpen} aria-controls={isOpen ? `sbi-detail-${item.connection}` : undefined}
              onClick={() => setOpen(isOpen ? '' : item.connection)}>
              <Logo connection={item.connection} name={feature.name} />
              <span className="sbi-tile-name">{feature.name}</span>
              <TileState item={item} note={audienceNote(audienceOf(audiences.audiences, item.connection))} />
            </button>
          )
        })}
      </div>
      {current && <Detail item={current} feature={featureOf(current)} integrations={integrations}
        audiences={audiences} fullPeople={fullPeople} />}
    </>
  )
}
