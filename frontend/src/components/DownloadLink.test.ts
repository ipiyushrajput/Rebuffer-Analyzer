import { describe, expect, it } from 'vitest'
import { nextStep, withCheck } from './DownloadLink'

describe('a download that may need preparing', () => {
  it('downloads once the file is ready', () => {
    expect(nextStep(200, { ready: true })).toEqual({ kind: 'download' })
  })

  it('waits as long as the server says while the file is prepared', () => {
    expect(nextStep(202, { preparing: true, retry_after_s: 7 })).toEqual({ kind: 'wait', seconds: 7 })
    expect(nextStep(202, null)).toEqual({ kind: 'wait', seconds: 5 })
    expect(nextStep(202, { retry_after_s: 999 })).toEqual({ kind: 'wait', seconds: 30 })
  })

  it("states the server's reason for anything else", () => {
    expect(nextStep(404, { detail: 'This run has no poll log' })).toEqual({
      kind: 'error',
      message: 'This run has no poll log',
    })
    expect(nextStep(503, null)).toEqual({ kind: 'error', message: 'The download answered HTTP 503' })
  })

  it('goes to the SMS sign-in page when the login lapsed', () => {
    const step = nextStep(401, { login_url: 'https://sms.example.test/' })
    expect(step).toEqual({ kind: 'login', url: 'https://sms.example.test/' })
  })

  it('asks the readiness question on the same URL', () => {
    expect(withCheck('/streamlens/api/jobs/1/network-log.zip')).toBe(
      '/streamlens/api/jobs/1/network-log.zip?check=true',
    )
    expect(withCheck('/x?a=1')).toBe('/x?a=1&check=true')
  })
})

describe('a download refused for want of the StreamLens role', () => {
  it('leaves for the SMS home page', () => {
    const home = 'https://sms.example.test/portalOptions'
    expect(nextStep(403, { access_denied: true, home_url: home })).toEqual({ kind: 'login', url: home })
  })
})
