/**
 * The two round buttons at the top right of every page: Home (the SMS home page) and the
 * profile, which names the signed-in SMS user on hover and offers Logout.
 *
 * StreamLens has no login of its own, so Home and Logout both lead to the SMS home page the
 * backend names for this environment (`/api/auth/me`). Logging out of SMS itself happens there.
 */

import { useQuery } from '@tanstack/react-query'
import { useEffect, useId, useRef, useState } from 'react'
import { endpoints } from '../../api/client'
import { cx } from '../ui'
import { IconHome, IconLogout, IconUser } from '../ui/icons'

const ROUND =
  'inline-flex h-9 w-9 items-center justify-center rounded-full border border-surface-line ' +
  'bg-white text-ink-soft transition hover:border-brand-300 hover:text-brand-600 ' +
  'focus:outline-none focus-visible:ring-4 focus-visible:ring-brand-600/15'

export function UserMenu({ className }: { className?: string }) {
  const me = useQuery({
    queryKey: ['auth', 'me'],
    queryFn: endpoints.authMe,
    // Who is signed in does not change while the page is open.
    staleTime: Infinity,
    retry: false,
  })
  const [open, setOpen] = useState(false)
  const root = useRef<HTMLDivElement>(null)
  const menuId = useId()

  useEffect(() => {
    if (!open) return
    const close = (event: MouseEvent | KeyboardEvent) => {
      if (
        event instanceof KeyboardEvent
          ? event.key === 'Escape'
          : !root.current?.contains(event.target as Node)
      ) {
        setOpen(false)
      }
    }
    document.addEventListener('mousedown', close)
    document.addEventListener('keydown', close)
    return () => {
      document.removeEventListener('mousedown', close)
      document.removeEventListener('keydown', close)
    }
  }, [open])

  const user = me.data?.user || ''
  const home = me.data?.home_url
  const logout = me.data?.logout_url || home

  return (
    <div ref={root} className={cx('relative flex items-center gap-2', className)}>
      <a
        href={home ?? '#'}
        className={cx(ROUND, !home && 'pointer-events-none opacity-50')}
        aria-label="SMS home"
        title="SMS home"
      >
        <IconHome size={17} />
      </a>
      <div className="group relative">
        <button
          type="button"
          className={cx(ROUND, open && 'border-brand-300 text-brand-600')}
          aria-label={user ? `Signed in as ${user}` : 'Profile'}
          aria-haspopup="menu"
          aria-expanded={open}
          aria-controls={menuId}
          onClick={() => setOpen((value) => !value)}
        >
          <IconUser size={17} />
        </button>
        {/* The knox ID on hover. */}
        {user && !open && (
          <span
            role="tooltip"
            className="pointer-events-none absolute right-0 top-full z-30 mt-1.5 whitespace-nowrap rounded-md bg-rail px-2 py-1 font-mono text-micro text-white opacity-0 transition group-hover:opacity-100"
          >
            {user}
          </span>
        )}
        {open && (
          <div
            id={menuId}
            role="menu"
            className="absolute right-0 top-full z-30 mt-1.5 w-48 overflow-hidden rounded-lg border border-surface-line bg-white shadow-lg"
          >
            {user && (
              <div className="border-b border-surface-line px-3 py-2">
                <p className="text-hint text-ink-muted">Signed in as</p>
                <p className="truncate font-mono text-small text-ink">{user}</p>
              </div>
            )}
            <a
              role="menuitem"
              href={logout ?? '#'}
              className="flex items-center gap-2 px-3 py-2 text-small text-ink-soft hover:bg-surface-sunken hover:text-pink-600"
            >
              <IconLogout size={15} />
              Logout
            </a>
          </div>
        )}
      </div>
    </div>
  )
}
