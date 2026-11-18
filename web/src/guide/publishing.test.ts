import { describe, expect, it } from 'vitest'
// Repository sources the guide is written from; a drift there must fail here, not in a user's job.
import workerSource from '../../../agent/src/compass_agent/job_worker.py?raw'
import agentCliSource from '../../../agent/src/compass_agent/cli.py?raw'
import jobControlSource from '../../../backend/job_control.py?raw'
import rec07ContractSource from '../../../recommendation/rec07_contract.py?raw'
import demoFlowSource from '../../../tools/demo_flow.py?raw'
import { FAILURES, VERIFICATION, failureEntry } from './content'
import {
  BACKENDS, GUIDE_KEYS, RUNNER_BACKENDS, WORKLOADS, configKey, configKeyFor, currentRevision, failureKey, fallbackOf, revisionsOf,
} from './publishing'
import type { Revision } from './publishing'
import { cpuCandidate, metalCandidate, mlxCandidate } from '../test/fixtures'

const rec07Fixtures = import.meta.glob('../../../recommendation/fixtures/{rec07,rec08}/*.json', { eager: true, import: 'default' }) as Record<string, unknown>
const repoFiles = new Set(Object.keys(import.meta.glob(['../../../docs/**/*', '../../../agent/**/*', '../../../backend/*', '../../../tools/*']))
  .map(path => path.replace('../../../', '')))

const allRevisions: Revision[] = GUIDE_KEYS.flatMap(revisionsOf)

function labels(key: string) {
  return currentRevision(key)?.verification.map(claim => claim.label) ?? []
}

describe('failure codes', () => {
  // Every UPPER_SNAKE literal of the worker is a job failure code except the execution_validation value.
  const agentCodes = new Set([...workerSource.matchAll(/"([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)"/g)].map(match => match[1]).filter(code => code !== 'NOT_TESTED'))
  const backendCodes = new Set([...jobControlSource.matchAll(/failure_code="([A-Z0-9_]+)"/g)].map(match => match[1]))

  it('explains every code the agent or backend can put into a job result with a published revision', () => {
    expect(agentCodes.size).toBeGreaterThan(40)
    expect([...backendCodes]).toEqual(['LEASE_EXPIRED'])
    const missing = [...agentCodes, ...backendCodes].filter(code => !failureEntry(code))
    expect(missing).toEqual([])
    for (const code of [...agentCodes, ...backendCodes]) {
      const revision = currentRevision(failureKey(code))
      expect(revision?.status, code).toBe('published')
      expect(revision?.body?.title).toBe(failureEntry(code)?.title)
    }
  })

  it('lists no code the agent or backend never emits', () => {
    const stale = FAILURES.map(entry => entry.code).filter(code => !workerSource.includes(`"${code}"`) && !jobControlSource.includes(`"${code}"`))
    expect(stale).toEqual([])
    expect(new Set(FAILURES.map(entry => entry.code)).size).toBe(FAILURES.length)
  })
})

