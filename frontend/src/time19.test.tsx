/** TIME-19 in the interface: "Teilen …" opens the dialog of the shared module teilen (its own test is
 * `nexteilen.test.tsx`; here only that nextime opens it on the module's routes with its levels), "Freigaben" under
 * Settings, the guest page, and the entries of the calendar menu. */
import App from './App'
import { calendar, calendarList } from './calendarFakes'
import type { CalendarEntry } from './features/calendars/api'
import type { GuestPage as Page, Sharing, SharesOverview } from './features/shares/api'
import { GuestPage } from './features/shares/GuestPage'
import { SharesArea } from './features/shares/SharesArea'
import i18n from './i18n'
import { AuthProvider } from './state/auth'
import { box, byText, calls, click, me, ok, render, serve, settle, signedIn, start, stop } from './testing'
import { Route, Routes } from 'react-router-dom'

const tester = me({ id: 1, name: 'tester', display_name: 'Tester', role: 'operator' })

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2026-11-26T15:05:00Z'))
  start()
  await i18n.changeLanguage('de')
})
afterEach(() => {
  stop()
  vi.useRealTimers()
  vi.restoreAllMocks()
  document.documentElement.removeAttribute('data-theme')
})

const anna = { id: 2, name: 'Anna', email: 'anna@example.com', color: 3, avatar: null }
const ben = { id: 3, name: 'Ben', email: 'ben@example.com', color: 4, avatar: null }

function sharing(change: Partial<Sharing> = {}): Sharing {
  return {
    calendar: { id: 5, name: 'Familie', color: 'green', kind: 'own' },
    rights: ['read', 'edit'],
    people: [{ ...anna, right: 'edit', since: '2026-11-20T10:00:00Z' }],
    links_allowed: true,
    link: null,
    ...change,
  }
}

const LINK = { url: 'https://kalender.example.com/abo/q8Zt3f', feed: 'https://kalender.example.com/abo/q8Zt3f.ics', since: '2026-11-26T15:00:00Z', expires_on: null, readable: true, holds: true }

/** A person as the module's routes give it: picture or letter on a colour, never an address. */
const person = (id: number, name: string) => ({ id, name, picture: null, letter: name.slice(0, 1), hue: 0, color: '#4a6491' })

/** The module's answer for the dialog (`GET /api/sharing/calendar/<id>`). */
function moduleSharing(change: Record<string, unknown> = {}) {
  return {
    thing: { kind: 'calendar', id: 1, name: 'Familie' },
    levels: ['read', 'edit'],
    default_level: 'read',
    owner: person(1, 'Tester'),
    people: [] as { person: ReturnType<typeof person>; level: string; since: string | null }[],
    me: { id: 1, level: 'owner', operator: true },
    guest: { offered: true, allowed: true, link: null as typeof LINK | null },
    ...change,
  }
}

