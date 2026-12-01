
const partsFormatters = new Map<string, Intl.DateTimeFormat>()

function parts(time: Date, timeZone: string): Record<string, string> {
  let formatter = partsFormatters.get(timeZone)
  if (!formatter) {
    formatter = new Intl.DateTimeFormat('en-CA', {
      timeZone, year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
    })
    partsFormatters.set(timeZone, formatter)
  }
  return Object.fromEntries(formatter.formatToParts(time).map(part => [part.type, part.value]))
}

function isoLocal(p: Record<string, string>): string {
  return [p.year, p.month, p.day].join('-') + 'T' + [p.hour, p.minute, p.second].join(':')
}

export function dateInput(value: string | null, zone: string): string {
  return value ? isoLocal(parts(new Date(value), zone)).slice(0, 16) : ''
}

export function utcDate(local: string, zone: string): string | null {
  if (!local) return null
  const wall = Date.parse(local + 'Z')
  let guess = wall
  for (let iteration = 0; iteration < 3; iteration++) {
    const displayed = Date.parse(isoLocal(parts(new Date(guess), zone)) + 'Z')
    if (displayed === wall) return new Date(guess).toISOString()
    guess += wall - displayed
  }
  throw new Error('该时间在配置的时区中不存在，请重新选择')
}

export function displayDate(value: string | null, zone: string, withTime = true): string {
  if (!value) return '—'
  const formatter = new Intl.DateTimeFormat('zh-CN', {
    timeZone: zone, month: 'long', day: 'numeric',
    ...(withTime ? { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' } : {}),
  })
  return formatter.format(new Date(value))
}

export function dayString(zone: string, offset = 0): string {
  const p = parts(new Date(), zone)
  const midnight = new Date(Date.UTC(Number(p.year), Number(p.month) - 1, Number(p.day) + offset))
  return midnight.toISOString().slice(0, 10)
}

export function safeUrl(value?: string | null): string | undefined {
  if (!value) return undefined
  try {
    const url = new URL(value)
    return ['https:', 'http:'].includes(url.protocol) ? url.href : undefined
  } catch { return undefined }
}
