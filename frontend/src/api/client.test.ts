import { afterEach, describe, expect, it, vi } from 'vitest'

// The client reads the base path once, at import, as the built bundle does.
async function clientUnder(base: string) {
  vi.resetModules()
  vi.stubEnv('BASE_URL', base)
  vi.stubEnv('VITE_API_BASE', '')
  vi.stubEnv('VITE_WS_BASE', '')
  return import('./client')
}

afterEach(() => {
  vi.unstubAllEnvs()
})

describe('paths under the base the app is served from', () => {
  it('re-roots the backend paths the page is handed on /streamlens', async () => {
    const { api, publicPath } = await clientUnder('/streamlens/')
    expect(api.url('/health')).toBe('/streamlens/api/health')
    expect(publicPath('/api/proxy?u=https%3A%2F%2Fcdn%2Fm.m3u8&session=s1')).toBe(
      '/streamlens/api/proxy?u=https%3A%2F%2Fcdn%2Fm.m3u8&session=s1',
    )
    expect(publicPath('/api/drm/license')).toBe('/streamlens/api/drm/license')
  })

  it('leaves an absolute licence URL, the direct mode, as it is', async () => {
    const { publicPath } = await clientUnder('/streamlens/')
    expect(publicPath('https://licence.example/widevine')).toBe('https://licence.example/widevine')
    expect(publicPath('')).toBe('')
  })

  it('opens WebSockets below the base, on the page origin', async () => {
    const { wsUrl } = await clientUnder('/streamlens/')
    expect(wsUrl('/ws/jobs/abc')).toBe(`ws://${window.location.host}/streamlens/ws/jobs/abc`)
  })

  it('keeps the root layout when the app is served at /', async () => {
    const { api, publicPath, wsUrl } = await clientUnder('/')
    expect(api.url('/health')).toBe('/api/health')
    expect(publicPath('/api/proxy?u=x')).toBe('/api/proxy?u=x')
    expect(wsUrl('/ws/realtime/r1')).toBe(`ws://${window.location.host}/ws/realtime/r1`)
  })
})

describe('a lapsed SMS login', () => {
  const login = 'https://sms.example.test/'

  it('names the sign-in page for a 401 that carries one', async () => {
    const { loginRedirect } = await clientUnder('/streamlens/')
    expect(loginRedirect(401, { detail: 'x', login_url: login })).toBe(login)
  })

  it('follows nothing else', async () => {
    const { loginRedirect } = await clientUnder('/streamlens/')
    expect(loginRedirect(403, { login_url: login })).toBeNull()
    expect(loginRedirect(503, { login_url: login })).toBeNull()
    expect(loginRedirect(401, { detail: 'x' })).toBeNull()
    expect(loginRedirect(401, 'text body')).toBeNull()
    expect(loginRedirect(401, { login_url: 'javascript:alert(1)' })).toBeNull()
  })

  it('sends the page there when an API call is refused', async () => {
    const { api } = await clientUnder('/streamlens/')
    const assign = vi.fn()
    vi.stubGlobal('location', { ...window.location, assign })
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(JSON.stringify({ detail: 'Sign in', login_url: login }), { status: 401 }),
      ),
    )
    await expect(api.get('/settings')).rejects.toThrow('Sign in')
    expect(assign).toHaveBeenCalledWith(login)
    vi.unstubAllGlobals()
  })
})

describe('a user without the StreamLens role', () => {
  const home = 'https://sms.example.test/portalOptions'
  const denied = { detail: 'Access Denied', access_denied: true, home_url: home }

  it('names the SMS home page for a 403 that says access is denied', async () => {
    const { accessDeniedHome } = await clientUnder('/streamlens/')
    expect(accessDeniedHome(403, denied)).toBe(home)
  })

  it('follows nothing else', async () => {
    const { accessDeniedHome } = await clientUnder('/streamlens/')
    expect(accessDeniedHome(403, { home_url: home })).toBeNull()
    expect(accessDeniedHome(401, denied)).toBeNull()
    expect(accessDeniedHome(403, { ...denied, home_url: 'javascript:alert(1)' })).toBeNull()
    expect(accessDeniedHome(403, 'text body')).toBeNull()
  })

  it('shows Access Denied, then sends the page to the SMS home page', async () => {
    vi.useFakeTimers()
    const { api, ACCESS_DENIED_REDIRECT_MS } = await clientUnder('/streamlens/')
    const assign = vi.fn()
    vi.stubGlobal('location', { ...window.location, assign })
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify(denied), { status: 403 })),
    )
    await expect(api.get('/settings')).rejects.toThrow('Access Denied')
    expect(document.getElementById('access-denied')?.textContent).toContain('Access Denied')
    expect(assign).not.toHaveBeenCalled()
    vi.advanceTimersByTime(ACCESS_DENIED_REDIRECT_MS)
    expect(assign).toHaveBeenCalledWith(home)
    document.getElementById('access-denied')?.remove()
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })
})

describe('download addresses', () => {
  // SMS's load balancer answers any path ending in .zip itself (503), so none may.
  it('carry no file extension', async () => {
    const { endpoints } = await clientUnder('/streamlens/')
    const urls = [
      endpoints.networkLogUrl('job-1'),
      endpoints.evidenceUrl('job-1'),
      endpoints.recordingUrl('job-1'),
      endpoints.escalationPackUrl('job-1', 'CDN'),
    ]
    for (const url of urls) {
      expect(url).toContain('/api/jobs/job-1/files/')
      expect(url.split('?')[0]).not.toMatch(/\.zip$/)
    }
  })
})
