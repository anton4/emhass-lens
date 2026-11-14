// The pages in their navigation groups. The top bar's tabs, the phone's tab bar, the command palette and the
// "g then a letter" shortcuts all read this one list.

import type { IconName } from '../components/Icon'

export interface NavPage {
  to: string
  label: string
  /** Second key after "g" that opens the page. */
  key?: string
  experimental?: boolean
  /** Its icon on the phone's tab bar, when it has a place of its own there. */
  icon?: IconName
}

export interface NavGroup {
  label: string
  pages: NavPage[]
  /** Its pages share one tab that opens a menu of them, with this icon on the phone's tab bar. */
  menu?: IconName
}

export const NAV_GROUPS: NavGroup[] = [
  {
    label: 'Operate',
    pages: [
      { to: '/', label: 'Plan', key: 'p', icon: 'navPlan' },
      { to: '/inputs', label: 'Inputs', key: 'i', icon: 'navInputs' },
    ],
  },
  {
    label: 'Control',
    menu: 'navControl',
    pages: [
      { to: '/inverter', label: 'Inverter', experimental: true },
      { to: '/charger', label: 'EV charger', experimental: true },
      { to: '/market', label: 'Market', experimental: true },
    ],
  },
  {
    label: 'Diagnose',
    menu: 'navDiagnose',
    pages: [
      { to: '/runs', label: 'Runs', key: 'r' },
      { to: '/logs', label: 'Logs', key: 'l' },
      { to: '/health', label: 'Health', key: 'h' },
    ],
  },
  {
    label: 'Configure',
    pages: [{ to: '/settings', label: 'Settings', key: 's', icon: 'navSettings' }],
  },
]

export const NAV_PAGES: NavPage[] = NAV_GROUPS.flatMap((g) => g.pages)

/** The page a "g" shortcut letter opens. */
export function pageForKey(key: string): NavPage | undefined {
  return NAV_PAGES.find((p) => p.key === key.toLowerCase())
}

/** Is `pathname` this page (or under it)? The Plan page is only "/" itself. */
export function onPage(page: NavPage, pathname: string): boolean {
  return page.to === '/' ? pathname === '/' : pathname === page.to || pathname.startsWith(`${page.to}/`)
}

/** The page of a group that `pathname` is on, if any. */
export function currentPage(group: NavGroup, pathname: string): NavPage | undefined {
  return group.pages.find((p) => onPage(p, pathname))
}
