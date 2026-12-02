/**
 * Symbols and colours of nextasks' spaces and lists, drawn as nextasks draws them (its `lib/look.ts`): the symbol from
 * the kit's catalogue (ui 1.6.0; the server hands lucide names on, whichever names nextasks stores), an unknown name as
 * `list`, its own list colours, an own colour `#rrggbb` held readable in both looks.
 */
import { ListChecks, type LucideIcon } from 'lucide-react'

import { symbolOf as kitSymbolOf } from '../../vendor/nexui'
import { colorVar } from '../calendars/Swatch'

/** nextasks' own list colours, by the names of its data model. */
const HEX: Record<string, string> = {
  red: '#d9534f',
  orange: '#dd7a2e',
  yellow: '#d39b12',
  green: '#4f9e3f',
  teal: '#22a08a',
  blue: '#3a84d0',
  indigo: '#5b68cc',
  purple: '#8a59c0',
  pink: '#d65a7c',
  brown: '#9a7550',
  gray: '#7a8890',
}

/** The symbol nextasks stores; without one, the symbol of tasks. */
export function symbolOf(name: string | null | undefined): LucideIcon {
  if (!name) return ListChecks
  return kitSymbolOf(name, 'list').Icon
}

/** The colour nextasks stores, as a CSS colour; `null` without one. */
export function colorOfTask(name: string | null | undefined): string | null {
  if (!name) return null
  if (/^#[0-9a-fA-F]{6}$/.test(name)) return colorVar(name)
  return HEX[name] ?? HEX.blue
}
