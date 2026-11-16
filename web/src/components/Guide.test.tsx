import { afterEach, expect, it } from 'vitest'
import { cleanup, render, within } from '@testing-library/react'
import Guide from './Guide'
import { metalCandidate, plan, report } from '../test/fixtures'

afterEach(cleanup)

it('기존 메뉴와 삽입 가이드의 목차·제목 앵커가 충돌하지 않는다', () => {
  const props = { configuration: metalCandidate.configuration, candidate: metalCandidate, plan, report, failureCode: null }
  const { container } = render(<>
    <Guide {...props} />
    <Guide {...props} idPrefix="plan-" />
    <Guide {...props} idPrefix="job-job_1-" />
  </>)
  const ids = Array.from(container.querySelectorAll('[id]'), element => element.id)
  expect(new Set(ids).size).toBe(ids.length)
  for (const guide of container.querySelectorAll('article')) {
    for (const link of within(guide).getAllByRole('link')) {
      const target = document.getElementById(link.getAttribute('href')!.slice(1))
      expect(target).not.toBeNull()
      expect(guide.contains(target)).toBe(true)
    }
    for (const section of guide.querySelectorAll('[aria-labelledby]')) {
      expect(guide.contains(document.getElementById(section.getAttribute('aria-labelledby')!))).toBe(true)
    }
  }
})
