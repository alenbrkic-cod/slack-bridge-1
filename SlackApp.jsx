import React, { useCallback, useEffect, useRef, useState } from 'react'
import { CheckCircleFilled, ExclamationMarkCircle, ExternalLink, Key, Reload, Trash } from '@openai/apps-sdk-ui/components/Icon'
import { SIGNIN_FILE } from './SignIn.jsx'

// Keeps the bridge's own Slack app's permissions and events in step with what
// the bridge needs, through Slack's app manifest API: the same way Slack Bot
// Maker edits its bots. It only ever adds what is missing and keeps anything
// else the app has; Slack then asks for one reinstall when permissions grew.
//
// The workspace's app configuration token (Bot Maker's slack-config-token)
// stays in the key vault: the window borrows it for exactly the manifest
// export and update methods and never sees it.

export const CONFIG_KEY = 'slack-config-token'
export const BOT_KEY = 'slack-bot-token'
const APP_KEY = 'slack-app-token'
const SAVED = 'slack-app.json' // { appId, checkedAt }
const CREATED = 'created-app.json' // CreateApp.jsx's app being set up
const CONFIG_TOKEN_PAGE = 'https://api.slack.com/apps'

// What each use of the configuration token asks the vault for. Each asks
// only for the manifest methods it calls; a grant that lacks some waits for
// the owner to widen it, and keeps working for what it already covers.
export const configRequest = (methods, reason) => ({
  key: CONFIG_KEY,
  reason,
  sites: [{ host: 'slack.com', methods: ['POST'], paths: methods.map((m) => `/api/apps.manifest.${m}`) }],
})
const CONFIG_REQUEST = configRequest(['export', 'update'],
  'Reads and updates the Slack Bridge app\'s own permissions and events through Slack\'s app manifest API.')

export const SLACK_APP_CSS = `
  .sba-list { margin: 4px 0 0; padding: 0; list-style: none; }
  .sba-item { display: flex; gap: 10px; align-items: flex-start; padding: 7px 0; font-size: 14px; line-height: 1.4; }
  .sba-item svg { flex: none; margin-top: 1px; }
  .sba-item.ok svg { color: var(--green-text); }
  .sba-item.missing svg { color: var(--warning-text); }
  .sba-item code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12.5px; }
  .sba-msg { font-size: 14px; line-height: 1.5; margin: 0; }
  .sba-msg.bad { color: var(--danger-text); }
  .sba-done { padding: 12px; border-radius: 12px; font-size: 14px; line-height: 1.5;
    background: color-mix(in srgb, var(--green) 10%, transparent); }
  .sba-steps { margin: 10px 0 0; padding-left: 20px; display: flex; flex-direction: column; gap: 8px;
    font-size: 14px; line-height: 1.5; }
  .sba-steps a { color: var(--accent-text); }
  .sba-steps code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12.5px;
    padding: 1px 6px; border-radius: 6px; background: var(--surface-2); }
  .sba-hint { font-size: 13px; color: var(--muted); line-height: 1.5; margin: 12px 0 0; }
  .sba-done a { color: var(--accent-text); font-weight: 600; display: inline-flex; align-items: center; gap: 4px; }
  .sba-fold { margin-top: 16px; border-top: 1px solid var(--border); padding-top: 8px; }
  .sba-fold > summary { cursor: pointer; min-height: 44px; display: flex; align-items: center; gap: 8px;
    font-size: 14px; font-weight: 600; list-style: none; border-radius: 8px; }
  .sba-fold > summary::-webkit-details-marker { display: none; }
  .sba-fold > summary::before { content: ''; width: 7px; height: 7px; flex: none; margin: 0 4px 0 2px;
    border-right: 2px solid var(--muted); border-bottom: 2px solid var(--muted); transform: rotate(-45deg); }
  .sba-fold[open] > summary::before { transform: rotate(45deg); }
  .sba-fold > summary:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .sba-fold > summary span { font-weight: 400; color: var(--muted); }
  .sba-body { padding: 4px 0 4px; }
  @media (prefers-reduced-motion: no-preference) { .sba-fold > summary::before { transition: transform .15s; } }
`

// Which of the bridge's needs this exported manifest lacks, and the manifest
// with them added. Nothing the app already has is removed or changed.
export function planUpdate(manifest, { scopes, events }) {
  const m = manifest || {}
  const haveScopes = new Set(m.oauth_config?.scopes?.bot || [])
  const subs = m.settings?.event_subscriptions || {}
  const haveEvents = new Set(subs.bot_events || [])
  const home = m.features?.app_home || {}
  const missing = {
    scopes: scopes.filter((s) => !haveScopes.has(s)),
    events: events.filter((e) => !haveEvents.has(e)),
    socket: m.settings?.socket_mode_enabled !== true,
    interactive: m.settings?.interactivity?.is_enabled !== true,
    messages: home.messages_tab_enabled !== true || home.messages_tab_read_only_enabled === true,
  }
  const needed = missing.scopes.length || missing.events.length || missing.socket || missing.messages
    || missing.interactive
  if (!needed) return { missing, next: null }
  const oauth = m.oauth_config || {}
  const next = {
    ...m,
    oauth_config: { ...oauth, scopes: { ...(oauth.scopes || {}), bot: [...haveScopes, ...missing.scopes] } },
    settings: {
      ...(m.settings || {}),
      socket_mode_enabled: true,
      // With Socket Mode, button presses arrive over the same connection: no request URL.
      interactivity: { ...(m.settings?.interactivity || {}), is_enabled: true },
      event_subscriptions: { ...subs, bot_events: [...haveEvents, ...missing.events] },
    },
    features: {
      ...(m.features || {}),
      app_home: { ...home, messages_tab_enabled: true, messages_tab_read_only_enabled: false },
    },
  }
  return { missing, next }
}

// code: Slack's own error code, when Slack refused the call.
export class Problem extends Error {
  constructor(kind, message, code = '') { super(message); this.kind = kind; this.code = code }
}

// A token Slack no longer takes. The configuration token is asked for again
// in a window over the app (freshConfigToken); any other key is replaced in
// Settings › Keys.
const STALE = {
  token_expired: 'has expired (they last 12 hours)',
  invalid_auth: 'wasn\'t accepted',
  token_revoked: 'was revoked',
}

const SLACK_WORDS = {
  app_not_found: 'Slack can\'t find the bridge\'s app, or your configuration token can\'t manage it. The token must come from someone who can manage this Slack app.',
  no_permission: 'Your configuration token isn\'t allowed to manage the bridge\'s Slack app.',
  ratelimited: 'Slack asked us to slow down. Try again in a minute.',
  too_many_apps: 'This Slack workspace has reached its limit of apps.',
  missing_scope: 'This configuration token lacks a permission Slack needs. Generate a fresh one on api.slack.com/apps.',
}

// headers: extra request headers (Create's X-Vault-Keep); onHeaders gets the
// answer's headers, before Slack's verdict is read.
export async function slackCall(token, key, method, params, { headers = {}, onHeaders } = {}) {
  let res
  try {
    res = await fetch(`/api/keys/use/${key}/slack.com/api/${method}`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/x-www-form-urlencoded', ...headers },
      body: new URLSearchParams(params).toString(),
    })
  } catch {
    throw new Problem('network', 'Couldn\'t reach Slack. Check the connection and try again.')
  }
  onHeaders?.(res.headers)
  if (res.status === 409) {
    const refused = await res.clone().json().catch(() => null)
    const code = refused?.code || refused?.detail?.code
    if (code === 'not_signed_in' || code === 'reauth_required') {
      throw new Problem('signin', code === 'reauth_required'
        ? 'Slack signed Slack Bridge out. Press Add to Slack to sign in again.'
        : 'Slack Bridge isn\'t added to Slack yet. Press Add to Slack first.')
    }
  }
  // The vault marks its own answers X-Vault-Denied. X-Vault-Key on one (or
  // error "upstream") means the request had already gone to Slack when it
  // failed, so Slack may have acted: that is no refusal ('network', unknown).
  if (res.headers.get('X-Vault-Denied')) {
    const answer = await res.clone().json().catch(() => null)
    if (res.headers.get('X-Vault-Key') || answer?.error === 'upstream') {
      throw new Problem('network', 'Slack’s answer didn’t come back through Möbius.')
    }
    throw new Problem('vault', 'Slack Bridge isn\'t allowed to use that token yet.')
  }
  const body = await res.json().catch(() => null)
  // Slack answers 200 with { ok }; anything else (a gateway timeout, another
  // shape) says nothing about what Slack did.
  if (!body || res.status !== 200 || typeof body.ok !== 'boolean') {
    throw new Problem('network', `Slack answered unexpectedly (HTTP ${res.status}).`)
  }
  if (body.ok) return body
  const code = body.error || 'unknown_error'
  if (STALE[code]) {
    throw key === CONFIG_KEY
      ? new Problem('stale-config', `Slack says your configuration token ${STALE[code]}.`, code)
      : new Problem('slack', `Slack says ${key} ${STALE[code]}. Replace it in Settings › Keys.`, code)
  }
  if (code === 'invalid_manifest') {
    const details = (body.errors || []).map((e) => e.message).join('; ')
    throw new Problem('slack', `Slack refused these settings${details ? `: ${details}` : '.'}`, code)
  }
  throw new Problem('slack', SLACK_WORDS[code] || `Slack said: ${code}.`, code)
}