describe('TIME-19 "Teilen …" opens the dialog of the module teilen', () => {
  function app(first = moduleSharing()) {
    let state = first
    serve(
      signedIn(tester, (method, path, body) => {
        if (path === '/api/calendars') return ok(calendarList([calendar(1, 'Familie'), calendar(2, 'Arbeit', { origin: { id: 4, kind: 'icloud', label: 'x', state: 'ok', synced_at: null } })]))
        if (path.startsWith('/api/sharing/people')) return ok({ people: [person(2, 'Anna'), person(3, 'Ben')] })
        const one = path.match(/^\/api\/sharing\/calendar\/(\d+)\/people\/(\d+)$/)
        if (one && method === 'PUT') {
          const id = Number(one[2])
          state = { ...state, people: [...state.people.filter((row) => row.person.id !== id), { person: person(id, id === 2 ? 'Anna' : 'Ben'), level: (body as { level: string }).level, since: null }] }
          return ok(state)
        }
        if (path.endsWith('/guest-link') && method === 'PUT') return ok((state = { ...state, guest: { ...state.guest, link: LINK } }))
        if (path.startsWith('/api/sharing/calendar/')) return ok(state)
        return undefined
      }),
    )
  }

  async function openFor(name: string) {
    await render(<AuthProvider><App /></AuthProvider>, '/')
    const button = [...box.querySelectorAll<HTMLButtonElement>('button[aria-haspopup="menu"]')].find((each) => each.getAttribute('aria-label')?.includes(name))!
    await click(button)
    await click([...document.querySelectorAll('[data-testid="calendar-menu"] [role="menuitem"]')].find((item) => item.textContent === 'Teilen …'))
    await settle()
  }

  it('TIME-19 AC-1 AC-9 shows every account as a picture with its name, shares a tapped one and lists the owner on top', async () => {
    app()
    await openFor('Familie')
    const dialog = document.querySelector('[data-testid="share-dialog"]')!
    expect(dialog.textContent).toContain('„Familie“ teilen')
    expect([...dialog.querySelectorAll('[data-testid="share-person"] [data-part="name"]')].map((item) => item.textContent?.trim())).toEqual(['Anna', 'Ben'])
    expect(dialog.querySelector('[data-testid="share-owner"]')?.textContent).toContain('Eigentümer')
    expect(dialog.textContent).toContain('Neue Personen lädt der Betreiber unter Einstellungen › Server › Konten ein.')
    expect(dialog.querySelector('[data-testid="share-invite-link"]')?.getAttribute('href')).toBe('/settings/accounts')
    await click([...dialog.querySelectorAll<HTMLButtonElement>('[data-testid="share-person"]')].find((item) => item.textContent?.includes('Anna')))
    const put = calls.find((call) => call.method === 'PUT')
    expect(put?.path).toBe('/api/sharing/calendar/1/people/2')
    expect(put?.body).toEqual({ level: 'read' })
    expect([...dialog.querySelectorAll('[data-testid="share-row"]')].map((row) => row.textContent)).toEqual([expect.stringContaining('Anna')])
    expect(calls.some((call) => call.path.startsWith('/api/calendars/1/sharing') || call.path.startsWith('/api/shares/people'))).toBe(false)
  })

  it('TIME-19 AC-5 makes the guest link with the page and the subscription to copy', async () => {
    app()
    await openFor('Familie')
    await click(document.querySelector('[data-testid="share-guest-make"]'))
    expect((document.querySelector('[data-testid="share-guest-url"] input') as HTMLInputElement).value).toBe(LINK.url)
    expect((document.querySelector('[data-testid="share-guest-feed"] input') as HTMLInputElement).value).toBe(LINK.feed)
  })

  it('TIME-19 AC-2 AC-12 a calendar from iCloud offers "busy only" or whole, and no guest link', async () => {
    app(moduleSharing({ thing: { kind: 'calendar', id: 2, name: 'Arbeit' }, levels: ['busy', 'read'], guest: { offered: false, allowed: true, link: null } }))
    await openFor('Arbeit')
    const levels = [...document.querySelectorAll('[data-testid="share-level"] [role="radio"]')].map((item) => item.textContent)
    expect(levels).toEqual(['Nur frei/belegt', 'Lesen'])
    expect(document.querySelector('[data-testid="share-guest"]')).toBeNull()
  })
})