describe('REC-07 content keys', () => {
  function choices(value: unknown): { workload: string; runner: string }[] {
    if (Array.isArray(value)) return value.flatMap(choices)
    if (value === null || typeof value !== 'object') return []
    const record = value as Record<string, unknown>
    const own = typeof record.runner === 'string' && typeof record.workload === 'string' ? [{ workload: record.workload, runner: record.runner }] : []
    return [...own, ...Object.values(record).flatMap(choices)]
  }

  it('maps exactly the runners of the REC-07 contract to runtime backends', () => {
    const literal = rec07ContractSource.match(/runner: Literal\[([^\]]+)\]/)?.[1] ?? ''
    const runners = [...literal.matchAll(/"([^"]+)"/g)].map(match => match[1])
    expect(runners.length).toBeGreaterThan(0)
    expect(Object.keys(RUNNER_BACKENDS).sort()).toEqual(runners.sort())
  })

  it('has a published content key for every REC-07/REC-08 fixture output', () => {
    const found = Object.values(rec07Fixtures).flatMap(choices)
    expect(found.map(choice => `${choice.workload}/${choice.runner}`)).toEqual(expect.arrayContaining(['inference/cpu-native', 'lora/cuda-worker', 'qlora/cuda-worker']))
    for (const { workload, runner } of found) {
      const backend = RUNNER_BACKENDS[runner]
      expect(backend, runner).toBeDefined()
      const revision = currentRevision(configKey(workload as 'inference', backend))
      expect(revision?.status, `${workload}/${runner}`).toBe('published')
      expect(revision?.body?.action).toBeTruthy()
    }
  })

  it('covers inference/lora/qlora × cpu/metal/mlx/cuda with labels that keep verified, NOT_TESTED and unsupported apart', () => {
    for (const workload of WORKLOADS) for (const backend of BACKENDS) expect(currentRevision(configKey(workload, backend))?.body).toBeTruthy()
    for (const workload of ['lora', 'qlora'] as const) {
      expect(labels(configKey(workload, 'cpu'))).toEqual(['unsupported'])
      expect(labels(configKey(workload, 'metal'))).toEqual(['unsupported'])
      expect(labels(configKey(workload, 'mlx'))).toContain('verified')
      // CUDA training is measured only on the DGX Spark GB10 (aarch64); x86_64/WSL2 discrete GPUs stay untested.
      expect(labels(configKey(workload, 'cuda'))).toEqual(['verified', 'verified', 'NOT_TESTED'])
      const [job, measurement, discrete] = currentRevision(configKey(workload, 'cuda'))!.verification
      expect(job.scope).toContain('서버가 임대한 제품')
      expect(job.source).toBe('docs/evidence/hw04/CUDA_TRAINING_SPARK_JOB.json')
      expect(measurement.source).toBe(`docs/evidence/hw04/CUDA_TRAINING_SPARK_PRODUCT_${workload.toUpperCase()}.json`)
      expect(JSON.stringify(currentRevision(configKey(workload, 'cuda')))).not.toContain('서버 lease 작업 증적은 아님')
      expect(discrete.scope).toContain('x86_64')
    }
    expect(labels('config.inference.cuda')).toEqual(['verified', 'NOT_TESTED'])
    expect(currentRevision('config.inference.cuda')?.verification[1].scope).toContain('x86_64')
    expect(labels('config.inference.vulkan')).toEqual(['NOT_TESTED'])
    // A verified claim always names its evidence date; NOT_TESTED/unsupported never borrow one from other hardware.
    for (const revision of allRevisions) {
      for (const claim of revision.verification) if (claim.label === 'verified') expect(claim.evidenceDate, revision.id).toMatch(/^\d{4}-\d{2}-\d{2}$/)
    }
  })

  it('derives the key from the candidate runtime, and only from the engine when it is unambiguous', () => {
    expect(configKeyFor(metalCandidate.configuration, metalCandidate.runtime)).toBe('config.inference.metal')
    expect(configKeyFor(cpuCandidate.configuration, cpuCandidate.runtime)).toBe('config.inference.cpu')
    expect(configKeyFor(mlxCandidate.configuration, mlxCandidate.runtime)).toBe('config.inference.mlx')
    expect(configKeyFor({ ...mlxCandidate.configuration, workload: 'qlora' }, null)).toBe('config.qlora.mlx')
    expect(configKeyFor({ ...metalCandidate.configuration, backend: 'pytorch', workload: 'lora' }, null)).toBe('config.lora.cuda')
    // llama.cpp runs on cpu/metal/cuda/vulkan: without a runtime there is no reviewed key.
    expect(configKeyFor(metalCandidate.configuration, null)).toBeNull()
  })
})

