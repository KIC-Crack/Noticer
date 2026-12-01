
export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string) {
    super(message)
  }
}

export async function api<T>(path: string, options: { method?: string; body?: unknown } = {}): Promise<T> {
  const response = await fetch('/api/v1' + path, {
    method: options.method ?? 'GET',
    credentials: 'same-origin',
    headers: options.body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
  })
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}))
    if (response.status === 401 && !path.startsWith('/auth/')) {
      window.dispatchEvent(new Event('noticer-session-expired'))
    }
    throw new ApiError(response.status, payload.error?.code ?? '', payload.error?.message ?? '请求失败，请重试')
  }
  return response.json()
}

export function query(values: Record<string, string | number | boolean | null | undefined>): string {
  const result = new URLSearchParams()
  for (const [key, value] of Object.entries(values)) {
    if (value !== undefined && value !== null && value !== '') result.set(key, String(value))
  }
  return '?' + result.toString()
}

export function message(error: unknown): string {
  return error instanceof Error ? error.message : '操作失败，请重试'
}
