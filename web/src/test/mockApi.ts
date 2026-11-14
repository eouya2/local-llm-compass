// Route-based fetch stub for component tests: every request must match a handler, and each
// call is recorded with its method, path, headers and parsed JSON body.
import { vi } from 'vitest'

export type Call = { method: string; path: string; headers: Record<string, string>; body: Record<string, unknown> | undefined }
export type Reply = { status?: number; body?: unknown } | 'network-error'
type Handler = { method: string; path: string | RegExp; reply: Reply | ((call: Call) => Reply) }

/** Replies in order; the last one repeats. */
export function sequence(...replies: Reply[]) {
  let index = 0
  return () => replies[Math.min(index++, replies.length - 1)]
}

export function mockApi(handlers: Handler[]) {
  const calls: Call[] = []
  const fetch = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = new URL(String(input), 'http://127.0.0.1:8080')
    const method = init.method ?? 'GET'
    const headers = Object.fromEntries(Object.entries((init.headers ?? {}) as Record<string, string>))
    const call: Call = { method, path: url.pathname + url.search, headers, body: init.body ? JSON.parse(String(init.body)) : undefined }
    calls.push(call)
    if (init.signal?.aborted) throw new DOMException('aborted', 'AbortError')
    const handler = handlers.find(item => item.method === method
      && (typeof item.path === 'string' ? item.path === call.path : item.path.test(call.path)))
    if (!handler) throw new Error(`Unexpected request ${method} ${call.path}`)
    const reply = typeof handler.reply === 'function' ? handler.reply(call) : handler.reply
    if (reply === 'network-error') throw new TypeError('Failed to fetch')
    return new Response(reply.body === undefined ? '' : JSON.stringify(reply.body), {
      status: reply.status ?? 200, headers: { 'Content-Type': 'application/json' },
    })
  })
  vi.stubGlobal('fetch', fetch)
  return { calls, fetch, posts: (path: string | RegExp) => calls.filter(c => c.method === 'POST' && (typeof path === 'string' ? c.path === path : path.test(c.path))) }
}

export function apiError(status: number, code: string, message: string, details: { field: string; code: string }[] = []) {
  return { status, body: { code, message, request_id: '00000000-0000-4000-8000-000000000001', details } }
}
