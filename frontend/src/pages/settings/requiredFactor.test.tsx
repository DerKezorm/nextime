// @vitest-environment jsdom
/**
 * The page that asks for the second factor (konten 1.4.0, E70): where the operator requires one and the account has
 * none, every page leads to Settings › Security, and there the box "Passkeys" with "Add a passkey" stands beside the
 * second factor: a passkey is a second factor too. The codes a first passkey brings stay on the page until "I have
 * them"; loading the account again after that leads nowhere else.
 */
import { act, useEffect } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter, useLocation } from 'react-router-dom'

import App from '../../App'
import i18n from '../../i18n'
import { AuthProvider } from '../../state/auth'

const REQUIRED = {
  id: 1, name: 'anna', display_name: 'Anna', email: 'anna@example.com', role: 'member', sign_in: 'password', language: '',
  two_factor: false, two_factor_recovery_left: 0, passkeys: 0, passkeys_can_add: true, factor_state: 'required',
  second_factor_setup_required: true, version: '0.1.0', whats_new_seen: '0.1.0', min_password: 12,
}
const FREE = { ...REQUIRED, passkeys: 1, two_factor_recovery_left: 10, factor_state: 'passkey', second_factor_setup_required: false }

let me: Record<string, unknown> = REQUIRED
const calls: { method: string; path: string }[] = []
let root: Root
let box: HTMLDivElement
let here = ''

function reply(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

beforeEach(async () => {
  ;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
  me = REQUIRED
  calls.length = 0
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(input), 'http://localhost').pathname
      const method = init?.method ?? 'GET'
      calls.push({ method, path })
      if (path === '/api/setup') return reply(200, { needs_setup: false, signed_in: true, code_required: false, version: '0.1.0', min_password: 12 })
      if (path === '/api/auth/me') return reply(200, me)
      if (path === '/api/auth/methods') return reply(200, { password: true, providers: [] })
      if (path === '/api/auth/totp/setup') return reply(200, { waiting: false })
      if (path === '/api/auth/passkeys/begin') return reply(200, { token: 't', options: { challenge: 'AQID', rp: { name: 'nextime', id: 'localhost' }, user: { id: 'BAUG', name: 'anna', displayName: 'Anna' }, pubKeyCredParams: [] } })
      if (path === '/api/auth/passkeys/finish') {
        // The server frees the account with the first passkey; the page learns it only when it loads the account.
        me = FREE
        return reply(200, { uid: 'k1', name: 'Laptop', created_at: '2026-12-05T10:00:00Z', last_used_at: null, recovery_codes: ['ggggg-hhhhh'] })
      }
      return reply(200, [])
    }),
  )
  // A browser that can do passkeys, and a device that makes one.
  Object.defineProperty(window, 'isSecureContext', { value: true, configurable: true })
  Object.defineProperty(window, 'PublicKeyCredential', { value: function PublicKeyCredential() {}, configurable: true })
  const create = vi.fn(async () => ({
    id: 'cred',
    rawId: new Uint8Array([1, 2, 3]).buffer,
    type: 'public-key',
    response: { clientDataJSON: new Uint8Array([4]).buffer, attestationObject: new Uint8Array([5]).buffer, getTransports: () => ['internal'] },
    getClientExtensionResults: () => ({}),
    authenticatorAttachment: 'platform',
  }))
  Object.defineProperty(navigator, 'credentials', { value: { create, get: vi.fn() }, configurable: true })
  box = document.createElement('div')
  document.body.append(box)
  root = createRoot(box)
  await i18n.changeLanguage('en')
})

afterEach(() => {
  act(() => root.unmount())
  box.remove()
  document.body.innerHTML = ''
  vi.unstubAllGlobals()
})

async function settle(): Promise<void> {
  for (let i = 0; i < 12; i++) await act(async () => await Promise.resolve())
}

function Where() {
  const { pathname } = useLocation()
  useEffect(() => {
    here = pathname
  }, [pathname])
  return null
}

async function open(at: string): Promise<void> {
  await act(async () =>
    root.render(
      <MemoryRouter initialEntries={[at]}>
        <AuthProvider>
          <App />
          <Where />
        </AuthProvider>
      </MemoryRouter>,
    ),
  )
  await settle()
}

const byTestId = (id: string) => document.querySelector<HTMLElement>(`[data-testid="${id}"]`)
const buttonIn = (scope: ParentNode | null, text: string) =>
  [...(scope?.querySelectorAll<HTMLButtonElement>('button') ?? [])].find((button) => button.textContent?.trim() === text) ?? null

async function click(element: HTMLElement | null): Promise<void> {
  expect(element).not.toBeNull()
  await act(async () => element!.click())
  await settle()
}

function type(field: HTMLInputElement, value: string) {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(field, value)
  act(() => void field.dispatchEvent(new Event('input', { bubbles: true })))
}

describe('the page that asks for the second factor (konten 1.4.0)', () => {
  it('leads to Security and shows the box "Passkeys" with "Add a passkey" beside the second factor', async () => {
    await open('/')
    expect(here).toBe('/settings/security')
    expect(document.body.textContent).toContain(i18n.t('me.setupFirst'))
    expect(byTestId('passkey-add')).not.toBeNull()
    expect(byTestId('passkey-add')?.textContent).toContain(i18n.t('account.passkeyAdd'))
  })

  it('keeps the codes of the first passkey on the page until "I have them", and stays there after', async () => {
    await open('/')
    await click(byTestId('passkey-add'))
    const dialog = byTestId('passkey-add-dialog')
    type(dialog!.querySelector<HTMLInputElement>('input[type="password"]')!, 'the own password')
    await click(buttonIn(dialog, i18n.t('account.passkeyAdd')))
    expect(calls.some((call) => call.path === '/api/auth/passkeys/finish')).toBe(true)
    expect(byTestId('recovery-codes')?.textContent).toContain('ggggg-hhhhh')
    expect(here).toBe('/settings/security')
    await click(byTestId('recovery-codes-done'))
    expect(byTestId('recovery-codes')).toBeNull()
    expect(here).toBe('/settings/security')
    expect(document.body.textContent).not.toContain(i18n.t('me.setupFirst'))
  })
})
