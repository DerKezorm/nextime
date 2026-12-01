/**
 * "Teilen …" of a calendar (TIME-19) since the shared module teilen: the module's dialog (`vendor/nexteilen`), the same
 * in every nex app, on its routes under `/api/sharing` with nextime's client. The calendar lists hear of every change
 * (`announce`), as before. Which levels a calendar offers (own: read or edit; from iCloud, Google, CalDAV: busy only or
 * whole) and whether it may have a guest link the server says.
 */
import { useTranslation } from 'react-i18next'

import { api } from '../../api/client'
import { NexuiLanguage } from '../../vendor/nexui'
import { ShareDialog } from '../../vendor/nexteilen/ShareDialog'
import type { ShareRequest } from '../../vendor/nexteilen/teilen'
import { announce } from '../calendars/store'

/** nextime's client in the form the module asks for (its `ApiError` carries the module's code). */
const shareRequest: ShareRequest = (path, init) => api(path, init ?? {})

export function CalendarShareDialog({ calendarId, name, onClose }: { calendarId: number; name: string; onClose: () => void }) {
  // The module's words in the page's language (as the calendar list), not only in the one `<html lang>` names.
  const { i18n } = useTranslation()
  return (
    <NexuiLanguage language={i18n.language}>
      <ShareDialog kind="calendar" id={calendarId} name={name} request={shareRequest} accountsHref="/settings/accounts" onChange={() => announce()} onClose={onClose} />
    </NexuiLanguage>
  )
}
