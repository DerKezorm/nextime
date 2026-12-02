/** TIME-4 custom colour (decided while testing, 2026-11-23, as nexnotes' "Symbol und Farbe"; since ui 1.6.0 the kit's
 * `ColorField`): below the eleven tiles "Eigene Farbe" with the system's picker and a field `#rrggbb`; the chosen own
 * color stands as a tile of its own with the check, none of the eleven has it; a wrong value says so and keeps the
 * color; there is no "Ohne Farbe". The eleven show the shades of the look shown. An own color is drawn lifted in the
 * dark look and its text darker or lighter, so it reads on its tint. */
import { act } from 'react'
import { createRoot } from 'react-dom/client'

import App from './App'
import { calendar, calendarList } from './calendarFakes'
import { colorVar, PALETTE, Swatch, textColorVar } from './features/calendars/Swatch'
import { CALENDAR_COLORS } from './features/calendars/api'
import type { CalendarList } from './features/calendars/api'
import i18n from './i18n'
import { AuthProvider } from './state/auth'
import { box, calls, click, me, ok, render, serve, signedIn, start, stop, type } from './testing'

const fsName = 'node:fs'
const { readFileSync } = (await import(/* @vite-ignore */ fsName)) as { readFileSync: (file: string, encoding: string) => string }

const anna = me({ display: { week_start: 1, week_numbers: true, clock: 'auto', time_zone: 'Europe/Berlin', home_zone: 'Europe/Berlin' } })

beforeEach(async () => {
  start()
  await i18n.changeLanguage('de')
  // The kit speaks the page's language (`speak` sets it in the app).
  document.documentElement.lang = 'de'
})
afterEach(() => {
  stop()
  vi.restoreAllMocks()
})

function server(list: CalendarList) {
  serve(signedIn(anna, (method, path) => (path === '/api/calendars' && method === 'POST' ? { status: 201, body: list } : path.startsWith('/api/calendars') ? ok(list) : undefined)))
}

async function openDialog(): Promise<HTMLElement> {
  await render(
    <AuthProvider>
      <App />
    </AuthProvider>,
    '/',
  )
  await click(box.querySelector('[data-testid="add-calendar"]'))
  await click(document.querySelector('[data-testid="way-own"]'))
  return document.querySelector<HTMLElement>('[data-testid="calendar-dialog"]')!
}

const tile = (dialog: HTMLElement, color: string) => dialog.querySelector(`[data-testid="calendar-color"] [role="radio"][data-color="${color}"]`)
const chosen = (dialog: HTMLElement) => [...dialog.querySelectorAll('[data-testid="calendar-color"] [role="radio"][aria-checked="true"]')].map((node) => node.getAttribute('data-color'))
const enter = async (field: HTMLElement) => act(async () => void field.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })))

