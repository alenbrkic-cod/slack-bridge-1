import React, { useEffect, useRef, useState } from 'react'
import { CheckCircleFilled, ExternalLink, Key, Plus, Reload } from '@openai/apps-sdk-ui/components/Icon'
import { ANSWER_WHERE, CONFIG_KEY, DeleteApp, FRESH_WORDS, Problem, configRequest, freshConfigToken, slackCall, waitForConfigKey } from './SlackApp.jsx'
import { AddToSlack, LOCAL_RETURN, SIGNIN_FILE, askForSignin, keepHeader, nextSignin, signinRedirect } from './SignIn.jsx'

// Create new app: makes the bridge's own Slack app in one step through
// Slack's app manifest API, the way Slack Bot Maker creates its bots from
// its "Möbius agent" template, then walks the owner through installing it
// and adding its two tokens. The manifest carries everything the bridge
// needs, so SlackApp.jsx's check finds nothing missing afterwards.
//
// The configuration token stays in the key vault: the window borrows it for
// exactly apps.manifest.validate, apps.manifest.create and apps.icon.set.
//
// On a Möbius that can finish a Slack sign-in itself (SignIn.jsx), the app is
// made for Add to Slack instead of a pasted bot token: the vault keeps its
// client id and secret from Slack's answer, the owner approves that key once
// and signs it in. Only the app-level token is still pasted. Without an HTTPS
// address the app returns to SignIn.jsx's LOCAL_RETURN, and the owner pastes
// the address Slack's tab ends on.

const CREATED = 'created-app.json' // { appId, name, at, signin?, previous? }: the app made here, until it connects
const SAVED = 'slack-app.json' // SlackApp.jsx's remembered app id
// { by, at, n, outcome? }: the window making an app right now. One OK on the
// configuration token wakes every window waiting for it, and Slack makes a new
// app for every apps.manifest.create, so only the window holding this creates.
// Releasing it (by: '') carries the create's outcome in the same write, so
// other windows learn what happened even when saving created-app.json failed:
// { kind: 'made', entry }, 'none' (Slack refused, so no app was made) or
// 'unknown' (Slack may have made one). A claim older than CLAIM_MS was left by
// a window that closed mid-way (one create's calls end well within it), and
// says nothing about whether Slack made an app. n counts every claim and
// release: a Create press notes it when pressed, so whether it follows a
// holder or reaches the claim after a release, a create that settled during
// the press decides it (claimCreate), never a second create.
const CLAIM = 'creating.json'
const CLAIM_MS = 6 * 60 * 1000
const CONFIG_TOKEN_PAGE = 'https://api.slack.com/apps'
const COLOR = '#4A154B'
const NAME_MAX = 35

const DEFAULT_NAME = 'Mobius'

// Creating also sets the new app's icon (apps.icon.set, which takes the same
// configuration token for an app it made).
const CREATE_REQUEST = (() => {
  const request = configRequest(['validate', 'create'],
    'Creates the Slack Bridge app in your Slack workspace through Slack\'s app manifest API, and sets its icon.')
  request.sites[0].paths.push('/api/apps.icon.set')
  return request
})()

const newId = () => `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`

// The claim as the server has it now.
async function readClaim() {
  const { value, version, offline } = await window.mobius.storage.getWithVersion(CLAIM)
  if (offline) throw new Problem('network', 'Möbius couldn’t check whether another Slack Bridge window is creating the app. Try again.')
  return { value: value || null, version, n: value?.n || 0 }
}

const holding = (value) => !!value?.by && Date.now() - (value.at || 0) < CLAIM_MS

// What a create that ended in another window means here: a released claim's
// outcome; an expired one, or one with none, can't tell.
const endedAs = (value) => (!value?.by && value?.outcome) || { kind: 'unknown' }

// Takes the create claim for the press that noted n = base. Answers 'took';
// 'held' while another window holds it (or the write isn't confirmed); or
// { outcome } when another window's create ended since the press, with an
// app made or perhaps made: that decides the press instead of a second create.
// One that made no app leaves the press free to create.
async function claimCreate(by, base) {
  for (let tries = 0; tries < 2; tries += 1) {
    const { value, version, n } = await readClaim()
    const mine = value?.by === by
    if (!mine && holding(value)) return 'held'
    if (!mine && n > base && endedAs(value).kind !== 'none') return { outcome: endedAs(value) }
    try {
      const sent = await window.mobius.storage.durableWrite(CLAIM, { by, at: Date.now(), n: n + 1 }, version ? { ifMatch: version } : { ifNoneMatch: true })
      return sent?.durability === 'synced' ? 'took' : 'held'
    } catch (err) {
      if (err?.code !== 'conflict') throw err
      // Someone wrote it between the read and the write: read it again.
    }
  }
  return 'held'
}

