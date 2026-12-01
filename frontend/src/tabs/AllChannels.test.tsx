import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { catalogueQuery } from '../api/client'
import { DrmBadge } from './AllChannels'

describe('the DRM column', () => {
  it('says Yes with the system for a protected channel', () => {
    const html = renderToStaticMarkup(<DrmBadge channel={{ drm: true, drm_system: 'widevine' }} />)
    expect(html).toContain('Yes')
    expect(html).toContain('widevine')
  })

  it('says No for a clear channel', () => {
    expect(renderToStaticMarkup(<DrmBadge channel={{ drm: false, drm_system: '' }} />)).toContain(
      'No',
    )
  })

  it('says the catalogue does not report it when it does not', () => {
    const html = renderToStaticMarkup(<DrmBadge channel={{ drm: null, drm_system: '' }} />)
    expect(html).toContain('does not report DRM')
    expect(html).not.toContain('Yes')
  })
})

describe('the catalogue query', () => {
  it('sends a search and the DRM filter for the server to apply across every page', () => {
    const query = new URLSearchParams(
      catalogueQuery({ country: 'US', env: 'PRD', page: 1, q: ' US1700 ', drm: 'yes' }),
    )
    expect(query.get('q')).toBe('US1700')
    expect(query.get('drm')).toBe('yes')
    expect(query.get('refresh')).toBeNull()
  })

  it('leaves out what is not asked for, and asks for a fresh read only from Search', () => {
    const plain = new URLSearchParams(catalogueQuery({ country: 'AT', env: 'PRD', page: 2 }))
    expect([...plain.keys()].sort()).toEqual(['country', 'env', 'page'])
    const fresh = catalogueQuery({ country: 'AT', env: 'PRD', page: 1, drm: 'all', refresh: true })
    expect(new URLSearchParams(fresh).get('refresh')).toBe('true')
    expect(new URLSearchParams(fresh).get('drm')).toBeNull()
  })
})
