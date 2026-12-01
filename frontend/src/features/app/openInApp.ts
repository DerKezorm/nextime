/**
 * "In der App öffnen" in the event's panel (contract of the app 0.9, `links`; TIMEIOS-29): on an iPhone or iPad the
 * event opens in the nextime app through its own scheme, also for servers whose address the app was not built with
 * (Universal Links work only for those). The app opens it when this server is connected there and says so otherwise.
 */
import { deviceKind } from '../calendars/Devices'

/** `nextime://open?server=<origin>&day=<YYYY-MM-DD>&event=<id>[&occurrence=<original start>]`. */
export function openInAppLink(origin: string, event: { id: number; start: string; occurrence: string | null }): string {
  const query = new URLSearchParams({ server: origin, day: event.start.slice(0, 10), event: String(event.id) })
  if (event.occurrence) query.set('occurrence', event.occurrence)
  return `nextime://open?${query.toString()}`
}

/** Only where the app can be: an iPhone or iPad (an iPad says "Macintosh" with a touch screen). */
export function offersApp(agent: string = navigator.userAgent, touch: number = navigator.maxTouchPoints ?? 0): boolean {
  return deviceKind(agent, touch) === 'apple'
}
