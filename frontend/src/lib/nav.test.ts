import { describe, expect, it } from 'vitest'
import { currentPage, NAV_GROUPS, NAV_PAGES, onPage, pageForKey } from './nav'

describe('pageForKey', () => {
  it('maps the second key of a "g" shortcut to its page', () => {
    expect(pageForKey('r')?.to).toBe('/runs')
    expect(pageForKey('S')?.to).toBe('/settings')
    expect(pageForKey('x')).toBeUndefined()
  })

  it('gives every page a unique shortcut letter', () => {
    const keys = NAV_PAGES.flatMap((p) => (p.key ? [p.key] : []))
    expect(new Set(keys).size).toBe(keys.length)
  })
})

describe('the navigation groups', () => {
  it('give the phone five tabs: a page with an icon, or a group that opens a menu', () => {
    const tabs = NAV_GROUPS.flatMap((g) => (g.menu ? [g.label] : g.pages.filter((p) => p.icon).map((p) => p.label)))
    expect(tabs).toEqual(['Plan', 'Inputs', 'Control', 'Diagnose', 'Settings'])
    // every page is reachable from a tab
    for (const group of NAV_GROUPS) expect(group.menu || group.pages.every((p) => p.icon)).toBeTruthy()
  })

  it('know which page a path is on', () => {
    const plan = NAV_PAGES.find((p) => p.to === '/')!
    const runs = NAV_PAGES.find((p) => p.to === '/runs')!
    expect(onPage(plan, '/')).toBe(true)
    expect(onPage(plan, '/runs')).toBe(false)
    expect(onPage(runs, '/runs/1234')).toBe(true)
    const diagnose = NAV_GROUPS.find((g) => g.label === 'Diagnose')!
    expect(currentPage(diagnose, '/runs/1234')?.label).toBe('Runs')
    expect(currentPage(diagnose, '/inputs')).toBeUndefined()
  })
})