describe('revision records', () => {
  it('numbers revisions consecutively, newest first, with unique ids and one current revision per key', () => {
    expect(new Set(allRevisions.map(revision => revision.id)).size).toBe(allRevisions.length)
    for (const key of GUIDE_KEYS) {
      const revisions = revisionsOf(key)
      expect(revisions.map(revision => revision.number)).toEqual(revisions.map((_, index) => revisions.length - index))
      expect(currentRevision(key)).not.toBeNull()
    }
  })

  it('records why each withdrawn revision was withdrawn and resolves its replacement', () => {
    const withdrawn = allRevisions.filter(revision => revision.status === 'withdrawn')
    expect(withdrawn.map(revision => revision.id)).toEqual(expect.arrayContaining([
      'failure.JOB_BACKEND_UNSUPPORTED@r1', 'failure.JOB_WORKLOAD_UNSUPPORTED@r1', 'failure.LEASE_EXPIRED@r1',
      'config.lora.cuda@r1', 'config.qlora.cuda@r1', 'config.lora.cuda@r2', 'config.qlora.cuda@r2', 'config.lora.cpu@r1', 'failure.TRAINING_NOT_MEASURED@r1', 'failure.CUDA_OUT_OF_MEMORY@r1', 'section.summary@r1']))
    for (const revision of withdrawn) {
      expect(revision.withdrawn?.reason.length).toBeGreaterThan(10)
      expect(revision.withdrawn!.at >= revision.publishedAt).toBe(true)
      const replacement = fallbackOf(revision, revisionsOf(revision.key))
      // The successor may itself be withdrawn later; the chain must end in a published revision.
      expect(replacement).not.toBeNull()
      expect(currentRevision(revision.key)?.status).toBe('published')
      expect(replacement!.number).toBe(revision.number + 1)
      // Content items must change text or applicability; section text lives in Guide.tsx.
      if (!revision.key.startsWith('section.')) expect([revision.body, revision.applicability]).not.toEqual([replacement?.body, replacement?.applicability])
    }
  })

  it('no longer claims zero NVIDIA training measurements in any current text', () => {
    const current = GUIDE_KEYS.map(currentRevision).map(revision => JSON.stringify(revision?.body ?? ''))
    expect([...current, ...FAILURES.map(entry => entry.cause)].filter(text => /아직 0건/.test(text))).toEqual([])
    expect(currentRevision('failure.TRAINING_NOT_MEASURED')?.applicability.os).toContain('Linux aarch64')
    expect(currentRevision('failure.CUDA_OUT_OF_MEMORY')?.applicability.os).toContain('Linux aarch64')
    for (const revision of allRevisions.filter(item => item.status === 'published')) expect(revision.withdrawn).toBeNull()
  })

  it('never approves a review on a reviewer\'s behalf', () => {
    for (const revision of allRevisions) {
      expect(revision.reviews.map(review => review.role).sort(), revision.id).toEqual(['hardware', 'recommendation'])
      for (const review of revision.reviews) {
        if (review.status === 'approved') {
          expect(review.reviewer && review.reviewedAt && review.record, revision.id).toBeTruthy()
        } else {
          expect([review.reviewer, review.reviewedAt, review.record]).toEqual([null, null, null])
        }
      }
    }
    // No hardware or recommendation reviewer has recorded an approval yet (docs/GUIDE_PUBLISHING.ko.md).
    expect(allRevisions.flatMap(revision => revision.reviews).filter(review => review.status === 'approved')).toEqual([])
  })

  it('keeps automated reproduction checks dated and separate from reviews, naming flags the tools really have', () => {
    const checks = allRevisions.flatMap(revision => revision.reproduction)
    expect(checks.length).toBeGreaterThan(0)
    for (const check of checks) {
      expect(check.checkedAt).toMatch(/^\d{4}-\d{2}-\d{2}$/)
      // Every flag a check names must be an argparse option of the demo client or the agent.
      for (const [flag] of `${check.command} ${check.observed}`.matchAll(/--[a-z][a-z-]*/g)) {
        if (flag === '--help') continue
        expect(demoFlowSource.includes(`"${flag}"`) || agentCliSource.includes(`"${flag}"`), `${check.command}: ${flag}`).toBe(true)
      }
    }
  })

  it('names only repository files that exist as sources and evidence', () => {
    const paths = [
      ...FAILURES.map(entry => entry.source),
      ...VERIFICATION.flatMap(entry => entry.evidence),
      ...allRevisions.flatMap(revision => [...revision.verification.map(claim => claim.source), ...revision.reproduction.map(check => check.evidence)]),
    ].map(path => path.split(' ')[0])
    expect([...new Set(paths)].filter(path => !repoFiles.has(path))).toEqual([])
  })
})