describe('TIME-4 custom colour', () => {
  it('TIME-4 custom colour the field takes #rrggbb: the own tile carries the check, none of the eleven, and it is sent', async () => {
    server(calendarList([calendar(1, 'Persönlich')]))
    const dialog = await openDialog()
    expect(dialog.textContent).toContain('Eigene Farbe')
    expect(dialog.textContent).not.toContain('Ohne Farbe')
    const hex = dialog.querySelector<HTMLInputElement>('[data-testid="color-hex"]')!
    expect(hex.placeholder).toBe('#rrggbb')
    type(hex, '#1E3A8A')
    await enter(hex)
    // The own color is a tile of its own, chosen with the check; none of the eleven is.
    expect(chosen(dialog)).toEqual(['#1e3a8a'])
    expect(tile(dialog, '#1e3a8a')!.querySelector('[data-testid="color-chosen"]')).not.toBeNull()
    expect(CALENDAR_COLORS.every((color) => tile(dialog, color)?.getAttribute('aria-checked') === 'false')).toBe(true)
    expect(dialog.querySelector<HTMLInputElement>('[data-testid="color-picker"]')!.value).toBe('#1e3a8a')
    type(dialog.querySelector<HTMLInputElement>('[data-testid="calendar-name-field"]')!, 'Garten')
    await click(dialog.querySelector('[data-testid="calendar-save"]'))
    const sent = calls.find((call) => call.method === 'POST' && call.path === '/api/calendars')
    expect(sent?.body).toMatchObject({ name: 'Garten', color: '#1e3a8a' })
  })

  it('TIME-4 custom colour a wrong value says so and keeps the color; a tile of the eleven ends the own color', async () => {
    server(calendarList([calendar(1, 'Persönlich')]))
    const dialog = await openDialog()
    const hex = dialog.querySelector<HTMLInputElement>('[data-testid="color-hex"]')!
    type(hex, '#12345')
    await enter(hex)
    expect(dialog.querySelector('[data-testid="calendar-color"] [role="alert"]')!.textContent).toBe('Gib die Farbe als #rrggbb an: # und sechs Zeichen aus 0–9 und a–f.')
    expect(hex.getAttribute('aria-invalid')).toBe('true')
    expect(chosen(dialog)).toEqual(['slate'])
    type(hex, 'a1b2c3')
    await enter(hex)
    expect(chosen(dialog)).toEqual(['#a1b2c3'])
    await click(tile(dialog, 'teal'))
    expect(chosen(dialog)).toEqual(['teal'])
    expect(hex.value).toBe('')
    // The own color used stays as a tile to take again (on this device, for this account).
    expect(tile(dialog, '#a1b2c3')).not.toBeNull()
  })

  it('TIME-4 custom colour the system picker chooses when it closes', async () => {
    server(calendarList([calendar(1, 'Persönlich')]))
    const dialog = await openDialog()
    const picker = dialog.querySelector<HTMLInputElement>('[data-testid="color-picker"]')!
    expect(picker.type).toBe('color')
    await act(async () => {
      picker.value = '#ff8800'
      picker.dispatchEvent(new Event('change', { bubbles: false }))
    })
    expect(chosen(dialog)).toEqual(['#ff8800'])
    expect(dialog.querySelector<HTMLInputElement>('[data-testid="color-hex"]')!.value).toBe('#ff8800')
  })

  it('TIME-4 custom colour is drawn lifted in the dark look, its text readable in both, everywhere the calendar color goes', () => {
    expect(colorVar('#1e3a8a')).toBe('oklch(from #1e3a8a clamp(var(--own-min), l, var(--own-max)) c h)')
    expect(textColorVar('#1e3a8a')).toBe('oklch(from #1e3a8a clamp(var(--own-text-min), l, var(--own-text-max)) c h)')
    // The eleven stay the design system's.
    expect(colorVar('teal')).toBe('var(--color-cal-teal)')
    expect(textColorVar('teal')).toBe('var(--color-calt-teal)')
    // Strict in the browser too: neither an unknown name nor a loose hex reaches a style (review, 2026-11-23).
    expect(colorVar('red);background:url(x')).toBe('var(--color-cal-gray)')
    expect(colorVar('#12345')).toBe('var(--color-cal-gray)')
    expect(textColorVar('#ABCDEF')).toBe('var(--color-calt-gray)')
    const css = readFileSync('src/styles/index.css', 'utf-8')
    const dark = css.slice(css.indexOf(':root {'), css.indexOf('}', css.indexOf(':root {')))
    // Dark: marks as light as the eleven's dark shades, text light; light: marks mid, text dark.
    expect(dark).toContain('--own-min: 0.7;')
    expect(dark).toContain('--own-text-min: 0.84;')
    const lightStart = css.indexOf(":root[data-theme='light'] {")
    const light = css.slice(lightStart, css.indexOf('}', lightStart))
    expect(light).toContain('--own-max: 0.62;')
    expect(light).toContain('--own-text-max: 0.4;')
    const host = document.createElement('div')
    document.body.append(host)
    act(() => createRoot(host).render(<Swatch color="#1e3a8a" />))
    expect(host.querySelector('[data-color]')!.getAttribute('data-color')).toBe('#1e3a8a')
    host.remove()
  })
})

describe('TIME-4 custom colour from the kit (ui 1.6.0)', () => {
  it('TIME-4 custom colour the eleven are drawn in the shades of the look shown, as the design system has them', async () => {
    const css = readFileSync('src/styles/index.css', 'utf-8')
    const shades = (from: number) => Object.fromEntries([...css.slice(from, css.indexOf('}', from)).matchAll(/--color-cal-(\w+): (#[0-9a-f]{6});/g)].map((found) => [found[1], found[2]]))
    expect(PALETTE.dark).toEqual(shades(css.indexOf('--color-cal-slate: ') - 200))
    expect(PALETTE.light).toEqual(shades(css.indexOf(":root[data-theme='light'] {")))
    server(calendarList([calendar(1, 'Persönlich')]))
    document.documentElement.setAttribute('data-theme', 'dark')
    const dialog = await openDialog()
    expect((tile(dialog, 'slate') as HTMLElement).style.background).toBe('rgb(159, 180, 216)')
    await act(async () => document.documentElement.setAttribute('data-theme', 'light'))
    expect((tile(dialog, 'slate') as HTMLElement).style.background).toBe('rgb(74, 100, 145)')
    expect(tile(dialog, 'slate')!.getAttribute('aria-label')).toBe('Schiefer')
    document.documentElement.removeAttribute('data-theme')
  })
})

describe('TIME-4 custom colour after the review', () => {
  it('TIME-4 custom colour a wrong value keeps "Anlegen" from saving the old color', async () => {
    server(calendarList([calendar(1, 'Persönlich')]))
    const dialog = await openDialog()
    type(dialog.querySelector<HTMLInputElement>('[data-testid="calendar-name-field"]')!, 'Garten')
    const hex = dialog.querySelector<HTMLInputElement>('[data-testid="color-hex"]')!
    type(hex, '#12345')
    await enter(hex)
    await click(dialog.querySelector('[data-testid="calendar-save"]'))
    expect(calls.some((call) => call.method === 'POST' && call.path === '/api/calendars')).toBe(false)
    type(hex, '#123456')
    await enter(hex)
    await click(dialog.querySelector('[data-testid="calendar-save"]'))
    expect(calls.find((call) => call.method === 'POST' && call.path === '/api/calendars')?.body).toMatchObject({ color: '#123456' })
  })
})
