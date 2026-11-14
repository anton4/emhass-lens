// Opening a Home Assistant entity from the App. Inside Home Assistant's Ingress frame the page shares its origin
// with the Home Assistant frontend around it, so it can ask that frontend to show an entity's more-info dialog over
// the App, and link to the entity's history. Opened on its own port there is no Home Assistant to jump to.

export interface HaHost {
  /** Home Assistant's origin, for links that leave the frame. */
  origin: string
  /** Shows the entity's more-info dialog; false when Home Assistant didn't take it. */
  moreInfo: (entityId: string) => boolean
}

/** The entity's page in Home Assistant's History, the last day of it. */
export function historyUrl(origin: string, entityId: string): string {
  return `${origin}/history?entity_id=${encodeURIComponent(entityId)}`
}

/** The Home Assistant frontend this page is framed in, or null: opened directly, or framed by something else. */
export function findHa(win: Window = window): HaHost | null {
  try {
    const parent = win.parent
    if (!parent || parent === win) return null
    // a cross-origin parent throws here
    const root = parent.document.querySelector('home-assistant')
    if (!root) return null
    return {
      origin: parent.location.origin,
      moreInfo: (entityId) => {
        try {
          return root.dispatchEvent(
            new CustomEvent('hass-more-info', { detail: { entityId }, bubbles: true, composed: true }),
          )
        } catch {
          return false
        }
      },
    }
  } catch {
    return null
  }
}
