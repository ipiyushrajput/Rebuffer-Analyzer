/**
 * A download that may need preparing first.
 *
 * A finished run's network log is served from storage. When it is not there, the backend
 * builds a large one in the background and answers 202 with how long to wait, rather than
 * holding the request past the load balancer's idle timeout. This link asks `?check=true`
 * first, waits while it is prepared, then starts the download — so the browser never lands
 * on an error page for a file that is on its way.
 */

import { useEffect, useRef, useState, type ReactNode } from 'react'
import { accessDeniedHome, loginRedirect } from '../api/client'

export type Step =
  | { kind: 'download' }
  | { kind: 'wait'; seconds: number }
  | { kind: 'login'; url: string }
  | { kind: 'error'; message: string }

/** What to do with the answer to a readiness check. */
export function nextStep(status: number, body: unknown): Step {
  const login = loginRedirect(status, body)
  if (login) return { kind: 'login', url: login }
  // A user without the StreamLens role leaves for the SMS home page the same way.
  const home = accessDeniedHome(status, body)
  if (home) return { kind: 'login', url: home }
  const data = (typeof body === 'object' && body !== null ? body : {}) as {
    ready?: boolean
    retry_after_s?: number
    detail?: string
  }
  if (status === 202 || (status === 200 && data.ready === false)) {
    return { kind: 'wait', seconds: Math.min(30, Math.max(1, Number(data.retry_after_s) || 5)) }
  }
  if (status >= 200 && status < 300) return { kind: 'download' }
  return { kind: 'error', message: data.detail || `The download answered HTTP ${status}` }
}

export function withCheck(href: string): string {
  return `${href}${href.includes('?') ? '&' : '?'}check=true`
}

// Give up waiting after this long; the page says so rather than spinning forever.
const MAX_WAIT_S = 600

export function DownloadLink({
  href,
  className,
  children,
}: {
  href: string
  className?: string
  children: ReactNode
}) {
  const [state, setState] = useState<'idle' | 'checking' | 'preparing'>('idle')
  const [error, setError] = useState<string | null>(null)
  const alive = useRef(true)
  useEffect(
    () => () => {
      alive.current = false
    },
    [],
  )

  const start = async () => {
    setError(null)
    setState('checking')
    let waited = 0
    while (alive.current) {
      let step: Step
      try {
        const response = await fetch(withCheck(href), { headers: { Accept: 'application/json' } })
        const body: unknown = await response.json().catch(() => null)
        step = nextStep(response.status, body)
      } catch (err) {
        step = { kind: 'error', message: err instanceof Error ? err.message : String(err) }
      }
      if (step.kind === 'download') {
        setState('idle')
        window.location.assign(href)
        return
      }
      if (step.kind === 'login') {
        window.location.assign(step.url)
        return
      }
      if (step.kind === 'error') {
        setState('idle')
        setError(step.message)
        return
      }
      waited += step.seconds
      if (waited > MAX_WAIT_S) {
        setState('idle')
        setError('The file is still being prepared. Try again in a few minutes.')
        return
      }
      setState('preparing')
      await new Promise((resolve) => window.setTimeout(resolve, step.seconds * 1000))
    }
  }

  return (
    <>
      <a
        href={href}
        className={className}
        aria-busy={state !== 'idle'}
        onClick={(event) => {
          event.preventDefault()
          if (state === 'idle') void start()
        }}
      >
        {state === 'preparing' ? 'Preparing…' : children}
      </a>
      {error && (
        <span className="text-micro text-pink-600" role="alert">
          {error}
        </span>
      )}
    </>
  )
}
