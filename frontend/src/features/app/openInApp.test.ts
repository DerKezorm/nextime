import { describe, expect, it } from 'vitest'

import { offersApp, openInAppLink } from './openInApp'

describe('TIMEIOS-29 "In der App öffnen" (contract 0.9, links)', () => {
  it('names the server, the day, the event and an occurrence of a series', () => {
    expect(openInAppLink('https://kalender.example.com', { id: 41, start: '2026-12-03T19:00', occurrence: null })).toBe(
      'nextime://open?server=https%3A%2F%2Fkalender.example.com&day=2026-12-03&event=41',
    )
    expect(openInAppLink('https://kalender.example.com', { id: 7, start: '2026-12-10', occurrence: '20261210' })).toBe(
      'nextime://open?server=https%3A%2F%2Fkalender.example.com&day=2026-12-10&event=7&occurrence=20261210',
    )
  })

  it('is offered on an iPhone and an iPad only, never on a Mac or elsewhere', () => {
    expect(offersApp('Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X)', 5)).toBe(true)
    expect(offersApp('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Safari', 5)).toBe(true)
    expect(offersApp('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Safari', 0)).toBe(false)
    expect(offersApp('Mozilla/5.0 (Linux; Android 15) Chrome', 5)).toBe(false)
    expect(offersApp('Mozilla/5.0 (Windows NT 10.0; Win64; x64)', 0)).toBe(false)
  })
})