describe('TIME-19 the calendar menu and the list', () => {
  function app(calendars: CalendarEntry[]) {
    serve(
      signedIn(tester, (_method, path) => {
        if (path === '/api/calendars') return ok(calendarList(calendars))
        return undefined
      }),
    )
  }

  it('TIME-19 AC-8 AC-15 "Teilen …" stands only at calendars the member owns, never at ones shared with it', async () => {
    app([
      calendar(1, 'Familie'),
      calendar(2, 'Arbeit', { origin: { id: 4, kind: 'icloud', label: 'x', state: 'ok', synced_at: null } }),
      calendar(3, 'Ferien', { group: 'subscriptions', origin: { id: 5, kind: 'subscription', label: 'x', state: 'ok', synced_at: null } }),
      calendar(4, 'Garten', { group: 'shared', right: 'edit', owner: 'Anna' }),
    ])
    await render(<AuthProvider><App /></AuthProvider>, '/')
    const answers: Record<string, string[]> = {}
    for (const name of ['Familie', 'Arbeit', 'Ferien', 'Garten']) {
      const button = [...box.querySelectorAll<HTMLButtonElement>('button[aria-haspopup="menu"]')].find((each) => each.getAttribute('aria-label')?.includes(name))!
      await click(button)
      answers[name] = [...document.querySelectorAll('[data-testid="calendar-menu"] [role="menuitem"]')].map((item) => item.textContent ?? '')
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
      await settle()
    }
    expect(answers.Familie).toContain('Teilen …')
    expect(answers.Arbeit).toContain('Teilen …')
    expect(answers.Ferien).not.toContain('Teilen …')
    expect(answers.Garten).not.toContain('Teilen …')
    for (const name of ['Familie', 'Arbeit', 'Ferien', 'Garten']) expect(answers[name]).toContain('Einstellungen und Mitteilungen')
  })

  it('TIME-19 AC-1 a calendar shared with the member shows its owner', async () => {
    app([calendar(4, 'Garten', { group: 'shared', right: 'read', owner: 'Anna' })])
    await render(<AuthProvider><App /></AuthProvider>, '/')
    const row = [...box.querySelectorAll('[data-testid="calendar-toggle"]')].find((item) => item.textContent?.includes('Garten'))!
    expect(row.textContent).toBe('GartenAnna')
    expect(box.querySelector('[data-testid="calendar-group-shared"]')).not.toBeNull()
  })
})

describe('TIME-19 "Freigaben" under Settings', () => {
  function area(overview: SharesOverview) {
    let state = overview
    serve((method, path) => {
      if (path === '/api/shares') return ok(state)
      if (method === 'DELETE' && path.startsWith('/api/shares/notices/')) {
        state = { ...state, notices: [] }
        return ok({})
      }
      if (method === 'POST' && path.endsWith('/leave')) {
        state = { ...state, with_me: [] }
        return ok({})
      }
      if (method === 'DELETE') {
        state = { ...state, mine: state.mine.filter((row) => row.kind !== 'person') }
        return ok(sharing())
      }
      return undefined
    })
  }

  const full: SharesOverview = {
    mine: [
      { kind: 'person', calendar: { id: 5, name: 'Familie', color: 'green', kind: 'own' }, person: anna, right: 'edit', since: '2026-11-20T10:00:00Z' },
      { kind: 'link', calendar: { id: 5, name: 'Familie', color: 'green', kind: 'own' }, since: '2026-11-21T10:00:00Z', until: null, active: true },
      { kind: 'person', calendar: { id: 9, name: 'Arbeit', color: 'blue', kind: 'icloud' }, person: ben, right: 'busy', since: '2026-11-22T10:00:00Z' },
    ],
    with_me: [
      { calendar: { id: 12, name: 'Garten', color: 'teal', kind: 'own' }, owner: 'Anna', right: 'read' },
      { calendar: { id: 13, name: 'Annas Arbeit', color: 'blue', kind: 'icloud' }, owner: 'Anna', right: 'read' },
    ],
    notices: [{ id: 3, calendar: 'Verein', owner: 'Ben', color: 'red', at: '2026-11-25T10:00:00Z' }],
  }

  it('TIME-19 EC-6 without anything shared it says where sharing starts', async () => {
    area({ mine: [], with_me: [], notices: [] })
    await render(<SharesArea />)
    expect(box.querySelector('[data-testid="shares-empty"]')!.textContent).toBe(
      'Du teilst nichts, und niemand teilt etwas mit dir. Teilen geht über „Teilen …“ im Menü eines Kalenders.',
    )
  })

  it('TIME-19 AC-6 lists what is shared, with whom, right, since and until, and what is shared with the member', async () => {
    area(full)
    await render(<SharesArea />)
    const mine = [...box.querySelectorAll('[data-testid="shares-mine-row"]')].map((row) => row.textContent)
    expect(mine[0]).toContain('Familie')
    expect(mine[0]).toContain('Anna · bearbeiten')
    expect(mine[0]).toContain('seit 20.11.2026')
    expect(mine[1]).toContain('Link für Gäste')
    // The lists in the words of the module teilen (0.1.3, decision 10).
    expect(box.querySelector('[data-card="shares-mine"]')!.textContent).toContain('Was du teilst')
    expect(box.querySelector('[data-card="shares-with-me"]')!.textContent).toContain('Mit mir geteilt')
    expect(box.textContent).not.toContain('Mit dir geteilt')
    expect(mine[1]).toContain('bis zum Widerruf')
    expect(mine[2]).toContain('Arbeit (iCloud)')
    expect(mine[2]).toContain('Ben · nur belegt')
    const withMe = box.querySelector('[data-testid="shares-with-me-row"]')!.textContent
    expect(withMe).toContain('Garten')
    expect(withMe).toContain('von Anna · lesen')
    // A calendar from iCloud shared whole says so, not "lesen" (AC-2).
    expect(box.querySelectorAll('[data-testid="shares-with-me-row"]')[1].textContent).toContain('von Anna · ganz zeigen')
    // Taking back asks first.
    await click(box.querySelector('[data-testid="shares-take-back"]'))
    expect(dialogName()).toBe('Freigabe für Anna zurücknehmen?')
    expect(calls.some((call) => call.method === 'DELETE')).toBe(false)
    await click(byText('Zurücknehmen', document.querySelector('[role="dialog"]')!))
    expect(calls.some((call) => call.method === 'DELETE' && call.path === '/api/calendars/5/sharing/2')).toBe(true)
  })

  it('TIME-19 AC-4 leaving asks first and then the calendar goes from the list', async () => {
    area(full)
    await render(<SharesArea />)
    await click(box.querySelector('[data-testid="shares-leave"]'))
    expect(document.querySelector('[role="dialog"]')!.textContent).toContain('Anna kann ihn wieder mit dir teilen.')
    await click(byText('Verlassen', document.querySelector('[role="dialog"]')!))
    expect(calls.some((call) => call.method === 'POST' && call.path === '/api/calendars/12/leave')).toBe(true)
    expect(box.querySelector('[data-testid="shares-with-me-row"]')).toBeNull()
  })

  it('TIME-19 AC-14 a calendar that went says so with "Ausblenden"', async () => {
    area(full)
    await render(<SharesArea />)
    const notice = box.querySelector('[data-testid="shares-notice"]')!
    expect(notice.textContent).toContain('„Verein“ ist nicht mehr da: Ben hat das Teilen beendet.')
    await click(notice.querySelector('[data-testid="shares-hide"]'))
    expect(calls.some((call) => call.method === 'DELETE' && call.path === '/api/shares/notices/3')).toBe(true)
    expect(box.querySelector('[data-testid="shares-notice"]')).toBeNull()
  })
})

