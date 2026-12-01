import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import GuidePage from './GuidePage'
import { FailureHelp } from '../components/Guide'
import { metalCandidate, mlxCandidate, mlxPlan, plan, report } from '../test/fixtures'
import { mockApi } from '../test/mockApi'

beforeEach(() => { mockApi([{ method: 'GET', path: '/api/v1/guidebook', reply: { body: { schema_version: 'guidebook-v1', title: '로컬 LLM 사용 안내서', chapters: [] } } }]) })
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

const noop = () => {}

// Link, heading and focus checks for every way the guide page renders (desktop and mobile share one DOM order).
const pages = {
  'without a candidate': () => render(<GuidePage candidate={null} report={null} plan={null} onBack={noop} />),
  'with a Metal candidate and a failure help box': () => render(<><FailureHelp code="LEASE_EXPIRED" /><GuidePage candidate={metalCandidate} report={report} plan={plan} onBack={noop} /></>),
  'with an MLX candidate': () => render(<GuidePage candidate={mlxCandidate} report={report} plan={mlxPlan} onBack={noop} />),
}

describe.each(Object.entries(pages))('guide page %s', (_, renderPage) => {
  it('links only to https or to an existing element on the page', () => {
    renderPage()
    const links = [...document.querySelectorAll('a')]
    for (const link of links) {
      const href = link.getAttribute('href') ?? ''
      if (href.startsWith('#')) expect(document.getElementById(decodeURIComponent(href.slice(1))), href).not.toBeNull()
      else expect(href, link.textContent ?? '').toMatch(/^https:\/\//)
    }
    expect(document.body.textContent).not.toMatch(/http:\/\/(?!127\.0\.0\.1|localhost)/)
  })

  it('keeps links, buttons and pickers focusable with a name, and element ids unique', () => {
    renderPage()
    for (const summary of document.querySelectorAll('summary')) fireEvent.click(summary)
    for (const element of document.querySelectorAll<HTMLElement>('a, button, select')) {
      expect(element.getAttribute('tabindex'), element.outerHTML.slice(0, 80)).not.toBe('-1')
      expect(element.hasAttribute('disabled')).toBe(false)
      element.focus()
      expect(document.activeElement).toBe(element)
    }
    for (const link of screen.queryAllByRole('link')) expect(link.textContent?.trim()).toBeTruthy()
    for (const button of screen.getAllByRole('button')) expect(button.textContent?.trim()).toBeTruthy()
    for (const picker of screen.queryAllByRole('combobox')) expect(picker.closest('label')?.textContent).toContain('revision 기록')
    const ids = [...document.querySelectorAll('[id]')].map(element => element.id)
    expect(ids.filter((id, index) => ids.indexOf(id) !== index)).toEqual([])
  })

  it('never skips a heading level', () => {
    renderPage()
    const levels = [...document.querySelectorAll('h1, h2, h3, h4, h5, h6')].map(heading => Number(heading.tagName[1]))
    expect(levels.length).toBeGreaterThan(1)
    levels.forEach((level, index) => { if (index > 0) expect(level - levels[index - 1], `heading ${index}`).toBeLessThanOrEqual(1) })
  })
})

it('reads the table of contents in the same order as the sections', () => {
  render(<GuidePage candidate={metalCandidate} report={report} plan={plan} onBack={noop} />)
  fireEvent.click(screen.getByText('선택한 후보의 맞춤 가이드'))
  const toc = screen.getByRole('navigation', { name: '가이드 목차' })
  const targets = within(toc).getAllByRole('link').map(link => document.getElementById(link.getAttribute('href')!.slice(1))!)
  const order = [...document.querySelectorAll('[id]')]
  expect(targets.map(target => order.indexOf(target))).toEqual(targets.map(target => order.indexOf(target)).sort((a, b) => a - b))
})

it('keeps failure remedies available without a candidate or an editorial dashboard', () => {
  render(<GuidePage candidate={null} report={null} plan={null} onBack={noop} />)
  fireEvent.click(screen.getByText('실패 코드별 해결 방법'))
  expect(document.getElementById('guide-error-LEASE_EXPIRED')?.textContent).toContain('조치:')
  expect(screen.queryByText(/가이드 발행·검수 현황/)).toBeNull()
  expect(screen.queryByRole('heading', { name: '처음 사용하는 순서' })).toBeNull()
})
