/**
 * Where each request of the Realtime preview goes: straight to the CDN, or through StreamLens.
 *
 * Every byte the preview loads through `/api/proxy` crosses the shared load balancer. The
 * analysis never did — the backend fetches the stream itself — so the preview plays straight
 * from the CDN wherever the browser may, and only a host that refuses the browser goes through
 * the proxy. The backend measured the master, the first rendition and the first segment at
 * session start (`app/preview.py`); a host that refused is routed through the proxy from the
 * first request, and any other host that refuses later — an ad server in the middle of a
 * break, a certificate the browser rejects — is switched over on its first refusal and stays
 * switched for the session. Each switch is reported, so the run says which hosts went through
 * StreamLens and why.
 *
 * Every player event and chart is unaffected: hls.js produces them in the browser wherever the
 * bytes came from.
 */

import type { HlsConfig, Loader, LoaderCallbacks, LoaderConfiguration, LoaderContext } from 'hls.js'
import { publicPath } from '../api/client'

export type DeliveryMode = 'direct-first' | 'direct-only' | 'proxy'

/** What the backend decided at session start (`app/preview.py::Preview`). */
export interface PreviewDelivery {
  mode: DeliveryMode
  delivery: 'direct' | 'proxy' | 'unavailable'
  reason: string
  player_url: string
  /** `/api/proxy?u={url}&session=<id>`; `{url}` takes the stream URL, percent-encoded. */
  proxy_template: string
  proxy_hosts: string[]
  checked: { host: string; role: string; direct: boolean; reason: string }[]
}

export interface Route {
  url: string
  viaProxy: boolean
  /** The stream URL itself, whatever `url` wraps it in. */
  target: string
}

/**
 * The HTTP answers that mean "not to this browser" rather than "not there". A 404 is the
 * stream's own fault and is reported as it is; going through the proxy would only repeat it.
 */
export function refusesBrowser(code: number): boolean {
  return code === 0 || code === 401 || code === 403
}

export class DeliveryRouter {
  private readonly blocked: Set<string>

  constructor(
    readonly mode: DeliveryMode,
    private readonly template: string,
    proxyHosts: string[],
    private readonly onFallback: (host: string, reason: string) => void = () => {},
    private readonly page: Location | URL = window.location,
  ) {
    this.blocked = new Set(proxyHosts)
  }

  /** The proxy URL for a stream URL. */
  proxied(target: string): string {
    return publicPath(this.template.replace('{url}', encodeURIComponent(target)))
  }

  /**
   * The stream URL inside a proxy URL. A playlist that came through the proxy names its
   * children through the proxy too; each child is still tried directly when its own host
   * allows it, so one refusing playlist host does not pull every segment through StreamLens.
   */
  unwrap(url: string): string {
    try {
      const parsed = new URL(url, this.page.href)
      if (parsed.origin === this.page.origin && parsed.pathname.endsWith('/api/proxy')) {
        return parsed.searchParams.get('u') ?? url
      }
    } catch {
      /* not a URL this router understands: left as it is */
    }
    return url
  }

  private host(url: string): string {
    try {
      // host:port — two services on one name are two origins to a browser.
      return new URL(url).host
    } catch {
      return ''
    }
  }

  /** Where one request goes. */
  route(url: string): Route {
    const target = this.unwrap(url)
    if (!/^https?:/i.test(target)) return { url, viaProxy: false, target }
    if (this.mode === 'proxy') return { url: this.proxied(target), viaProxy: true, target }
    const mixed = this.page.protocol === 'https:' && target.toLowerCase().startsWith('http:')
    if (this.mode === 'direct-first' && (mixed || this.blocked.has(this.host(target)))) {
      return { url: this.proxied(target), viaProxy: true, target }
    }
    return { url: target, viaProxy: false, target }
  }

  /** Whether a direct request that failed with `code` is retried through the proxy. */
  fallsBack(code: number): boolean {
    return this.mode === 'direct-first' && refusesBrowser(code)
  }

  /** Route this host through the proxy for the rest of the session, and say so once. */
  block(target: string, reason: string): void {
    const host = this.host(target)
    if (!host || this.blocked.has(host)) return
    this.blocked.add(host)
    this.onFallback(host, reason)
  }

  get proxyHosts(): string[] {
    return [...this.blocked].sort()
  }
}

type LoaderClass = new (config: HlsConfig) => Loader<LoaderContext>

/**
 * A hls.js loader that routes every request through `router`, wrapping the default loader.
 * The callbacks always receive the context hls.js passed in, so nothing above the loader
 * knows which way a request went; the response URL is the one actually loaded, so a playlist
 * that came through the proxy resolves its children against the proxy, as it always has.
 */
export function routedLoader(Base: LoaderClass, router: DeliveryRouter): LoaderClass {
  return class RoutedLoader implements Loader<LoaderContext> {
    private inner: Loader<LoaderContext>
    context: LoaderContext | null = null

    constructor(private readonly config: HlsConfig) {
      this.inner = new Base(config)
    }

    get stats() {
      return this.inner.stats
    }

    load(
      context: LoaderContext,
      config: LoaderConfiguration,
      callbacks: LoaderCallbacks<LoaderContext>,
    ): void {
      this.context = context
      const route = router.route(context.url)
      let retried = false

      const run = (url: string, viaProxy: boolean) => {
        this.inner.load({ ...context, url }, config, {
          onSuccess: (response, stats, _ctx, details) =>
            callbacks.onSuccess(response, stats, context, details),
          onError: (error, _ctx, details, stats) => {
            if (!viaProxy && !retried && router.fallsBack(error.code)) {
              retried = true
              router.block(
                route.target,
                error.code === 0
                  ? 'the browser could not load it directly (no CORS header, a refused certificate, or no route)'
                  : `it answered HTTP ${error.code} to the browser`,
              )
              this.inner.destroy()
              this.inner = new Base(this.config)
              run(router.proxied(route.target), true)
              return
            }
            callbacks.onError(error, context, details, stats)
          },
          onTimeout: (stats, _ctx, details) => callbacks.onTimeout(stats, context, details),
          onAbort: callbacks.onAbort
            ? (stats, _ctx, details) => callbacks.onAbort?.(stats, context, details)
            : undefined,
          onProgress: callbacks.onProgress
            ? (stats, _ctx, data, details) => callbacks.onProgress?.(stats, context, data, details)
            : undefined,
        })
      }
      run(route.url, route.viaProxy)
    }

    abort(): void {
      this.inner.abort()
    }

    destroy(): void {
      this.inner.destroy()
    }

    getCacheAge(): number | null {
      return this.inner.getCacheAge?.() ?? null
    }

    getResponseHeader(name: string): string | null {
      return this.inner.getResponseHeader?.(name) ?? null
    }
  }
}