describe('TIME-19 the guest page', () => {
  const page = (change: Partial<Page> = {}): Page => ({
    calendar: { name: 'Familie', color: 'green' },
    owner: 'Carla',
    events: [
      { all_day: false, start: '2026-11-27T17:00:00Z', end: '2026-11-27T18:00:00Z', title: 'Elternabend', location: 'Schule' },
      { all_day: true, start: '2026-11-28', end: '2026-11-28', title: 'Flohmarkt', location: '' },
    ],
    more: false,
    next: 2,
    feed: 'https://kalender.example.com/abo/q8Zt3f.ics',
    ...change,
  })

  async function guest(answer: (offset: number) => Page | null) {
    serve((_method, path) => {
      if (!path.startsWith('/api/guest/')) return undefined
      const offset = Number(new URL(path, 'http://x').searchParams.get('offset') ?? 0)
      const found = answer(offset)
      return found ? ok(found) : { status: 404, body: { detail: { code: 'link_invalid' } } }
    })
    document.documentElement.removeAttribute('data-theme')
    await render(
      <Routes>
        <Route path="abo/:token" element={<GuestPage />} />
      </Routes>,
      '/abo/q8Zt3f',
    )
  }

  it('TIME-19 AC-13 is light and shows name, owner, subscribe, copy, the sentence, the coming events by day and "Erstellt mit nextime"', async () => {
    await guest(() => page())
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
    expect(box.querySelector('[data-testid="guest-name"]')!.textContent).toBe('Familie')
    expect(box.querySelector('[data-testid="guest-owner"]')!.textContent).toBe('Geteilt von Carla · nur lesen')
    expect(box.querySelector<HTMLAnchorElement>('[data-testid="guest-subscribe"]')!.getAttribute('href')).toBe('webcal://kalender.example.com/abo/q8Zt3f.ics')
    expect(box.querySelector('[data-testid="guest-subscribe"]')!.textContent).toBe('In meinem Kalender abonnieren')
    expect(box.querySelector('[data-testid="guest-copy"]')!.textContent).toBe('Adresse kopieren')
    expect(box.textContent).toContain('Abonniert bleibt der Kalender auf deinem Gerät aktuell, bis Carla den Link zurücknimmt.')
    const rows = [...box.querySelectorAll('[data-testid="guest-event"]')].map((row) => row.textContent)
    expect(rows[0]).toContain('Elternabend')
    expect(rows[0]).toContain('Schule')
    expect(rows[1]).toContain('ganzt.')
    expect(rows[1]).toContain('Flohmarkt')
    expect(box.textContent).toContain('Erstellt mit nextime')
  })

  it('TIME-19 AC-17 shows more on request', async () => {
    const second = page({ events: [{ all_day: false, start: '2026-12-05T09:00:00Z', end: '2026-12-05T10:00:00Z', title: 'Adventsmarkt', location: '' }], more: false, next: 3 })
    await guest((offset) => (offset === 0 ? page({ more: true }) : second))
    await click(box.querySelector('[data-testid="guest-more"]'))
    expect(calls.some((call) => call.path.includes('offset=2'))).toBe(true)
    expect([...box.querySelectorAll('[data-testid="guest-event"]')]).toHaveLength(3)
    expect(box.querySelector('[data-testid="guest-more"]')).toBeNull()
  })

  it('TIME-19 EC-7 a calendar without coming events says so and can still be subscribed', async () => {
    await guest(() => page({ events: [] }))
    expect(box.querySelector('[data-testid="guest-none"]')!.textContent).toBe('Keine kommenden Termine. Abonnieren geht trotzdem.')
    expect(box.querySelector('[data-testid="guest-subscribe"]')).not.toBeNull()
  })

  it('TIME-19 EC-1 a link that no longer holds says only that, without a name', async () => {
    await guest(() => null)
    expect(box.querySelector('[data-testid="guest-gone"]')!.textContent).toBe('Dieser Link gilt nicht mehr.')
    expect(box.querySelector('[data-testid="guest-name"]')).toBeNull()
  })

  it('TIME-19 EC-10 code in the name, title or place stays text', async () => {
    await guest(() => page({ calendar: { name: '<img src=x onerror=alert(1)>', color: 'green' }, events: [{ all_day: false, start: '2026-11-27T17:00:00Z', end: '2026-11-27T18:00:00Z', title: '<script>x</script>', location: '<b>Ort</b>' }] }))
    expect(box.querySelector('img')).toBeNull()
    expect(box.querySelector('b')).toBeNull()
    expect(box.querySelector('[data-testid="guest-name"]')!.textContent).toBe('<img src=x onerror=alert(1)>')
    expect(box.querySelector('[data-testid="guest-event"]')!.textContent).toContain('<script>x</script>')
  })

  it('TIME-19 EC-23 in English for an English browser', async () => {
    await i18n.changeLanguage('en')
    await guest(() => page())
    expect(box.querySelector('[data-testid="guest-owner"]')!.textContent).toBe('Shared by Carla · read only')
    expect(box.querySelector('[data-testid="guest-subscribe"]')!.textContent).toBe('Subscribe in my calendar')
    expect(box.textContent).toContain('all day')
  })
})

/** The name of the open dialog: the kit's dialog is named by its heading (`aria-labelledby`). */
function dialogName(): string | null | undefined {
  const dialog = document.querySelector('[role="dialog"]')
  const by = dialog?.getAttribute('aria-labelledby')
  return by ? document.getElementById(by)?.textContent : dialog?.getAttribute('aria-label')
}
