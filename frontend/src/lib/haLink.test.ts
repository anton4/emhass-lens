import { describe, expect, it, vi } from 'vitest'
import { findHa, historyUrl } from './haLink'

describe('historyUrl', () => {
  it('links to the entity in Home Assistant’s History', () => {
    expect(historyUrl('https://ha.example', 'sensor.grid_w')).toBe('https://ha.example/history?entity_id=sensor.grid_w')
  })
})

describe('findHa', () => {
  it('finds nothing when the page is opened on its own or framed by another origin', () => {
    const alone = {} as Window
    ;(alone as { parent: Window }).parent = alone
    expect(findHa(alone)).toBeNull()
    const foreign = {
      parent: {
        get document(): Document {
          throw new Error('cross-origin')
        },
      },
    } as unknown as Window
    expect(findHa(foreign)).toBeNull()
    const other = { parent: { document: { querySelector: () => null } } } as unknown as Window
    expect(findHa(other)).toBeNull()
  })

  it('asks the Home Assistant frontend around it for the more-info dialog', () => {
    const dispatchEvent = vi.fn((_event: Event) => true)
    const framed = {
      parent: {
        document: { querySelector: (q: string) => (q === 'home-assistant' ? { dispatchEvent } : null) },
        location: { origin: 'https://ha.example' },
      },
    } as unknown as Window
    const ha = findHa(framed)
    expect(ha?.origin).toBe('https://ha.example')
    expect(ha?.moreInfo('sensor.grid_w')).toBe(true)
    const event = dispatchEvent.mock.calls[0]?.[0] as CustomEvent<{ entityId: string }>
    expect(event.type).toBe('hass-more-info')
    expect(event.detail).toEqual({ entityId: 'sensor.grid_w' })
    expect(event.bubbles && event.composed).toBe(true)
  })
})