// The bridge's own Slack app, found from its bot token (or its Add to Slack sign-in).
export async function findAppId(token, botKey) {
  const who = await slackCall(token, botKey, 'auth.test', {})
  const info = await slackCall(token, botKey, 'bots.info', { bot: who.bot_id })
  if (!info.bot?.app_id) throw new Problem('slack', 'Slack didn\'t say which app the bot belongs to.')
  return info.bot.app_id
}

// Answers granted, pending, denied or paused. A grant that doesn't cover
// every method asked for waits on the owner's answer to widening it.
export async function askForConfigKey(token, request = CONFIG_REQUEST) {
  const res = await fetch('/api/keys/requests', {
    method: 'POST',
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
    body: JSON.stringify(request),
  })
  if (!res.ok) throw new Problem('network', 'Möbius couldn\'t reach your key vault.')
  const body = await res.json()
  if (body.status === 'granted' && body.sites_not_allowed?.length) {
    return body.sites_request === 'denied' ? 'denied' : 'pending'
  }
  return body.status
}

async function keyAsk(token, body) {
  const res = await fetch('/api/keys/requests', {
    method: 'POST',
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  const answer = await res.json().catch(() => null)
  if (!res.ok) throw new Problem('network', answer?.detail || 'Möbius couldn\'t reach your key vault.')
  return answer
}

const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

// Where the owner answers this app's key request: only Möbius's window over
// the app, which the Möbius workspace draws. Settings › Keys answers agents'
// requests, not an app's, and the app's own page draws no window.
export const ANSWER_WHERE = 'in the window over this app (if no window shows, as on this app’s own page, open Slack Bridge in Möbius: the window shows there)'

// Asks to borrow the configuration token and, while the owner answers
// (pasting the token there if it's new), waits for that answer, so the button
// they pressed carries on by itself. Asking again only reads the answer.
// Resolves granted, denied or paused, or 'gone' once live() is false, also
// when it turns false while a read is on its way: live() names the press
// this wait belongs to, so a card that went away or a Stop waiting acts on
// nothing. onWaiting runs once, when the owner has to answer first. Three
// failed reads in a row throw, so the card says why and can be pressed again.
export async function waitForConfigKey(token, request = CONFIG_REQUEST, { live = () => true, onWaiting } = {}) {
  let status = await askForConfigKey(token, request)
  if (!live()) return 'gone'
  if (status === 'pending') onWaiting?.()
  let failed = 0
  while (status === 'pending') {
    await pause(2000)
    if (!live()) return 'gone'
    if (window.mobius.visible === false) continue
    try {
      status = await askForConfigKey(token, request)
      failed = 0
    } catch {
      if (++failed >= 3) throw new Problem('network', 'Möbius stopped answering while waiting for your OK on the Slack configuration token. Try again.')
    }
    if (!live()) return 'gone'
  }
  return status
}

// Slack rejected the configuration token: Möbius asks the owner, in a window
// over this app, to paste a fresh one; the app never sees it. Resolves
// 'saved' once pasted, 'declined' on Not now, 'gone' once live() is false,
// or the key's status when the app may not use it ('paused', 'pending').
export async function freshConfigToken(token, live = () => true) {
  const asked = await keyAsk(token, {
    key: CONFIG_KEY, renew: true,
    reason: 'Slack stopped accepting the configuration token. Paste a fresh one from api.slack.com/apps.',
  })
  if (asked.status !== 'granted') return asked.status
  for (;;) {
    await pause(2000)
    if (!live()) return 'gone'
    if (window.mobius.visible === false) continue
    const now = await keyAsk(token, { key: CONFIG_KEY })
    if (now.status !== 'granted') return now.status
    if (now.renew === 'denied') return 'declined'
    if (!now.renew) return 'saved'
  }
}

export const FRESH_WORDS = {
  waiting: 'Paste a fresh one in the window over this app. Get it from Slack’s apps page, under Your App Configuration Tokens.',
  declined: 'Nothing changed.',
  paused: `Slack Bridge’s use of ${CONFIG_KEY} is paused. Switch it back on in Settings › Keys.`,
}

const LABEL = {
  socket: 'Socket Mode on',
  interactive: 'Interactivity on, for the Approve and Decline buttons',
  messages: 'App Home Messages tab on, and people may send messages',
}

export function SlackApp({ token, needs, botReady, botKey = BOT_KEY }) {
  // phase: idle | checking | needs-key | ready | saving | saved | error
  const [phase, setPhase] = useState('idle')
  const [message, setMessage] = useState('')
  const [appId, setAppId] = useState('')
  const [plan, setPlan] = useState(null)
  const [manifest, setManifest] = useState(null)
  const [reinstall, setReinstall] = useState(false)
  const [stale, setStale] = useState('') // Slack's words, while the owner declined a fresh token
  const [waiting, setWaiting] = useState(false) // a check waits for the owner's OK on the token
  const live = useRef(true)
  const press = useRef(null) // the Check press a wait belongs to; Stop waiting clears it
  // The bot a check and its plan were made for (index.jsx passes the signed-in
  // key once Add to Slack signs in). A check or plan for another bot is
  // dropped, with the app it found or remembered, so nothing it offers is
  // sent to the wrong app.
  const botNow = useRef(botKey)
  botNow.current = botKey
  const botSeen = useRef(botKey)
  useEffect(() => () => { live.current = false }, [])
  useEffect(() => {
    if (botSeen.current === botKey) return
    botSeen.current = botKey
    press.current = null
    setWaiting(false); setPlan(null); setManifest(null); setAppId(''); setStale(''); setReinstall(false)
    setPhase('idle'); setMessage('')
  }, [botKey])

  function stopWaiting() {
    press.current = null
    setWaiting(false); setPhase('idle'); setMessage('')
  }

  // Slack rejected the configuration token: ask for a fresh one over this
  // window. True once it's pasted, so the caller tries again.
  const renewed = useCallback(async (words) => {
    setPhase('renewing'); setStale(''); setMessage(`${words} ${FRESH_WORDS.waiting}`)
    let result
    try { result = await freshConfigToken(token, () => live.current) } catch (err) { result = err.message }
    if (result === 'saved') return true
    if (result === 'gone') return false
    setPhase('error')
    setStale(result === 'declined' ? words : '')
    setMessage(result === 'declined' ? `${words} ${FRESH_WORDS.declined}`
      : result === 'paused' ? FRESH_WORDS.paused : `${words} ${typeof result === 'string' ? result : ''}`.trim())
    return false
  }, [token])

  const check = useCallback(async () => {
    const mine = {}
    press.current = mine
    const bot = botKey
    const current = () => live.current && press.current === mine && botNow.current === bot
    setPhase('checking'); setMessage('')
    try {
      const status = await waitForConfigKey(token, CONFIG_REQUEST, {
        live: current,
        onWaiting: () => { setWaiting(true); setMessage(`Allow Slack Bridge to use your Slack configuration token ${ANSWER_WHERE}. If you don’t have one, create it under “Your App Configuration Tokens” on api.slack.com/apps and paste it there. Checking carries on by itself.`) },
      })
      if (status === 'gone') return
      setWaiting(false)
      if (status !== 'granted') {
        setPhase('needs-key')
        setMessage(status === 'denied'
          ? 'You declined Slack Bridge’s use of your Slack configuration token. Allow it in Settings › Keys › slack-config-token to edit the app from here.'
          : status === 'paused'
            ? 'Slack Bridge’s use of your Slack configuration token is paused. Switch it back on in Settings › Keys › slack-config-token.'
            : 'Möbius couldn’t tell whether Slack Bridge may use your Slack configuration token. Check again.')
        return
      }
      setMessage('')
      const id = appId || await findAppId(token, bot)
      if (!current()) return
      setAppId(id)
      const exported = await slackCall(token, CONFIG_KEY, 'apps.manifest.export', { app_id: id })
      if (!current()) return
      setManifest(exported.manifest)
      setPlan(planUpdate(exported.manifest, needs))
      setPhase('ready')
      try { await window.mobius.storage.set(SAVED, { appId: id, checkedAt: Date.now() }) } catch { /* only a hint */ }
    } catch (err) {
      if (!current()) return
      setWaiting(false)
      if (err.kind === 'stale-config') { if (await renewed(err.message)) check(); return }
      setPhase('error'); setMessage(err.message || 'Couldn’t check the Slack app.')
    }
  }, [token, appId, needs, botKey, renewed]) // eslint-disable-line react-hooks/exhaustive-deps

  // Remember the app found last time, so a check skips that lookup. Checking
  // itself waits for a tap: configuration tokens last 12 hours, so checking on
  // every open mostly reported an expired token.
  useEffect(() => {
    window.mobius.storage.get(SAVED).then((saved) => {
      if (saved?.appId) setAppId(saved.appId)
    }).catch(() => {})
  }, [])

  async function save() {
    if (!plan?.next) return
    const bot = botKey
    const id = appId
    setPhase('saving'); setMessage('')
    try {
      // The app checked must be the one the bridge's bot belongs to now: a
      // remembered app id, or a check from before the bot changed, isn't proof.
      const now = await findAppId(token, bot)
      if (!live.current || botNow.current !== bot) return
      if (now !== id) {
        setPlan(null); setManifest(null); setAppId('')
        setPhase('error')
        setMessage('The bridge’s bot belongs to a different Slack app than the one checked, so nothing was changed. Check again.')
        return
      }
      const result = await slackCall(token, CONFIG_KEY, 'apps.manifest.update', {
        app_id: id, manifest: JSON.stringify(plan.next),
      })
      setReinstall(!!result.permissions_updated)
      setManifest(plan.next)
      setPlan(planUpdate(plan.next, needs))
      setPhase('saved')
    } catch (err) {
      if (err.kind === 'stale-config') { if (await renewed(err.message)) save(); return }
      setPhase('error'); setMessage(err.message || 'Couldn’t update the Slack app.')
    }
  }

  const busy = phase === 'checking' || phase === 'saving' || phase === 'renewing'
  const items = plan ? [
    ...needs.scopes.map((s) => ({ key: s, text: <>Permission <code>{s}</code></>, ok: !plan.missing.scopes.includes(s) })),
    ...needs.events.map((e) => ({ key: e, text: <>Event <code>{e}</code></>, ok: !plan.missing.events.includes(e) })),
    { key: 'socket', text: LABEL.socket, ok: !plan.missing.socket },
    { key: 'interactive', text: LABEL.interactive, ok: !plan.missing.interactive },
    { key: 'messages', text: LABEL.messages, ok: !plan.missing.messages },
  ] : []
  const missingCount = items.filter((i) => !i.ok).length
  const name = manifest?.display_information?.name

  return (
    <details className="sba-fold">
      <summary>Check and fix it from Möbius <span>(optional)</span></summary>
      <div className="sba-body">
      {!botReady ? (
        <p className="sba-msg">Add the Slack tokens first. Then Slack Bridge can check and edit its Slack app’s permissions from here.</p>
      ) : !plan ? (
        <>
          <p className="sba-msg">Instead of the steps above, Möbius can check the bridge’s Slack app and add any permission or event it’s missing. Useful when a new version of the bridge needs something new.</p>
          <p className="sba-msg" style={{ marginTop: 10 }}>Editing uses a Slack <b>configuration token</b>. It stays in your Möbius key vault and is only ever sent to slack.com. This app never sees it. If Slack Bot Maker is connected to this workspace, the same token works, and you only allow it.</p>
          <ol className="sba-steps">
            <li>Open <a href={CONFIG_TOKEN_PAGE} target="_blank" rel="noreferrer">Slack’s apps page</a>, scroll to <b>Your App Configuration Tokens</b> and press <b>Generate Token</b>.</li>
            <li>Pick the bridge’s workspace, then copy the <b>Access Token</b> (it starts with <code>xoxe.xoxp-</code>).</li>
            <li>Press <b>Check Slack app</b> below. Möbius asks you to allow it, and that’s where you paste the token.</li>
          </ol>
        </>
      ) : null}

      {plan && (
        <>
          <p className="sba-msg">
            {missingCount === 0
              ? <>{name ? <b>{name}</b> : 'The Slack app'} has everything the bridge needs.</>
              : <>{name ? <b>{name}</b> : 'The Slack app'} is missing {missingCount} {missingCount === 1 ? 'thing' : 'things'} the bridge needs.</>}
          </p>
          {missingCount > 0 && (
            <ul className="sba-list">
              {items.filter((i) => !i.ok).map((i) => (
                <li key={i.key} className="sba-item missing">
                  <ExclamationMarkCircle width={18} height={18} aria-hidden="true" /><span>{i.text}</span>
                </li>
              ))}
            </ul>
          )}
          <details style={{ marginTop: 8 }}>
            <summary className="sb-row-hint" style={{ cursor: 'pointer', minHeight: 32, display: 'flex', alignItems: 'center' }}>
              Everything the bridge needs ({items.length - missingCount} of {items.length} set)
            </summary>
            <ul className="sba-list">
              {items.map((i) => (
                <li key={i.key} className={`sba-item ${i.ok ? 'ok' : 'missing'}`}>
                  {i.ok ? <CheckCircleFilled width={18} height={18} aria-hidden="true" />
                    : <ExclamationMarkCircle width={18} height={18} aria-hidden="true" />}
                  <span>{i.text}</span>
                </li>
              ))}
            </ul>
          </details>
        </>
      )}

      {phase === 'saved' && (
        <div className="sba-done" role="status" style={{ marginTop: 12 }}>
          Saved in Slack.{reinstall ? (
            <> Its permissions grew, so Slack needs one reinstall before they apply:{' '}
              <a href={`https://api.slack.com/apps/${appId}/install-on-team`} target="_blank" rel="noreferrer">
                Reinstall in Slack<ExternalLink width={14} height={14} aria-hidden="true" />
              </a>. The bot token normally stays the same.</>
          ) : ' Nothing to reinstall.'}
        </div>
      )}

      {message && <p className={`sba-msg ${phase === 'error' ? 'bad' : ''}`} role={phase === 'error' ? 'alert' : undefined} style={{ marginTop: 10 }}>{message}</p>}

      {botReady && (
        <>
        <div className="sb-actions">
          {stale && (
            <button type="button" className="sb-btn" onClick={async () => { if (await renewed(stale)) check() }} disabled={busy}>
              <Key width={18} height={18} aria-hidden="true" />Paste a fresh token
            </button>
          )}
          {plan?.next && phase !== 'saved' && (
            <button type="button" className="sb-btn" onClick={save} disabled={busy}>
              {phase === 'saving' ? 'Saving…' : `Add ${missingCount === 1 ? 'it' : `all ${missingCount}`} to Slack`}
            </button>
          )}
          <button type="button" className={(plan?.next && phase !== 'saved') || stale ? 'sb-btn quiet' : 'sb-btn'} onClick={check} disabled={busy}>
            <Reload width={18} height={18} />{waiting ? 'Waiting for your OK…' : phase === 'checking' ? 'Checking…' : plan ? 'Check again' : 'Check Slack app'}
          </button>
          {waiting && <button type="button" className="sb-btn quiet" onClick={stopWaiting}>Stop waiting</button>}
        </div>
        <p className="sba-hint">Slack’s configuration tokens last 12 hours. When one runs out, Möbius asks you for a fresh one in a window over this app.</p>
        </>
      )}
      </div>
    </details>
  )
}

// Delete Slack app: removes the bridge's Slack app from the workspace through
// Slack's apps.manifest.delete, with the same configuration token Create new
// app and the permissions check borrow. Slack deletes the app and its bot for
// everyone and every token of it stops working, so it waits for a second,
// explicit press. Afterwards the window forgets that app everywhere it was
// recorded, gives up the keys holding its tokens (ownKeysOf; Möbius deletes
// each unless something else uses it), and DELETED_FILE tells the window to
// treat it as no app yet (no stale "connected"), until a Slack app connects.

export const DELETED_FILE = 'deleted-app.json' // { appId, name, at }

const DELETE_REQUEST = configRequest(['delete'],
  'Deletes the Slack Bridge app from your Slack workspace through Slack\'s app manifest API, when you press Delete.')

export const DELETE_APP_CSS = `
  .sbd-confirm { margin-top: 14px; padding: 14px 16px; border-radius: 14px; max-width: 560px;
    border: 1px solid color-mix(in srgb, var(--danger) 45%, var(--border));
    background: color-mix(in srgb, var(--danger) 6%, var(--bg)); }
  .sbd-confirm h3 { margin: 0 0 6px; font-size: 15px; font-weight: 650; }
  .sbd-confirm ul { margin: 6px 0 0; padding-left: 20px; font-size: 14px; line-height: 1.55; }
  .sbd-msg { font-size: 14px; line-height: 1.5; margin: 12px 0 0; }
  .sbd-msg.bad { color: var(--danger-text); }
  .sb-btn.danger { background: var(--danger-fill, var(--danger)); color: var(--accent-fg); }
  .sb-btn.danger:hover { background: color-mix(in srgb, var(--danger-fill, var(--danger)) 88%, var(--text)); }
  .sb-btn.danger-quiet { background: var(--surface-2); color: var(--danger-text); }
  .sb-btn.small { min-height: 40px; padding: 0 14px; font-size: 14px; }
  .sb-btn:disabled { opacity: .55; cursor: default; }
`

// A write the server has accepted: durableWrite answers 'synced' only then
// (a queued write, or one Möbius refused, is not saved). Rejects otherwise.
export async function saveSynced(path, value) {
  const store = window.mobius.storage
  if (typeof store.durableWrite !== 'function') throw new Error('This Möbius can’t confirm saves. Update Möbius.')
  const done = await store.durableWrite(path, value)
  if (done?.durability !== 'synced') throw new Error(`${path} wasn’t saved`)
}

// What forgetting the deleted app writes, planned over the versions read now
// ({ path, version, value } each): the app being set up, the permissions
// check's app, and the Add to Slack sign-in the bridge job reads (bridge.py
// resolve_bot_key), keeping a previous sign-in of another app; then, unless it
// was only being set up (note false), DELETED_FILE for Home.
async function planForget(appId, name, note, at) {
  const [created, saved, signin, deleted] = await Promise.all(
    [CREATED, SAVED, SIGNIN_FILE, DELETED_FILE].map((path) => readCurrent(path)))
  const writes = []
  if (created.value?.appId === appId) writes.push({ path: CREATED, version: created.version, value: null })
  if (saved.value?.appId === appId) writes.push({ path: SAVED, version: saved.version, value: null })
  const record = signin.value
  if (record?.key) {
    const previous = record.previous?.appId && record.previous.appId !== appId ? record.previous : null
    if (record.appId === appId) writes.push({ path: SIGNIN_FILE, version: signin.version, value: previous })
    else if (record.previous && !previous) {
      const { previous: _gone, ...rest } = record
      writes.push({ path: SIGNIN_FILE, version: signin.version, value: rest })
    }
  }
  const noted = deleted.value?.appId === appId && deleted.value?.at === at
  if (note && !noted) writes.push({ path: DELETED_FILE, version: deleted.version, value: { appId, name: name || '', at } })
  return writes
}

// Carries out planned writes, each only over the version it was planned on.
// One that conflicts was already made (by an earlier run of the same plan) or
// the file changed since: it is never written over. Whether the step reached
// its intended state is then checked by planning it again (runCleanup): a
// plan with nothing left to write is the proof, not the absence of an error.
async function carryOut(writes) {
  for (const { path, version, value } of writes) {
    try {
      await writeOver(path, version, value)
    } catch (err) {
      if (err?.code !== 'conflict') throw err
    }
  }
}

// A file and its version as the server has it now (getWithVersion, never a
// cached copy), for writes that must not cross another's: { value, version }.
// version is undefined when there is no file. Rejects when it can't tell.
async function readCurrent(path) {
  const store = window.mobius.storage
  if (typeof store.getWithVersion !== 'function') throw new Error('This Möbius can’t check saves. Update Möbius.')
  const read = await store.getWithVersion(path, 'json')
  if (read.offline) throw new Error('Möbius can’t be reached.')
  if (read.value != null && !read.version) throw new Error(`${path} has no version to check`)
  return { value: read.value ?? null, version: read.version }
}

// Write over exactly the version read (create-only when there was no file):
// a conflict rejects with code 'conflict', as durableWrite does.
async function writeOver(path, version, value) {
  const store = window.mobius.storage
  const done = await store.durableWrite(path, value, version ? { ifMatch: version } : { ifNoneMatch: true })
  if (done?.durability !== 'synced') throw new Error(`${path} wasn’t saved`)
}

const newId = () => `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`

// Every delete also clears the team and integrations, as the owner chose: the
// Team page's access decisions and who may use each integration (files only
// the window writes), and TEAM_RESET_FILE tells the bridge job to forget the
// members and access requests it remembers and turn off Gmail and Google
// Calendar for the app (bridge.py reset_team). The file is written first:
// from then until the job marks it done_at, the job sends no Slack message on
// (bridge.py reset_pending), so neither cleared file decides alone, and
// Integrations turns nothing on. "cleared" tells the job the window's side
// is saved, so it starts its own.
//
// Grants and resets are ordered through this one file. A grant holds it
// ({ grant: { id, at } }, orderedGrant) while it is saved, and is refused while
// a reset is pending; a reset starts only when no grant holds it. Both writes
// are conditional on the version read, so whichever comes second sees the
// first: a grant saved before a reset is one the reset withdraws, and a grant
// is never saved during one.
export const TEAM_RESET_FILE = 'team-reset.json' // { at, cleared?, done_at?, grant? }
const GRANT_HOLD_MS = 60 * 1000
export const resetPending = (reset) => !!reset?.at && !reset.done_at

export class ResetPending extends Error {
  constructor() { super('Slack Bridge is still turning integrations off after your Slack app was deleted, so nothing was turned on. Try again in a minute.') }
}

// Saves one grant (save) in order with resets. undo withdraws it again if it
// landed after a reset began anyway (its hold ran out while the save waited).
export async function orderedGrant(save, undo) {
  const id = newId()
  let held = null
  const until = Date.now() + GRANT_HOLD_MS + 10000
  for (let tries = 0; !held; tries++) {
    const { value: reset, version } = await readCurrent(TEAM_RESET_FILE)
    if (resetPending(reset)) throw new ResetPending()
    // Another grant's live hold is waited out, never taken over.
    if (reset?.grant && Date.now() - reset.grant.at < GRANT_HOLD_MS) {
      if (Date.now() > until) break
      await pause(1000)
      continue
    }
    if (tries > 20) break
    const next = { ...(reset || {}), grant: { id, at: Date.now() } }
    try {
      await writeOver(TEAM_RESET_FILE, version, next)
      held = next.grant
    } catch (err) {
      if (err?.code !== 'conflict') throw err
    }
  }
  if (!held) throw new Error('Couldn’t save that in order with your Slack app settings. Try again.')
  let saved = false
  try {
    await save()
    saved = true
  } finally {
    for (let tries = 0; tries < 5; tries++) {
      const now = await readCurrent(TEAM_RESET_FILE).catch(() => null)
      if (!now) break
      if (now.value?.grant?.id !== id) {
        // A reset began after the hold ran out (pending or already done): this
        // grant may have landed after its withdrawal, so it must not outlive it.
        if (saved && now.value?.at && now.value.at >= held.at) await undo().catch(() => {})
        break
      }
      const { grant: _mine, ...rest } = now.value
      try {
        await writeOver(TEAM_RESET_FILE, now.version, Object.keys(rest).length ? rest : null)
        break
      } catch (err) {
        if (err?.code !== 'conflict') break
      }
    }
  }
}

// Writes the reset note for one delete operation ({ at, op }) once no grant
// holds the file (waiting out a hold). op, not the time, is what identifies
// the reset everywhere: started, cleared and done (bridge.py reset_team).
async function startReset(at, op) {
  const until = Date.now() + GRANT_HOLD_MS + 10000
  for (;;) {
    const { value: reset, version } = await readCurrent(TEAM_RESET_FILE)
    if (reset?.grant && Date.now() - reset.grant.at < GRANT_HOLD_MS) {
      if (Date.now() > until) throw new Error('An integration is still being turned on')
      await pause(1000)
      continue
    }
    try {
      await writeOver(TEAM_RESET_FILE, version, { at, op })
      return
    } catch (err) {
      if (err?.code !== 'conflict') throw err
    }
  }
}

// The reset note for this delete operation, unless an earlier run of the
// same operation already wrote it.
async function startResetOnce(at, op) {
  const { value } = await readCurrent(TEAM_RESET_FILE)
  if (value?.op !== op) await startReset(at, op)
}

const isEmptyList = (v) => Array.isArray(v) && v.length === 0
const isPlainObject = (v) => !!v && typeof v === 'object' && !Array.isArray(v)

// What clearing the team still has to write, planned over the versions read
// now: nothing for a file already in its cleared state.
async function planTeam(at) {
  const [access, audiences] = await Promise.all(['access.json', 'integrations.json'].map((path) => readCurrent(path)))
  const writes = []
  if (!(isEmptyList(access.value?.allowed) && isEmptyList(access.value?.blocked))) {
    writes.push({ path: 'access.json', version: access.version, value: { allowed: [], blocked: [], updated_at: at } })
  }
  if (!(isPlainObject(audiences.value?.audiences) && Object.keys(audiences.value.audiences).length === 0)) {
    writes.push({ path: 'integrations.json', version: audiences.version, value: { audiences: {}, updated_at: at } })
  }
  return writes
}

// Tells the job the window's side is saved, on this operation's note only.
async function markCleared(op) {
  const { value, version } = await readCurrent(TEAM_RESET_FILE)
  if (value?.op !== op) throw new Error('The reset note isn’t this delete’s')
  if (value.cleared) return
  try {
    await writeOver(TEAM_RESET_FILE, version, { ...value, cleared: true })
  } catch (err) {
    if (err?.code !== 'conflict') throw err
    const now = await readCurrent(TEAM_RESET_FILE)
    if (now.value?.op !== op || !now.value.cleared) throw new Error('The reset note changed')
  }
}

// One delete, as one durable operation in CLEANUP_FILE, from just before
// Slack is asked until all Möbius owes is saved:
//   { op, appId, name, at, note, gone, tokens, keys, phase, done, plan, sending?, runner? }
// phase 'asked': Slack was asked and its answer is unknown (lost, or not yet
// back); 'unsure': Slack couldn't find the app. Both wait for the owner to
// say whether the app is gone, but not while the window that asked holds
// sending ({ id, at }): its request may still be on its way, so nobody else
// closes or replaces it until that window records Slack's answer, or SEND_MS
// passes. 'deleted': the cleanup is owed; a runner claims it ({ id, at }).
// Each step's writes are planned first and saved in plan, each over the
// version read then; any run carries out that same plan, so a write already
// made (or a file changed since) is never written again. No operation (no op
// in the file, which then keeps only the history of closed ones): settled.
// Every change re-reads the file from the server and writes over exactly that
// version, and only for its own op in the phase it expects: an action from a
// stale screen, or for an operation already settled or replaced, changes
// nothing and the screen shows what is there now.
export const CLEANUP_FILE = 'delete-cleanup.json'
const CLEANUP_STEPS = ['team', 'forget']
const RUNNER_MS = 2 * 60 * 1000
// The vault gives a borrowed request up to 300 seconds; the hold outlasts it.
// Past it the outcome is only uncertain: a success recorded later still
// attaches its cleanup (recordDeleted), whatever happened to the operation.
const SEND_MS = 330 * 1000
export const ASKING = ['asked', 'unsure']

export class Settled extends Error {
  constructor(message) { super(message || 'That delete was already settled or replaced, so nothing changed. This shows it as it is now.') }
}

// Whether another window's request to Slack may still be on its way.
const sendingElsewhere = (j, sender) => !!j?.sending && j.sending.id !== sender && Date.now() - j.sending.at < SEND_MS
const IN_FLIGHT = "Slack is still answering this delete in another window, so nothing changed. Try again in a minute."

// Closing an operation leaves its outcome in the file's history instead of an
// empty file: 'cleaned' once its cleanup finished, 'kept' when nothing was
// done (Slack refused, or the owner said the app is still there). replaces:
// the earlier attempts for the same app it took over. So a Slack answer that
// arrives late can tell a dismissed attempt from one already cleaned up.
// cleanedApps keeps every Slack app whose cleanup finished, apart from the
// bounded history and never trimmed (an app id is a few bytes, and an owner
// deletes few apps): it is the fact a late answer is settled by.
const HISTORY_KEEP = 50
function closed(j, outcome) {
  const entry = { op: j.op, appId: j.appId, outcome, replaces: j.replaces || [] }
  const cleanedApps = [...new Set([...(j.cleanedApps || []), ...(outcome === 'cleaned' ? [j.appId] : [])])]
  return { history: [...(j.history || []), entry].slice(-HISTORY_KEEP), cleanedApps }
}

// What every new or rewritten operation carries forward from the file.
const carryForward = (value) => ({ history: value?.history || [], cleanedApps: value?.cleanedApps || [] })

// Whether a cleanup already finished for this Slack app. A deleted Slack app
// never comes back, so one finished cleanup settles every attempt to delete
// it, however the attempts replaced or closed each other, and however long ago.
const cleanedFor = (value, appId) => (value?.cleanedApps || []).includes(appId)
  || (value?.history || []).some((h) => h.outcome === 'cleaned' && h.appId === appId)

// change(journal) answers the journal to write (closed(...) to close it), or throws.
async function transition(op, change) {
  for (let tries = 0; tries < 3; tries++) {
    const { value, version } = await readCurrent(CLEANUP_FILE)
    const next = change(value?.op === op ? value : null)
    try {
      await writeOver(CLEANUP_FILE, version, next)
      return next
    } catch (err) {
      if (err?.code !== 'conflict') throw err
    }
  }
  throw new Settled()
}

// The journal now, or null: for screens to show what is there.
export async function currentDelete() {
  const { value } = await readCurrent(CLEANUP_FILE)
  return value?.op ? value : null
}

// A new delete's journal, saved before Slack is asked. It replaces only an
// earlier attempt still waiting for the owner about the same app; a cleanup
// still owed, or another app's, must be finished first.
async function openDelete(record) {
  const { value, version } = await readCurrent(CLEANUP_FILE)
  if (value?.op && !(ASKING.includes(value.phase) && value.appId === record.appId)) {
    throw new Error('An earlier delete isn’t finished yet. Finish it first; Settings shows it.')
  }
  if (sendingElsewhere(value, record.sending?.id)) throw new Error(IN_FLIGHT)
  const replaces = value?.op ? [...(value.replaces || []), value.op] : []
  await writeOver(CLEANUP_FILE, version, { ...record, replaces, ...carryForward(value) })
}

// The owner says the app is gone (or Slack deleted it): the cleanup is owed.
// sender: the window that asked Slack, recording its answer.
export async function markDeleted(op, gone, sender = '') {
  return transition(op, (j) => {
    if (!j || !(j.phase === 'asked' || (gone && j.phase === 'unsure'))) throw new Settled()
    if (sendingElsewhere(j, sender)) throw new Settled(IN_FLIGHT)
    return { ...j, phase: 'deleted', gone: !!gone, sending: null }
  })
}

// Slack confirmed the delete. If the operation was closed or replaced in the
// meantime (a hold that ran out), the success still records the cleanup it
// owes: over an attempt the owner dismissed, or over another attempt for the
// same app. Once a cleanup finished for this Slack app (or one is owed for it
// already), whichever attempt it came from, it is never run again: the answer
// is consumed, phase 'settled'. Only another app's open delete stops it, and the
// caller says so.
async function recordDeleted(journal, sender) {
  try {
    return await markDeleted(journal.op, false, sender)
  } catch (err) {
    if (!(err instanceof Settled)) throw err
  }
  const { value, version } = await readCurrent(CLEANUP_FILE)
  const carried = carryForward(value)
  // A cleanup finished for this app, or one is already owed or running for it.
  if (cleanedFor(value, journal.appId) || (value?.op && value.appId === journal.appId && value.phase === 'deleted')) {
    return { ...journal, phase: 'settled' }
  }
  if (value?.op && !(value.appId === journal.appId && (ASKING.includes(value.phase) || value.op === journal.op))) {
    throw new Error('another delete is open')
  }
  if (value?.op === journal.op && value.phase === 'deleted') return value
  const replaces = value?.op && value.op !== journal.op ? [...(value.replaces || []), value.op] : (journal.replaces || [])
  const next = { ...journal, phase: 'deleted', gone: false, sending: null, done: [], plan: undefined, replaces, ...carried }
  await writeOver(CLEANUP_FILE, version, next)
  return next
}

// Renews this window's hold on the operation it asked Slack about, so what
// follows has a whole hold ahead of it. False when it no longer holds it.
async function renewHold(op, sender) {
  try {
    await transition(op, (j) => {
      if (!j || j.phase !== 'asked' || j.sending?.id !== sender || Date.now() - j.sending.at >= SEND_MS) throw new Settled()
      return { ...j, sending: { id: sender, at: Date.now() } }
    })
    return true
  } catch {
    return false
  }
}

// Whether this window still holds the operation it asked Slack about.
async function stillHeld(op, sender) {
  const { value } = await readCurrent(CLEANUP_FILE).catch(() => ({ value: null }))
  return value?.op === op && value.phase === 'asked' && value.sending?.id === sender && Date.now() - value.sending.at < SEND_MS
}

// Slack couldn't find the app: wait for the owner.
async function markUnsure(op) {
  return transition(op, (j) => {
    if (!j || j.phase !== 'asked') throw new Settled()
    return { ...j, phase: 'unsure', sending: null }
  })
}

// Slack's answer didn't come back: the owner decides, from any window now.
async function releaseSending(op, sender) {
  return transition(op, (j) => {
    if (!j || j.sending?.id !== sender) throw new Settled()
    return { ...j, sending: null }
  })
}

// Closes a delete still waiting for the owner: Slack refused it outright, or
// the owner says the app is still there. Nothing in Möbius changed.
export async function closeAsking(op, sender = '') {
  return transition(op, (j) => {
    if (!j || !ASKING.includes(j.phase)) throw new Settled()
    if (sendingElsewhere(j, sender)) throw new Settled(IN_FLIGHT)
    return closed(j, 'kept')
  })
}

let cleaning = null // one run at a time in this frame; other frames meet the runner claim

// Runs the cleanup a delete owes (phase 'deleted'), only while its runner
// claim is this run's. record: the operation as last known ({ op } at least).
// Answers { finished, settled, record, given }: finished once clearing the
// team, forgetting the app and closing the journal are all saved; settled when
// the operation was already finished, replaced or is being run elsewhere (then
// nothing was changed); otherwise record is the operation to try again. The
// run that finishes the steps gives up the configuration token. own: the
// app's keys the caller already gave up in the moment Slack deleted it; every
// other key of the app is named in given.left, for the owner. A key Möbius
// can't remove is named, not owed.
export function runCleanup(token, record, own = []) {
  if (cleaning) return cleaning
  cleaning = (async () => {
    const none = { removed: [], kept: [], failed: [] }
    const op = record.op
    const id = newId()
    const claim = (j, extra = {}) => {
      if (!j || j.phase !== 'deleted') throw new Settled()
      if (j.runner && j.runner.id !== id && Date.now() - j.runner.at < RUNNER_MS) throw new Settled()
      return { ...j, ...extra, runner: { id, at: Date.now() } }
    }
    let journal = record
    const stop = (err) => ({ finished: false, settled: err instanceof Settled, record: err instanceof Settled ? null : journal, given: none })
    try {
      journal = await transition(op, (j) => claim(j))
    } catch (err) {
      return stop(err)
    }
    const plans = {
      team: async () => { await startResetOnce(journal.at, op); return planTeam(journal.at) },
      forget: () => planForget(journal.appId, journal.name, journal.note, journal.at),
    }
    const after = { team: () => markCleared(op), forget: async () => {} }
    const done = new Set(journal.done || [])
    let stuck = false
    for (const step of CLEANUP_STEPS) {
      if (done.has(step)) continue
      try {
        // A plan is saved under this run's claim before any of it is written,
        // and carried out with its versions. Planning again then proves the
        // step: nothing left to write. A write that lost to another (a Team
        // edit during the reset) leaves something, so the step is planned
        // and carried out again, or stays owed.
        let plan = journal.plan?.[step]
        let reached = false
        for (let round = 0; round < 3 && !reached; round++) {
          if (!plan) plan = await plans[step]()
          if (!plan.length) { reached = true; break }
          journal = await transition(op, (j) => claim(j, { plan: { ...(j.plan || {}), [step]: plan } }))
          await carryOut(plan)
          plan = null
        }
        if (!reached) {
          journal = await transition(op, (j) => claim(j, { plan: { ...(j.plan || {}), [step]: null } }))
          throw new Error(`${step} didn’t reach its state`)
        }
        await after[step]()
        done.add(step)
        journal = await transition(op, (j) => claim(j, { done: [...done] }))
      } catch (err) {
        if (err instanceof Settled) return stop(err)
        stuck = true
        break
      }
    }
    const giving = [...(journal.tokens || [])]
    const given = !stuck && giving.length ? await giveUpTokens(token, giving) : { ...none }
    given.left = stuck ? [] : (journal.keys || []).filter((key) => !own.includes(key))
    let finished = false
    if (!stuck) {
      try {
        await transition(op, (j) => closed(claim(j), 'cleaned'))
        finished = true
      } catch { /* the journal stays: the next run closes it */ }
    }
    return { finished, settled: false, record: journal, given }
  })().finally(() => { cleaning = null })
  return cleaning
}

const CLEANUP_OWED = 'Some of the cleanup in Möbius didn’t save, so your Team list or Integrations may still show the deleted app’s choices. Press Finish cleanup to try again; Slack isn’t asked again.'
const ASK_WORDS = (name) => `Slack may or may not have deleted ${name}: its answer didn’t arrive. Check on Slack’s apps page, then say which it is. Nothing in Möbius changes until you do.`

// The delete operation found when the app opens: a cleanup owed runs once; a
// delete waiting for the owner asks. Every action re-checks the operation on
// the server first. Answers { record, phase: working | owed | asking | done,
// message, retry, gone, keep }, or null.
export function useOwedCleanup(token) {
  const [owed, setOwed] = useState(null)
  const show = useCallback((record, message = '') => {
    if (!record) setOwed((now) => now && { ...now, phase: 'done', message })
    else if (ASKING.includes(record.phase)) setOwed({ record, phase: 'asking', message })
    else setOwed({ record, phase: 'owed', message: message || CLEANUP_OWED })
  }, [])
  // After an action that found the operation changed: show it as it is now.
  const refresh = useCallback(async (message) => {
    const record = await currentDelete().catch(() => null)
    show(record, message)
  }, [show])
  // record: the operation as last known; the run checks it on the server
  // before any write, and a run that can't reach it keeps it for Retry.
  const finish = useCallback(async (record) => {
    setOwed((now) => ({ ...(now || {}), record, phase: 'working', message: '' }))
    const outcome = await runCleanup(token, record)
    if (outcome.settled) { await refresh(new Settled().message); return }
    const known = outcome.record || record
    const name = known.name || 'the Slack app'
    if (outcome.finished) {
      setOwed({ record: known, phase: 'done', message: `Finished cleaning up after deleting ${name}. ${tokenWords(outcome.given)}`.trim() })
    } else {
      setOwed({ record: known, phase: 'owed', message: `${CLEANUP_OWED} ${tokenWords(outcome.given)}`.trim() })
    }
  }, [token, refresh])
  useEffect(() => {
    if (!token) return
    currentDelete().then((record) => {
      if (!record) return
      if (record.phase === 'deleted') finish(record)
      else show(record)
    }).catch(() => {})
  }, [token, finish, show])
  const gone = useCallback(async () => {
    let record
    try { record = await markDeleted(owed.record.op, true) } catch (err) {
      await refresh(err instanceof Settled ? err.message : 'Couldn’t save that. Try again.')
      return
    }
    finish(record)
  }, [owed, finish, refresh])
  const keep = useCallback(async () => {
    try { await closeAsking(owed.record.op) } catch (err) {
      await refresh(err instanceof Settled ? err.message : 'Couldn’t save that. Try again.')
      return
    }
    setOwed((now) => now && { ...now, phase: 'done', message: `Kept ${now.record.name || 'the Slack app'}; nothing in Möbius changed.` })
  }, [owed, refresh])
  return owed && { ...owed, retry: () => finish(owed.record), gone, keep }
}

// The question for a delete whose outcome the owner settles.
function AskingButtons({ onGone, onKeep, small = false }) {
  return (
    <div className="sb-actions">
      <button type="button" className={`sb-btn${small ? ' small' : ''}`} onClick={onGone}>It’s deleted: clean up here</button>
      <button type="button" className={`sb-btn quiet${small ? ' small' : ''}`} onClick={onKeep}>It’s still there</button>
    </div>
  )
}

function OwedCleanup({ owed }) {
  const name = owed.record?.name || 'the Slack app'
  if (owed.phase === 'asking') {
    return (
      <section className="sb-card" aria-labelledby="sbd-owed">
        <h2 id="sbd-owed">Delete Slack app</h2>
        <p className="sb-sub" style={{ margin: 0 }}>
          {owed.record.phase === 'unsure'
            ? `Slack couldn’t find ${name} with your configuration token. It may already be deleted, or the token is from another workspace or was replaced. Nothing in Möbius changed.`
            : ASK_WORDS(name)}{' '}
          <a href={CONFIG_TOKEN_PAGE} target="_blank" rel="noreferrer">Slack’s apps page</a>
        </p>
        {owed.message && <p className="sbd-msg bad" role="alert">{owed.message}</p>}
        <AskingButtons onGone={owed.gone} onKeep={owed.keep} />
      </section>
    )
  }
  return (
    <section className="sb-card" aria-labelledby="sbd-owed">
      <h2 id="sbd-owed">Delete Slack app</h2>
      <p className="sb-sub" style={{ margin: 0 }}>
        {owed.phase === 'working' ? `Finishing the cleanup after deleting ${name}…` : owed.message}
      </p>
      {owed.phase === 'owed' && (
        <div className="sb-actions">
          <button type="button" className="sb-btn" onClick={owed.retry}>Finish cleanup</button>
        </div>
      )}
    </section>
  )
}

// The keys holding a Slack app's own tokens, read now: the Add to Slack
// sign-in recorded for it, and, when the bridge confirmed its socket and bot
// key both belong to it (status bot.verified), slack-app-token and the bot key
// the bridge uses with it. Key names are reused by the next app and Möbius
// can't tell an app whether a key still holds the value it saw, so these are
// given up only in the moment Slack confirms the delete, read again then
// (the owner's choice); a delete settled later names them for Settings › Keys
// instead. The configuration token is given up on every delete (the owner
// chose that; Slack expires it after 12 hours anyway), so Create new app asks
// for a fresh one when pressed.
async function ownKeysOf(appId) {
  const store = window.mobius.storage
  const read = (key) => store.get(key).catch(() => null)
  const [status, signin] = await Promise.all([read('status.json'), read(SIGNIN_FILE)])
  const keys = new Set()
  for (const entry of [signin, signin?.previous]) {
    if (entry?.key && entry.appId === appId) keys.add(entry.key)
  }
  // The socket's token and the bot key only when the bridge confirmed both are
  // this app's (bridge.py publishes bot.app only then, with verified).
  if (appId && status?.bot?.verified && status.bot.app === appId) {
    keys.add(APP_KEY)
    if (status.bot.key) keys.add(status.bot.key)
  }
  keys.delete(CONFIG_KEY)
  return [...keys]
}

// Gives up each key: Möbius deletes it unless something else still uses it
// (another app, your agents, or a site you allowed it on), and then only this
// app stops using it. Answers { removed, kept, failed }: key names.
async function giveUpTokens(token, keys) {
  const outcome = { removed: [], kept: [], failed: [] }
  await Promise.all(keys.map(async (key) => {
    try {
      const res = await fetch(`/api/keys/${encodeURIComponent(key)}/give-up`, {
        method: 'POST', headers: { Authorization: `Bearer ${token}` },
      })
      const body = await res.json().catch(() => ({}))
      // A bare "Not found": a Möbius without give-up. Any other 404 is the
      // vault's: this app doesn't use that key (already gone), so nothing to do.
      if (res.status === 404 && !/^not found\.?$/i.test(String(body?.detail ?? ''))) return
      if (!res.ok) { outcome.failed.push(key); return }
      outcome[body.deleted ? 'removed' : 'kept'].push(key)
    } catch {
      outcome.failed.push(key)
    }
  }))
  return outcome
}

// What deleting says about the tokens, after "Deleted <name> from Slack."
// left: the app's own keys not given up (a delete settled later).
function tokenWords({ removed, kept, failed, left = [] }) {
  const list = (keys) => keys.join(', ')
  const words = []
  const own = removed.filter((key) => key !== CONFIG_KEY)
  const setupToo = removed.includes(CONFIG_KEY)
  if (own.length) {
    words.push(`Removed its ${own.length === 1 ? 'token' : 'tokens'}${setupToo ? ' and your Slack configuration token' : ''} from Möbius.`)
  } else if (setupToo) words.push('Removed your Slack configuration token from Möbius.')
  if (kept.length) words.push(`Kept ${list(kept)} in Settings › Keys, since something else uses ${kept.length === 1 ? 'it' : 'them'}.`)
  if (failed.length) words.push(`Couldn’t remove ${list(failed)}; delete ${failed.length === 1 ? 'it' : 'them'} in Settings › Keys.`)
  if (left.length) words.push(`Slack Bridge left ${list(left)} in Settings › Keys: delete ${left.length === 1 ? 'it' : 'them'} there if ${left.length === 1 ? 'it' : 'they'} still ${left.length === 1 ? 'holds' : 'hold'} the deleted app’s tokens, and not a newer app’s.`)
  return words.join(' ')
}

// The Slack app the bridge answers with: its status names it, or, from a
// bridge run older than that, the Add to Slack sign-in whose key it uses
// (SIGNIN_FILE's { key, appId }). '' when neither says.
export function liveApp(status, signin) {
  if (status?.bot?.app && status.bot.verified !== false) return status.bot.app
  const key = status?.bot?.key
  return key && signin?.appId && signin.key === key ? signin.appId : ''
}

// Whether the app DELETED_FILE names is still what the status shows: the
// bridge hasn't noticed yet, or it stopped and nothing connected since.
export function stillDeleted(deleted, status, signin) {
  if (!deleted?.appId) return false
  const app = liveApp(status, signin)
  if (app && app !== deleted.appId) return false
  return (Number(status?.since) || 0) * 1000 < deleted.at
}

// The app Settings offers to delete: the one the bridge answers with, else
// the one recorded on setting up or checking it.
function useKnownApp(status, signin) {
  const [known, setKnown] = useState(null)
  useEffect(() => {
    const store = window.mobius.storage
    const read = (key) => store.get(key).catch(() => null)
    Promise.all([read(CREATED), read(SAVED), read(SIGNIN_FILE)]).then(([created, saved, signin]) => {
      if (created?.appId) setKnown({ id: created.appId, name: created.name || '' })
      else if (saved?.appId) setKnown({ id: saved.appId, name: '' })
      else if (signin?.appId) setKnown({ id: signin.appId, name: '' })
    })
  }, [])
  const live = liveApp(status, signin)
  if (live) return { id: live, name: status.bot.name || (known?.id === live ? known.name : '') }
  return known
}

// Settings' Delete Slack app card. deleted: DELETED_FILE's record; signin:
// useBotSignin's { key, appId }; owed: useOwedCleanup's, while a delete's
// journal is still open.
export function DeleteAppCard({ token, status, deleted, signin, botKey, botReady, owed, onDeleted }) {
  const app = useKnownApp(status, signin)
  // A finished one stays to say what happened (keys left to delete by hand too).
  if (owed && (owed.phase !== 'done' || owed.message)) return <OwedCleanup owed={owed} />
  const gone = stillDeleted(deleted, status, signin) && (!app?.id || app.id === deleted.appId)
  // A deleted app leaves nothing to delete, and no "deleted" note either.
  if (gone || (!app?.id && !botReady)) return null
  return (
    <section className="sb-card" aria-labelledby="sbd-card">
      <h2 id="sbd-card">Delete Slack app</h2>
      <p className="sb-sub" style={{ margin: 0 }}>
        Removes {app?.name ? <b>{app.name}</b> : 'the bridge’s Slack app'} from your Slack workspace, for
        example to start over with Create new app. To use a different app instead, you can also just
        replace its tokens above.
      </p>
      <DeleteApp token={token} app={app} botKey={botKey} botReady={botReady} onDeleted={onDeleted} />
    </section>
  )
}

// Slack answers app_not_found (or invalid_app_id) when the app no longer
// exists, for example deleted on api.slack.com, but also when the
// configuration token can't manage it (another workspace, a token replaced
// since), and no other answer tells the two apart: a bot token refused can be
// a rotated or revoked one. So that answer changes nothing by itself; the
// owner says whether the app is gone.
const NO_SUCH_APP = new Set(['app_not_found', 'invalid_app_id'])
// A refusal whose outcome is certain: Slack answered (slack, stale-config), or
// Möbius never sent it (vault, signin). Anything else, a lost or unreadable
// answer above all, may have deleted the app.
const DEFINITE = new Set(['slack', 'stale-config', 'vault', 'signin'])

// app: { id, name } when known. Without an id, the bot key (botKey, when
// botReady) names the app before the confirmation is shown, and that exact
// app is what the confirmation deletes. onDeleted(appId, gone) runs after
// the window forgot it (gone: Slack couldn't find it and the owner said it
// is gone).
// setup: an app made here that the bridge never connected with, so deleting
// it leaves no note for Home and doesn't say the bridge disconnects.
export function DeleteApp({ token, app, botKey, botReady, onDeleted, small = false, label = 'Delete Slack app', setup = false }) {
  const [phase, setPhase] = useState('idle') // idle | finding | confirm | deleting | renewing | allowing | needs-key | asking | cleaning | owed | error | done
  const [message, setMessage] = useState('')
  const [stale, setStale] = useState('') // Slack's words, while the owner declined a fresh token
  const [owed, setOwed] = useState(null) // this delete's operation, while it asks the owner or owes a cleanup
  const [target, setTarget] = useState(null) // { appId, name, viaKey? }: what the open confirmation deletes
  const live = useRef(true)
  const confirmRef = useRef(null)
  const openerRef = useRef(null)
  // The owner's Delete press, for the exact app its confirmation named. Keep
  // it clears it, and every step checks it is still the same press before
  // going on, so a token saved after Keep it, or a different app showing up
  // meanwhile, deletes nothing.
  const intent = useRef(null)
  const shownId = useRef('')
  shownId.current = app?.id || ''
  useEffect(() => () => { live.current = false }, [])
  useEffect(() => { if (phase === 'confirm') confirmRef.current?.focus() }, [phase])

  const nameOf = (t) => t?.name || (t?.appId ? `the Slack app ${t.appId}` : 'the bridge’s Slack app')
  const name = nameOf(target || (app?.id ? { appId: app.id, name: app.name } : null))
  const Name = `${name[0].toUpperCase()}${name.slice(1)}`
  const canFind = !!app?.id || !!botReady
  const busy = phase === 'deleting' || phase === 'renewing' || phase === 'allowing'
  const wanted = (attempt) => live.current && !!attempt && intent.current === attempt

  // Pin the app before asking: a known app, or the one the bot key names now.
  async function ask() {
    setMessage(''); setStale(''); setOwed(null)
    let pinned = app?.id ? { appId: app.id, name: app.name || '' } : null
    if (!pinned) {
      setPhase('finding')
      try {
        pinned = { appId: await findAppId(token, botKey), name: '', viaKey: botKey }
      } catch (err) {
        if (!live.current) return
        setPhase('error'); setMessage(`Couldn’t tell which Slack app to delete: ${err?.message || 'Slack didn’t answer.'}`)
        return
      }
      if (!live.current) return
    }
    intent.current = pinned
    setTarget(pinned)
    setPhase('confirm')
  }

  function cancel() {
    intent.current = null
    setTarget(null)
    setPhase('idle'); setMessage('')
    requestAnimationFrame(() => openerRef.current?.focus())
  }

  // The app the confirmation named is no longer the one here, or can't be checked.
  function changed() {
    intent.current = null
    setTarget(null)
    setPhase('error')
    setMessage('The Slack app here changed (or can’t be checked) since you confirmed, so nothing was deleted. Press Delete to see which app it is now.')
  }

  async function renewThenDelete(words, attempt = intent.current) {
    if (!wanted(attempt)) return undefined
    setPhase('renewing'); setStale(''); setMessage(`${words} ${FRESH_WORDS.waiting}`)
    let result
    try { result = await freshConfigToken(token, () => wanted(attempt)) } catch (err) { result = err.message }
    if (!wanted(attempt)) return undefined // Keep it was pressed: a token saved now deletes nothing
    if (result === 'saved') return remove(attempt)
    if (result === 'gone') return undefined
    setPhase('error')
    if (result === 'declined') { setStale(words); setMessage(`${words} ${FRESH_WORDS.declined}`) }
    else setMessage(result === 'paused' ? FRESH_WORDS.paused : `${words} ${typeof result === 'string' ? result : ''}`.trim())
    return undefined
  }

  async function remove(attempt = intent.current) {
    if (!wanted(attempt)) return
    setPhase('deleting'); setMessage(''); setStale('')
    let journal = null
    try {
      let waited = false
      const status = await waitForConfigKey(token, DELETE_REQUEST, {
        live: () => wanted(attempt),
        onWaiting: () => { waited = true; setPhase('allowing'); setMessage(`Allow Slack Bridge to use your Slack configuration token ${ANSWER_WHERE}, pasting a fresh one there if asked. Then press Delete for good, or Keep it.`) },
      })
      if (status === 'gone' || !wanted(attempt)) return
      // Möbius's window covers Keep it while it asks, so an OK given there
      // only allows the token: deleting still takes its own press here.
      if (status === 'granted' && waited) {
        setPhase('confirm')
        setMessage(`Slack Bridge may use your Slack configuration token now. Press Delete for good to delete ${name}, or Keep it.`)
        return
      }
      if (status !== 'granted') {
        setPhase('needs-key')
        setMessage(status === 'denied'
          ? `You declined Slack Bridge’s use of your Slack configuration token for deleting. Allow it in Settings › Keys › ${CONFIG_KEY}, then try again.`
          : status === 'paused'
            ? `Slack Bridge’s use of your Slack configuration token is paused. Switch it back on in Settings › Keys › ${CONFIG_KEY}.`
            : 'Möbius couldn’t tell whether Slack Bridge may use your Slack configuration token. Press Delete again.')
        return
      }
      setPhase('deleting'); setMessage('')
      const id = attempt.appId
      // The app the confirmation named must still be the one here.
      if (attempt.viaKey) {
        const now = await findAppId(token, attempt.viaKey).catch(() => '')
        if (!wanted(attempt)) return
        if (now !== id) { changed(); return }
      } else if (shownId.current && shownId.current !== id) { changed(); return }
      const keys = await ownKeysOf(id) // named if they aren't given up in the moment
      if (!wanted(attempt)) return
      // Saved before Slack is asked, so a window closed mid-way still knows,
      // and held as this window's (sending) until Slack's answer is recorded.
      const sender = newId()
      journal = { op: newId(), appId: id, name: attempt.name || app?.name || '', at: Date.now(), note: !setup, gone: false, tokens: [CONFIG_KEY], keys, phase: 'asked', done: [], sending: { id: sender, at: Date.now() } }
      try {
        await openDelete(journal)
      } catch (err) {
        setPhase('error'); setMessage(`Nothing was deleted: ${err?.message || 'Möbius couldn’t save before deleting. Try again.'}`)
        return
      }
      if (!wanted(attempt)) { await closeAsking(journal.op, sender).catch(() => {}); return }
      try {
        await slackCall(token, CONFIG_KEY, 'apps.manifest.delete', { app_id: id })
      } catch (err) {
        if (err?.kind === 'slack' && NO_SUCH_APP.has(err.code)) {
          intent.current = null
          await markUnsure(journal.op).catch(() => {})
          setOwed({ ...journal, phase: 'unsure' })
          setPhase('asking')
          setMessage(`Slack can’t find ${name} with your configuration token. It may already be deleted (on api.slack.com), or the token is from another workspace or was replaced. Nothing was changed. Say which it is.`)
          return
        }
        if (!DEFINITE.has(err?.kind)) {
          // No answer, or one that can't be read: Slack may have deleted it.
          intent.current = null
          await releaseSending(journal.op, sender).catch(() => {})
          setOwed(journal)
          setPhase('asking')
          setMessage(ASK_WORDS(name))
          return
        }
        // Slack (or Möbius, before sending) refused it: nothing was deleted.
        // The press stays this one's, so the catch below can renew an expired
        // token and try again, or show why.
        await closeAsking(journal.op, sender).catch(() => {})
        throw err
      }
      intent.current = null // deleted in Slack: from here on the cleanup is owed
      // The app's own keys go only while this window still holds the
      // operation it asked Slack about (asked, its sending hold): no other
      // window can record, settle or clean it up meanwhile. Keys still read
      // as before asking Slack (and still shown as this app's) are given up,
      // before the delete is recorded. An answer that finds the operation
      // closed, replaced or no longer held gives up none: they are named
      // for the owner instead.
      // The hold is renewed first, so the lookup and the release run inside
      // a fresh hold, and checked again right before the release itself.
      let own = []
      let ownGiven = null
      if (await renewHold(journal.op, sender)) {
        const now = await ownKeysOf(id).catch(() => [])
        own = keys.filter((key) => now.includes(key))
        if (own.length && await stillHeld(journal.op, sender)) ownGiven = await giveUpTokens(token, own)
        else own = []
      }
      let recorded
      try {
        recorded = await recordDeleted(journal, sender)
      } catch {
        await releaseSending(journal.op, sender).catch(() => {})
        setOwed(journal); setPhase('asking')
        setMessage(`Slack deleted ${name}, but Möbius couldn’t record it. Press It’s deleted to clean up here.`)
        return
      }
      if (recorded.phase === 'settled') {
        // The cleanup for this delete already finished: Slack's answer is
        // consumed, and its keys stay as that cleanup left them.
        setOwed(null); setPhase('done')
        setMessage(`Slack confirmed deleting ${name}; Möbius had already cleaned up after it, so nothing changed here. ${ownGiven ? tokenWords(ownGiven) : ''}`.trim())
        return
      }
      await cleanUp(recorded, own, ownGiven)
    } catch (err) {
      if (!wanted(attempt)) return
      if (err?.kind === 'stale-config') { await renewThenDelete(err.message, attempt); return }
      setPhase('error')
      setMessage(err?.message || 'Couldn’t reach Slack. Try again.')
    }
  }

  // own: the app's keys confirmed in the moment Slack deleted it, else none.
  // own: the app's keys given up in the moment Slack deleted it (ownGiven:
  // how that went), else none.
  async function cleanUp(record, own = [], ownGiven = null) {
    setPhase('cleaning')
    const outcome = await runCleanup(token, record, own)
    if (ownGiven) {
      for (const part of ['removed', 'kept', 'failed']) outcome.given[part] = [...(outcome.given[part] || []), ...ownGiven[part]]
    }
    if (!live.current) return
    if (outcome.settled) {
      setOwed(null); setPhase('error'); setMessage(new Settled().message)
      return
    }
    const deleted = outcome.record?.gone
      ? `Möbius forgot ${name} here, as you said it’s already deleted in Slack.`
      : setup ? `Deleted ${name} from Slack.` : `Deleted ${name} from Slack. The bridge disconnects within a minute.`
    if (!outcome.finished) {
      setOwed(outcome.record || record); setPhase('owed')
      setMessage(`${deleted} ${CLEANUP_OWED} ${tokenWords(outcome.given)}`.trim())
      return
    }
    setOwed(null); setPhase('done')
    setMessage(`${deleted} ${tokenWords(outcome.given)}`.trim())
    onDeleted?.(record.appId, outcome.record?.gone)
  }

  // The owner settles a delete whose outcome Slack didn't make clear.
  async function settleGone() {
    let recorded
    try {
      recorded = await markDeleted(owed.op, true)
    } catch (err) {
      setOwed(null); setPhase('error')
      setMessage(err instanceof Settled ? err.message : 'Couldn’t save that. Try again.')
      return
    }
    await cleanUp(recorded)
  }

  async function settleKept() {
    try {
      await closeAsking(owed.op)
    } catch (err) {
      setOwed(null); setPhase('error')
      setMessage(err instanceof Settled ? err.message : 'Couldn’t save that. Try again.')
      return
    }
    setOwed(null); setPhase('idle'); setMessage(`Kept ${name}; nothing in Möbius changed.`)
  }

  if (!canFind) return null
  const confirming = phase === 'confirm' || phase === 'deleting' || phase === 'renewing' || phase === 'allowing'

  return (
    <>
      {!confirming && !['done', 'cleaning', 'asking'].includes(phase) && (
        <div className="sb-actions" style={small ? { marginTop: 0 } : undefined}>
          {phase === 'owed' && owed ? (
            <button type="button" className={`sb-btn${small ? ' small' : ''}`} onClick={() => cleanUp(owed)}>Finish cleanup</button>
          ) : (
            <>
              {stale && (
                <button type="button" className={`sb-btn${small ? ' small' : ''}`} onClick={() => renewThenDelete(stale)}>
                  <Key width={16} height={16} aria-hidden="true" />Paste a fresh token
                </button>
              )}
              <button type="button" ref={openerRef} className={`sb-btn danger-quiet${small ? ' small' : ''}`} onClick={ask}
                disabled={phase === 'finding'}>
                <Trash width={16} height={16} aria-hidden="true" />{phase === 'finding' ? 'Finding the app…' : label}
              </button>
            </>
          )}
        </div>
      )}
      {confirming && (
        <div className="sbd-confirm" role="group" aria-labelledby="sbd-title">
          <h3 id="sbd-title" tabIndex={-1} ref={confirmRef}>Delete {name} from Slack?</h3>
          <ul>
            <li>Slack removes the app and its bot from your workspace, for everyone. It can’t be undone.</li>
            <li>{setup ? 'Its tokens stop working, and Möbius removes them.' : 'The bridge disconnects, and Möbius removes the app’s tokens, which stop working.'} Your Slack configuration token is removed too; Create new app asks for a fresh one.</li>
            <li>Your Team list is cleared, and Gmail and Google Meet are turned off in Integrations.</li>
            <li>Channels, skills and schedules in Slack Bridge stay, ready for a new app.</li>
          </ul>
          <div className="sb-actions">
            <button type="button" className="sb-btn danger" onClick={() => remove()} disabled={busy}>
              <Trash width={16} height={16} aria-hidden="true" />{phase === 'deleting' ? 'Deleting…' : phase === 'renewing' ? 'Waiting for a token…' : phase === 'allowing' ? 'Waiting for your OK…' : 'Delete for good'}
            </button>
            <button type="button" className="sb-btn quiet" onClick={cancel} disabled={phase === 'deleting'}>Keep it</button>
          </div>
          <p className="sbc-hint" style={{ marginTop: 10 }}>
            Deleting uses your Slack configuration token, the same one Create new app uses. Möbius asks you to allow it.
          </p>
        </div>
      )}
      {phase === 'cleaning' && <p className="sbd-msg" role="status">Cleaning up in Möbius…</p>}
      {message && (
        <p className={`sbd-msg ${['error', 'needs-key', 'asking', 'owed'].includes(phase) ? 'bad' : ''}`}
          role={['error', 'needs-key', 'asking', 'owed'].includes(phase) ? 'alert' : 'status'}>{message}</p>
      )}
      {phase === 'asking' && owed && <AskingButtons onGone={settleGone} onKeep={settleKept} small={small} />}
    </>
  )
}