async function releaseCreate(by, outcome) {
  const { value, version, n } = await readClaim()
  if (value?.by !== by || !version) return
  await window.mobius.storage.durableWrite(CLAIM, { by: '', at: Date.now(), n: n + 1, outcome }, { ifMatch: version }).catch(() => {})
}

// Slack, or Möbius before sending, refused it: no app was made.
const REFUSED = new Set(['slack', 'stale-config', 'vault'])

// The new app's icon (ICON_JPEG, the Möbius icon at 512 px, Slack's smallest
// app icon), uploaded to the app Slack just made. Answers '' when Slack took
// it, else why not; creating goes on either way, and the finish card says
// where to add it by hand.
async function setIcon(token, slackAppId) {
  try {
    const bytes = Uint8Array.from(atob(ICON_JPEG), (c) => c.charCodeAt(0))
    const form = new FormData()
    form.append('app_id', slackAppId)
    form.append('file', new Blob([bytes], { type: 'image/jpeg' }), 'mobius.jpg')
    const res = await fetch(`/api/keys/use/${CONFIG_KEY}/slack.com/api/apps.icon.set`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}` }, body: form,
    })
    if (res.headers.get('X-Vault-Denied')) return 'Slack Bridge isn’t allowed to set it yet.'
    const body = await res.json().catch(() => null)
    if (body?.ok) return ''
    return body?.error ? `Slack said: ${body.error}.` : `Slack answered unexpectedly (HTTP ${res.status}).`
  } catch {
    return 'Couldn’t reach Slack.'
  }
}

export const CREATE_APP_CSS = `
  .sbc-head { display: flex; align-items: center; gap: 12px; margin-bottom: 6px; }
  .sbc-head h2 { margin: 0; }
  .sbc-sub { color: var(--muted); font-size: 14px; line-height: 1.5; margin: 0 0 16px; }
  .sbc-field { display: flex; flex-direction: column; gap: 6px; margin-bottom: 14px; max-width: 420px; }
  .sbc-label { font-size: 13px; font-weight: 600; color: var(--muted); }
  .sbc-input { min-height: 44px; border-radius: 12px; border: 1px solid var(--border); background: var(--bg);
    color: var(--text); font: inherit; font-size: 16px; padding: 10px 12px; width: 100%; }
  .sbc-input:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .sbc-hint { font-size: 13px; color: var(--muted); line-height: 1.5; margin: 0; }
  .sbc-msg { font-size: 14px; line-height: 1.5; margin: 12px 0 0; }
  .sbc-msg.bad { color: var(--danger-text); }
  .sbc-msg.ok { color: var(--green-text); }
  .sbc-gets { margin: 0 0 14px; }
  .sbc-gets > summary { cursor: pointer; min-height: 40px; display: flex; align-items: center; font-size: 14px;
    font-weight: 600; border-radius: 8px; }
  .sbc-gets > summary:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .sbc-gets ul { margin: 4px 0 0; padding-left: 20px; font-size: 13.5px; line-height: 1.6; }
  .sbc-gets code, .sbc-steps code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12.5px;
    padding: 1px 6px; border-radius: 6px; background: var(--surface-2); }
  .sbc-token { margin: 0 0 4px; padding-left: 20px; display: flex; flex-direction: column; gap: 6px;
    font-size: 14px; line-height: 1.5; }
  .sbc-token a, .sbc-hint a { color: var(--accent-text); }
  .sbc a.sb-btn { text-decoration: none; }
  .sbc .sb-btn:disabled { opacity: .55; cursor: default; }
  .sbc .sb-btn.small { min-height: 40px; padding: 0 14px; font-size: 14px; }
  .sbc-steps { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column;
    border: 1px solid var(--border); border-radius: 14px; background: var(--bg); overflow: hidden; }
  .sbc-step { display: flex; gap: 14px; padding: 14px 16px; border-top: 1px solid var(--border); }
  .sbc-step:first-child { border-top: 0; }
  .sbc-step.later { opacity: .6; }
  .sbc-num { width: 28px; height: 28px; border-radius: 50%; flex: none; display: grid; place-items: center;
    font-size: 13px; font-weight: 700; background: var(--surface-2); color: var(--muted); margin-top: 1px; }
  .sbc-step.now .sbc-num { background: var(--accent-fill); color: var(--accent-fg); }
  .sbc-step.done .sbc-num { background: none; color: var(--green); }
  .sbc-step-body { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 8px; }
  .sbc-step-title { font-size: 14.5px; font-weight: 650; line-height: 1.35; }
  .sbc-step-how { font-size: 13.5px; color: var(--muted); line-height: 1.5; margin: 0; }
  .sbc-step-actions { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  .sbc-hidden { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
  .sbs-msg { flex-basis: 100%; }
  .sbs-msg.bad { color: var(--danger-text); }
  .sbs-paste { flex-basis: 100%; display: flex; flex-direction: column; gap: 8px; max-width: 520px; }
  .sbs-paste-row { display: flex; gap: 8px; align-items: center; }
  .sbs-paste-row .sbc-input { flex: 1; min-width: 0; }
  .sbs-paste-row .sb-btn.small { min-height: 44px; }
  .sbc-spin { animation: sbc-spin 1s linear infinite; }
  @keyframes sbc-spin { to { transform: rotate(360deg) } }
  @media (prefers-reduced-motion: reduce) { .sbc-spin { animation: none; } }
`

// The bridge's Slack app as a manifest: Bot Maker's "Möbius agent" template
// plus what only the bridge uses (files, Interactivity for its buttons).
// With a sign-in address it is made for Add to Slack: Slack sends the owner
// back there (LOCAL_RETURN without an HTTPS address), and rotating tokens let
// the vault renew the bot's token.
export function bridgeManifest(name, { scopes, events }, redirectUri = null) {
  const n = name.trim()
  return {
    display_information: { name: n, background_color: COLOR },
    features: {
      app_home: { home_tab_enabled: false, messages_tab_enabled: true, messages_tab_read_only_enabled: false },
      bot_user: { display_name: n, always_online: true },
    },
    oauth_config: { ...(redirectUri ? { redirect_urls: [redirectUri] } : {}), scopes: { bot: [...scopes] } },
    settings: {
      event_subscriptions: { bot_events: [...events] },
      // With Socket Mode, button presses arrive over the same connection: no request URL.
      interactivity: { is_enabled: true },
      org_deploy_enabled: false,
      socket_mode_enabled: true,
      token_rotation_enabled: !!redirectUri,
    },
  }
}

export function nameProblem(name) {
  const n = name.trim()
  if (!n) return 'Give it a name.'
  if (n.length > NAME_MAX) return `Slack allows names up to ${NAME_MAX} characters.`
  return ''
}

const links = (appId) => ({
  install: `https://api.slack.com/apps/${appId}/install-on-team`,
  appToken: `https://api.slack.com/apps/${appId}/general`,
  settings: `https://api.slack.com/apps/${appId}`,
})

// Slack didn't take the default icon on creating: say why and where to add it.
function IconNote({ created }) {
  if (!created.iconProblem) return null
  return (
    <p className="sbc-hint" style={{ margin: '-6px 0 14px' }}>
      Its icon wasn’t set ({created.iconProblem.replace(/\.$/, '')}). Add one under <b>Display Information</b>
      on its <a href={links(created.appId).settings} target="_blank" rel="noreferrer">Slack settings page</a>.
    </p>
  )
}

function Step({ n, title, done, now, children }) {
  return (
    <li className={`sbc-step ${done ? 'done' : now ? 'now' : 'later'}`} aria-current={now && !done ? 'step' : undefined}>
      <span className="sbc-num" aria-hidden="true">{done ? <CheckCircleFilled width={24} height={24} /> : n}</span>
      <div className="sbc-step-body">
        <div className="sbc-step-title">{title}<span className="sbc-hidden">{done ? ' — done' : ''}</span></div>
        {!done && children}
      </div>
    </li>
  )
}

const SIGNIN_WORDS = {
  denied: 'You declined Slack Bridge’s sign-in. Allow it in Möbius Settings › Keys, then press Allow again.',
  paused: 'Slack Bridge’s sign-in is paused. Switch it back on in Möbius Settings › Keys.',
  error: 'Möbius couldn’t reach your key vault. Try again in a moment.',
}

// Lives on Home and shows only while no Slack app is connected: there is no
// replacing a connected app from here.
// keysReady: the bot's key (pasted token or Add to Slack sign-in) and the
// app-level token are allowed; connected: a Slack app is connected.
// signin: SignIn.jsx useBotSignin; appKey: the app-level token's request status;
// liveKey: the key the bridge's bot answers with, from its status.
export function CreateApp({ token, needs, keysReady, connected, asking, onAddTokens, signin, appKey, liveKey }) {
  const [name, setName] = useState(DEFAULT_NAME)
  const [phase, setPhase] = useState('idle') // idle | checking | creating | needs-key | checked | error
  const [message, setMessage] = useState('')
  const [created, setCreated] = useState(null) // { appId, name, at, signin? }
  const [orphan, setOrphan] = useState(null) // { id, name }: made for Add to Slack, but the vault didn't keep its client
  const [loaded, setLoaded] = useState(false)
  // Add to Slack's return address (LOCAL_RETURN: the owner pastes it back);
  // null: paste tokens as before; undefined: still asking.
  const [redirect, setRedirect] = useState(undefined)
  const [allow, setAllow] = useState('') // the sign-in key's request: granted | pending | denied | paused | error
  const [allowing, setAllowing] = useState(false)
  // Slack's words and which button, while the owner declined a fresh token.
  const [stale, setStale] = useState(null) // { words, create }
  const [waiting, setWaiting] = useState(false) // a press waits for the owner's OK on the token
  const live = useRef(true)
  // The Create or Check press a wait belongs to: Stop waiting, or a Slack
  // app connecting meanwhile (this card then shows nothing), clears it, so a
  // late OK sends nothing.
  const press = useRef(null)
  const connectedNow = useRef(connected)
  connectedNow.current = connected
  const windowId = useRef(newId())
  useEffect(() => () => { live.current = false }, [])
  useEffect(() => {
    if (!connected || !press.current) return
    press.current = null
    setWaiting(false); setPhase('idle'); setMessage('')
  }, [connected])

  function stopWaiting() {
    press.current = null
    setWaiting(false); setPhase('idle'); setMessage('')
  }

  useEffect(() => {
    window.mobius.storage.get(CREATED)
      .then((saved) => {
        if (!saved?.appId) return
        // An older version saved an app it couldn't finish; it's reported on creating now.
        if (saved.keepFailed) window.mobius.storage.set(CREATED, null).catch(() => {})
        else setCreated(saved)
      })
      .catch(() => {})
      .finally(() => setLoaded(true))
    let live = true
    signinRedirect(token).then((uri) => { if (live) setRedirect(uri) })
    return () => { live = false }
  }, [token])

  // Asking again is how the vault is checked; the owner answers in the dialog over this window.
  async function askToSignIn(key) {
    setAllowing(true)
    const status = await askForSignin(token, key)
    setAllow(status); setAllowing(false)
    return status
  }
  // Asked only from step 1's Allow (or right after Create new app), never on
  // open: the dialog would cover the steps before the owner reads them.
  const signinKey = created?.signin || ''
  // While the dialog waits on the owner, check now and then whether they allowed it.
  useEffect(() => {
    if (!signinKey || allow !== 'pending') return undefined
    const timer = setInterval(() => { if (window.mobius.visible !== false) askToSignIn(signinKey) }, 8000)
    return () => clearInterval(timer)
  }, [signinKey, allow]) // eslint-disable-line react-hooks/exhaustive-deps

  // Once the bridge answers in Slack the app is set up: forget it, so a
  // later outage never brings the setup steps back.
  useEffect(() => {
    if (!connected || !created) return
    setCreated(null)
    window.mobius.storage.set(CREATED, null).catch(() => {})
  }, [connected, created])

  const problem = nameProblem(name)
  const busy = phase === 'checking' || phase === 'creating' || phase === 'renewing'

  // Slack rejected the configuration token: ask for a fresh one over this
  // window, then press the same button again by itself.
  async function renewThenRun(words, create) {
    setPhase('renewing'); setStale(null); setMessage(`${words} ${FRESH_WORDS.waiting}`)
    let result
    try { result = await freshConfigToken(token, () => live.current) } catch (err) { result = err.message }
    if (result === 'saved') return run(create)
    if (result === 'gone') return undefined
    setPhase('error')
    if (result === 'declined') { setStale({ words, create }); setMessage(`${words} ${FRESH_WORDS.declined}`) }
    else setMessage(result === 'paused' ? FRESH_WORDS.paused : `${words} ${typeof result === 'string' ? result : ''}`.trim())
    return undefined
  }

  // Borrowing the configuration token first asks the owner to allow it; the
  // pressed button carries on by itself once they do.
  async function allowed(create, current) {
    const status = await waitForConfigKey(token, CREATE_REQUEST, {
      live: current,
      onWaiting: () => { setWaiting(true); setMessage(`Allow Slack Bridge to use your Slack configuration token ${ANSWER_WHERE}, pasting it there if it’s new. ${create ? 'Creating' : 'Checking'} carries on by itself.`) },
    })
    if (status === 'gone') return false
    setWaiting(false)
    if (status === 'granted') { setMessage(''); return true }
    setPhase('needs-key')
    setMessage(status === 'denied'
      ? `You declined Slack Bridge’s use of your Slack configuration token. Allow it in Settings › Keys › ${CONFIG_KEY}, then try again.`
      : status === 'paused'
        ? `Slack Bridge’s use of your Slack configuration token is paused. Switch it back on in Settings › Keys › ${CONFIG_KEY}.`
        : 'Möbius couldn’t tell whether Slack Bridge may use your Slack configuration token. Try again.')
    return false
  }

  // Another window holds the create claim: follow it to the app it makes
  // instead of making a second one. Create is offered again only when that
  // window said no app was made.
  // Another window's create ended during this press: show the app it made,
  // or say what happened; never create a second one from this press.
  function settle(outcome) {
    press.current = null; setWaiting(false); setPhase('idle')
    if (outcome?.kind === 'made' && outcome.entry?.appId) { setCreated(outcome.entry); setMessage(''); return }
    setMessage(outcome?.kind === 'none'
      ? `Another Slack Bridge window’s create made no app${outcome.why ? `: ${outcome.why}` : '.'} Press Create in Slack to try again.`
      : 'Another Slack Bridge window stopped creating the app, and Möbius can’t tell whether Slack made it. Check Slack’s apps page before pressing Create in Slack again.')
  }

  async function follow(current) {
    setWaiting(true); setMessage('Another Slack Bridge window is creating the app. This one shows it once it’s made.')
    while (current()) {
      // The claim first, then the app: a release seen here was written after
      // any app the other window saved.
      const claim = await readClaim().catch(() => null)
      const made = claim && await window.mobius.storage.getWithVersion(CREATED).catch(() => null)
      if (!current()) return
      if (made?.value?.appId) { settle({ kind: 'made', entry: made.value }); return }
      if (made && !holding(claim.value)) { settle(endedAs(claim.value)); return }
      await new Promise((resolve) => setTimeout(resolve, 2000))
    }
  }

  async function run(create) {
    if (problem) { setPhase('error'); setMessage(problem); return }
    const mine = {}
    press.current = mine
    // This press, on a card that still offers Create: nothing connected meanwhile.
    const current = () => live.current && press.current === mine && !connectedNow.current
    setPhase(create ? 'creating' : 'checking'); setMessage(''); setStale(null); setOrphan(null)
    let claimed = false
    let outcome = { kind: 'none' } // what the claim's release tells other windows
    try {
      // Where creating stood when pressed: a create another window ends after
      // this decides this press.
      const base = create ? (await readClaim()).n : 0
      if (!current()) return
      if (!(await allowed(create, current))) return
      // Asked once on opening; an answer still on its way counts as "paste tokens".
      const redirectUri = redirect || null
      const manifest = JSON.stringify(bridgeManifest(name, needs, redirectUri))
      await slackCall(token, CONFIG_KEY, 'apps.manifest.validate', { manifest })
      if (!current()) return
      if (!create) { setPhase('checked'); setMessage('Slack is happy with these settings.'); return }
      const turn = await claimCreate(windowId.current, base)
      claimed = turn === 'took'
      if (!current()) return
      if (turn === 'held') { await follow(current); return }
      if (!claimed) { settle(turn.outcome); return }
      // Another window may have made one just before this one took the claim.
      const made = await window.mobius.storage.getWithVersion(CREATED)
      if (!current()) return
      if (made.value?.appId) { setCreated(made.value); setPhase('idle'); return }
      let kept = null
      let refused = null
      // Never the key the bridge answers with: keeping again would sign it out.
      const next = redirectUri ? nextSignin(await window.mobius.storage.get(SIGNIN_FILE).catch(() => null), liveKey) : null
      if (!current()) return // nothing awaited between here and sending it
      outcome = { kind: 'unknown' }
      const result = await slackCall(token, CONFIG_KEY, 'apps.manifest.create', { manifest }, redirectUri ? {
        headers: { 'X-Vault-Keep': keepHeader(next.keep) },
        onHeaders: (h) => { kept = h.get('X-Vault-Kept'); refused = h.get('X-Vault-Keep-Refused') },
      } : {})
      // Made to sign in, but the vault didn't keep its client: no way to finish
      // it, so nothing is saved and the owner deletes it and creates again.
      if (redirectUri && !kept) {
        outcome = { kind: 'unknown' } // made, but only this window can finish it: by deleting it
        setOrphan({ id: result.app_id, name: name.trim() }); setPhase('error')
        setMessage(`Slack made ${name.trim()}, but Möbius couldn’t keep the details it needs for Add to Slack (${refused || 'no answer'}). Delete it below, then press Create in Slack again.`)
        return
      }
      const entry = { appId: result.app_id, name: name.trim(), at: Date.now() }
      const iconProblem = await setIcon(token, result.app_id)
      if (iconProblem) entry.iconProblem = iconProblem
      if (redirectUri) {
        entry.signin = kept
        if (next.previous) entry.previous = next.previous
      }
      outcome = { kind: 'made', entry }
      setCreated(entry); setOrphan(null); setPhase('idle'); setMessage(''); setAllow('')
      try {
        await window.mobius.storage.set(CREATED, entry)
        // The bridge job reads this to sign its bot in with the new key, once
        // slack-app-token is the new app's too; until then it keeps previous.
        if (entry.signin) {
          await window.mobius.storage.set(SIGNIN_FILE, {
            key: entry.signin, appId: result.app_id, at: entry.at, keep: next.keep,
            ...(redirectUri === LOCAL_RETURN ? { paste: true } : {}),
            ...(next.previous ? { previous: next.previous } : {}),
          })
        }
        // Settings' permissions check follows the new app.
        await window.mobius.storage.set(SAVED, { appId: result.app_id })
      } catch { /* the steps still show until this window closes */ }
      if (entry.signin) askToSignIn(entry.signin)
    } catch (err) {
      if (outcome.kind === 'unknown' && REFUSED.has(err?.kind)) outcome = { kind: 'none', why: err.message }
      if (!current()) return
      setWaiting(false)
      if (err?.kind === 'stale-config') { await renewThenRun(err.message, create); return }
      setPhase('error')
      setMessage(err instanceof Problem || err?.message ? err.message : 'Couldn’t reach Slack. Try again.')
    } finally {
      if (claimed) await releaseCreate(windowId.current, outcome).catch(() => {})
    }
  }

  if (!loaded || connected) return null

  if (created?.signin) {
    const l = links(created.appId)
    const mine = signin?.key === created.signin
    const signedIn = mine && signin.signedIn === true
    const allowed = signedIn || allow === 'granted'
    const appTokenIn = appKey === 'granted'
    const current = !allowed ? 1 : !signedIn ? 2 : !appTokenIn ? 3 : 4
    return (
      <section className="sb-card sbc" aria-labelledby="sbc-made">
        <div className="sbc-head"><h2 id="sbc-made">Finish setting up {created.name}</h2></div>
        <p className="sbc-sub">
          <b>{created.name}</b> now exists in your Slack workspace with everything the bridge needs.
          Allow it, add it to Slack and give it one token to switch it on.
        </p>
        <IconNote created={created} />
        <ol className="sbc-steps">
          <Step n={1} title="Allow Slack Bridge to sign in" done={allowed} now={current === 1}>
            <p className="sbc-step-how">Möbius asks you in a dialog over this window. Its details came straight from Slack, so there’s nothing to paste.</p>
            {SIGNIN_WORDS[allow] && <p className="sbc-msg bad" role="alert">{SIGNIN_WORDS[allow]}</p>}
            <div className="sbc-step-actions">
              <button type="button" className="sb-btn small" onClick={() => askToSignIn(created.signin)} disabled={allowing}>
                <Key width={16} height={16} aria-hidden="true" />{allowing ? 'Asking…' : allow === 'pending' ? 'Check again' : 'Allow'}
              </button>
            </div>
          </Step>
          <Step n={2} title="Add to Slack" done={signedIn} now={current === 2}>
            <p className="sbc-step-how">Press <b>Add to Slack</b>, pick your workspace and press <b>Allow</b>.{mine && signin.paste ? ' Then paste the address of the page that can’t load back here.' : ''} That installs {created.name} and signs the bridge in, with no bot token to copy.</p>
            {current === 2 && mine && (
              <div className="sbc-step-actions">
                <AddToSlack token={token} signin={signin} scopes={needs.scopes} small />
              </div>
            )}
          </Step>
          <Step n={3} title="Add its app-level token" done={appTokenIn} now={current === 3}>
            <p className="sbc-step-how">Press <b>Get token in Slack</b>. Under <b>App-Level Tokens</b> press <b>Generate Token and Scopes</b>, add <code>connections:write</code> and generate. Copy the <code>xapp-…</code> token.</p>
            <p className="sbc-step-how">Then press <b>Add app-level token</b>. Möbius asks you to allow it, and that’s where you paste it. If Settings › Keys already holds <code>slack-app-token</code> from another Slack app, replace its value there.</p>
            <div className="sbc-step-actions">
              <a className="sb-btn small quiet" href={l.appToken} target="_blank" rel="noreferrer">Get token in Slack<ExternalLink width={14} height={14} aria-hidden="true" /></a>
              <button type="button" className="sb-btn small" onClick={onAddTokens} disabled={asking}>
                <Key width={16} height={16} aria-hidden="true" />{asking ? 'Asking…' : 'Add app-level token'}
              </button>
            </div>
          </Step>
        </ol>
        <div className="sb-actions">
          <a className="sb-btn quiet" href={l.settings} target="_blank" rel="noreferrer">Open it in Slack<ExternalLink width={14} height={14} aria-hidden="true" /></a>
        </div>
        <DeleteApp token={token} app={{ id: created.appId, name: created.name }} setup
          label="Delete it and start over" onDeleted={(_id, gone) => { setCreated(null); setPhase('idle'); setMessage(gone ? `Forgot ${created.name} here, as you said it’s already deleted in Slack. Create a new app whenever you’re ready.` : `Deleted ${created.name} from Slack.`) }} />
      </section>
    )
  }

  if (created) {
    const l = links(created.appId)
    const tokensIn = keysReady
    const current = !tokensIn ? (asking ? 3 : 1) : 4
    return (
      <section className="sb-card sbc" aria-labelledby="sbc-made">
        <div className="sbc-head"><h2 id="sbc-made">Finish setting up {created.name}</h2></div>
        <p className="sbc-sub">
          <b>{created.name}</b> now exists in your Slack workspace with everything the bridge needs.
          Install it and add its two tokens to switch it on.
        </p>
        <IconNote created={created} />
        <ol className="sbc-steps">
          <Step n={1} title="Install it in Slack" done={tokensIn} now={current === 1}>
            <p className="sbc-step-how">Press <b>Install in Slack</b> and allow it. Then copy the <b>Bot User OAuth Token</b> (<code>xoxb-…</code>) Slack shows on its OAuth &amp; Permissions page.</p>
            <div className="sbc-step-actions">
              <a className="sb-btn small" href={l.install} target="_blank" rel="noreferrer">Install in Slack<ExternalLink width={14} height={14} aria-hidden="true" /></a>
            </div>
          </Step>
          <Step n={2} title="Get its app-level token" done={tokensIn} now={false}>
            <p className="sbc-step-how">Press <b>Get token in Slack</b>. Under <b>App-Level Tokens</b> press <b>Generate Token and Scopes</b>, add <code>connections:write</code> and generate. Copy the <code>xapp-…</code> token.</p>
            <div className="sbc-step-actions">
              <a className="sb-btn small quiet" href={l.appToken} target="_blank" rel="noreferrer">Get token in Slack<ExternalLink width={14} height={14} aria-hidden="true" /></a>
            </div>
          </Step>
          <Step n={3} title="Add both tokens to Möbius" done={tokensIn} now={current === 3}>
            <p className="sbc-step-how">Press <b>Add Slack tokens</b>. Möbius asks you to allow each one, and that’s where you paste it. If Settings › Keys already holds <code>slack-bot-token</code> or <code>slack-app-token</code> from another Slack app, replace their values there with these new ones.</p>
            <div className="sbc-step-actions">
              <button type="button" className="sb-btn small" onClick={onAddTokens} disabled={asking}>
                <Key width={16} height={16} aria-hidden="true" />{asking ? 'Asking…' : 'Add Slack tokens'}
              </button>
            </div>
          </Step>
        </ol>
        <div className="sb-actions">
          <a className="sb-btn quiet" href={l.settings} target="_blank" rel="noreferrer">Open it in Slack<ExternalLink width={14} height={14} aria-hidden="true" /></a>
        </div>
        <DeleteApp token={token} app={{ id: created.appId, name: created.name }} setup
          label="Delete it and start over" onDeleted={(_id, gone) => { setCreated(null); setPhase('idle'); setMessage(gone ? `Forgot ${created.name} here, as you said it’s already deleted in Slack. Create a new app whenever you’re ready.` : `Deleted ${created.name} from Slack.`) }} />
      </section>
    )
  }

  return (
    <section className="sb-card sbc" aria-labelledby="sbc-title">
      <div className="sbc-head"><h2 id="sbc-title">Create new app</h2></div>
      <label className="sbc-field">
        <span className="sbc-label">App name</span>
        <input className="sbc-input" value={name} onChange={(e) => { setName(e.target.value); if (phase === 'checked') setPhase('idle') }}
          placeholder="e.g. Mobius" maxLength={NAME_MAX} autoComplete="off" enterKeyHint="done" required aria-required="true"
          aria-invalid={!!problem} aria-describedby="sbc-name-hint" />
        <span className="sbc-hint" id="sbc-name-hint">{problem || 'The name people @mention in Slack.'}</span>
      </label>
      <details className="sbc-gets">
        <summary>What it gets ({needs.scopes.length} permissions, {needs.events.length} events)</summary>
        <ul>
          {needs.scopes.map((s) => <li key={s}>Permission <code>{s}</code></li>)}
          {needs.events.map((e) => <li key={e}>Event <code>{e}</code></li>)}
        </ul>
      </details>
      <p className="sbc-label" style={{ margin: '0 0 6px' }}>Creating uses a Slack configuration token</p>
      <ol className="sbc-token">
        <li>Open <a href={CONFIG_TOKEN_PAGE} target="_blank" rel="noreferrer">Slack’s apps page</a>, scroll to <b>Your App Configuration Tokens</b> and press <b>Generate Token</b> for your workspace.</li>
        <li>Copy the <b>Access Token</b> (it starts with <code>xoxe.xoxp-</code>), then press <b>Create in Slack</b>. Möbius asks you to allow it, and that’s where you paste it.</li>
      </ol>
      <p className="sbc-hint">It stays in your Möbius key vault and is only sent to slack.com. If Slack Bot Maker is connected to this workspace, the same token works. They last 12 hours.</p>
      {message && (
        <p className={`sbc-msg ${phase === 'error' ? 'bad' : phase === 'checked' ? 'ok' : ''}`}
          role={phase === 'error' ? 'alert' : 'status'}>{message}</p>
      )}
      {orphan && phase === 'error' && (
        <DeleteApp token={token} app={orphan} setup label={`Delete ${orphan.name}`}
          onDeleted={(_id, gone) => { setOrphan(null); setPhase('idle'); setMessage(`${gone ? `Forgot ${orphan.name} here, as you said it’s already deleted in Slack.` : `Deleted ${orphan.name} from Slack.`} Press Create in Slack to make it again.`) }} />
      )}
      <div className="sb-actions">
        {orphan && phase === 'error' && (
          <a className="sb-btn quiet" href={links(orphan.id).settings} target="_blank" rel="noreferrer">Open it in Slack<ExternalLink width={14} height={14} aria-hidden="true" /></a>
        )}
        {stale && (
          <button type="button" className="sb-btn" onClick={() => renewThenRun(stale.words, stale.create)} disabled={busy}>
            <Key width={18} height={18} aria-hidden="true" />Paste a fresh token
          </button>
        )}
        <button type="button" className={stale ? 'sb-btn quiet' : 'sb-btn'} onClick={() => run(true)} disabled={busy}>
          {phase === 'creating' ? <Reload width={18} height={18} className="sbc-spin" aria-hidden="true" /> : <Plus width={18} height={18} aria-hidden="true" />}
          {phase === 'creating' ? 'Creating…' : 'Create in Slack'}
        </button>
        <button type="button" className="sb-btn quiet" onClick={() => run(false)} disabled={busy}>
          {phase === 'checking' ? 'Checking…' : 'Check with Slack'}
        </button>
        {waiting && <button type="button" className="sb-btn quiet" onClick={stopWaiting}>Stop waiting</button>}
      </div>
    </section>
  )
}

// 512×512 JPEG of the Möbius icon; see setIcon.
const ICON_JPEG = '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'
