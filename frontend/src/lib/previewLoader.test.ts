import { describe, expect, it, vi } from 'vitest'
import type { HlsConfig, LoaderCallbacks, LoaderContext } from 'hls.js'
import { DeliveryRouter, refusesBrowser, routedLoader } from './previewLoader'

const TEMPLATE = '/api/proxy?u={url}&session=s1'
const http = new URL('http://streamlens.test/streamlens/')
const https = new URL('https://streamlens.test/streamlens/')
const proxyOf = (url: string) => `/api/proxy?u=${encodeURIComponent(url)}&session=s1`

describe('DeliveryRouter', () => {
  it('sends a request straight to the CDN unless its host refused the browser', () => {
    const router = new DeliveryRouter('direct-first', TEMPLATE, ['ads.example'], () => {}, http)
    const direct = router.route('https://cdn.example/live/master.m3u8?token=a')
    expect(direct).toMatchObject({ url: 'https://cdn.example/live/master.m3u8?token=a', viaProxy: false })
    const proxied = router.route('https://ads.example/ad/seg1.ts')
    expect(proxied.viaProxy).toBe(true)
    expect(proxied.url.endsWith(proxyOf('https://ads.example/ad/seg1.ts'))).toBe(true)
  })

  it('tries a child of a proxied playlist directly when its own host allows it', () => {
    const router = new DeliveryRouter('direct-first', TEMPLATE, [], () => {}, http)
    const child = `${http.origin}/streamlens/api/proxy?u=${encodeURIComponent('https://cdn.example/s1.ts?t=x')}`
    expect(router.route(child)).toMatchObject({ url: 'https://cdn.example/s1.ts?t=x', viaProxy: false })
  })

  it('never loads http:// media on an https:// page directly', () => {
    const router = new DeliveryRouter('direct-first', TEMPLATE, [], () => {}, https)
    expect(router.route('http://cdn.example/master.m3u8').viaProxy).toBe(true)
  })

  it('proxy mode sends everything through StreamLens, direct-only nothing', () => {
    const proxy = new DeliveryRouter('proxy', TEMPLATE, [], () => {}, http)
    expect(proxy.route('https://cdn.example/a.m3u8').viaProxy).toBe(true)
    const only = new DeliveryRouter('direct-only', TEMPLATE, ['cdn.example'], () => {}, https)
    expect(only.route('https://cdn.example/a.m3u8').viaProxy).toBe(false)
    expect(only.route('http://cdn.example/a.m3u8').viaProxy).toBe(false)
    expect(only.fallsBack(0)).toBe(false)
  })

  it('falls back on a refusal of the browser, never on a missing file', () => {
    expect([0, 401, 403].every(refusesBrowser)).toBe(true)
    expect([404, 500, 502].some(refusesBrowser)).toBe(false)
  })
})

/* A stand-in for hls.js's own loader: answers from a script of status codes per URL. */
function scriptedLoader(answers: (url: string) => number, seen: string[]) {
  return class Scripted {
    context: LoaderContext | null = null
    stats = { loading: { start: 0, first: 0, end: 0 } } as never
    constructor(_config: HlsConfig) {}
    load(context: LoaderContext, _config: unknown, callbacks: LoaderCallbacks<LoaderContext>) {
      seen.push(context.url)
      const code = answers(context.url)
      if (code === 200) {
        callbacks.onSuccess({ url: context.url, data: 'ok' }, this.stats, context, null)
      } else {
        callbacks.onError({ code, text: 'refused' }, context, null, this.stats)
      }
    }
    abort() {}
    destroy() {}
  }
}

function load(Loader: ReturnType<typeof routedLoader>, url: string) {
  const context = { url, responseType: 'text' } as LoaderContext
  const onSuccess = vi.fn()
  const onError = vi.fn()
  new Loader({} as HlsConfig).load(context, {} as never, {
    onSuccess,
    onError,
    onTimeout: vi.fn(),
  })
  return { context, onSuccess, onError }
}

describe('routedLoader', () => {
  it('retries a refused host through the proxy, says so once, and keeps it there', () => {
    const seen: string[] = []
    const fallbacks: string[] = []
    const router = new DeliveryRouter('direct-first', TEMPLATE, [], (host) => fallbacks.push(host), http)
    // The CDN refuses the browser (status 0: no CORS header); the proxy answers.
    const Base = scriptedLoader((url) => (url.includes('/api/proxy') ? 200 : 0), seen)
    const Loader = routedLoader(Base, router)

    const first = load(Loader, 'https://ads.example/ad/seg1.ts')
    expect(seen).toEqual(['https://ads.example/ad/seg1.ts', expect.stringContaining(proxyOf('https://ads.example/ad/seg1.ts'))])
    // hls.js gets its own context back, and the response names the URL actually loaded.
    expect(first.onSuccess).toHaveBeenCalledTimes(1)
    expect(first.onSuccess.mock.calls[0][2]).toBe(first.context)
    expect(first.onError).not.toHaveBeenCalled()
    expect(fallbacks).toEqual(['ads.example'])

    seen.length = 0
    load(Loader, 'https://ads.example/ad/seg2.ts')
    expect(seen).toEqual([expect.stringContaining(proxyOf('https://ads.example/ad/seg2.ts'))])
    expect(fallbacks).toEqual(['ads.example'])
  })

  it('leaves a missing file as the stream answered it', () => {
    const seen: string[] = []
    const router = new DeliveryRouter('direct-first', TEMPLATE, [], () => {}, http)
    const Loader = routedLoader(scriptedLoader(() => 404, seen), router)
    const result = load(Loader, 'https://cdn.example/missing.ts')
    expect(seen).toEqual(['https://cdn.example/missing.ts'])
    expect(result.onError.mock.calls[0][0]).toEqual({ code: 404, text: 'refused' })
  })

  it('direct-only reports the refusal and never touches the proxy', () => {
    const seen: string[] = []
    const router = new DeliveryRouter('direct-only', TEMPLATE, [], () => {}, http)
    const Loader = routedLoader(scriptedLoader(() => 0, seen), router)
    const result = load(Loader, 'https://cdn.example/master.m3u8')
    expect(seen).toEqual(['https://cdn.example/master.m3u8'])
    expect(result.onError).toHaveBeenCalledTimes(1)
    expect(seen.some((url) => url.includes('/api/proxy'))).toBe(false)
  })
})
