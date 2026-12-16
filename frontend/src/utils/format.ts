/** Russian number words and readable numbers for operator-facing text. */

/** plural(3, 'строка', 'строки', 'строк') → 'строки'. */
export function plural(count: number, one: string, few: string, many: string): string {
  const n = Math.abs(Math.trunc(count)) % 100
  const last = n % 10
  if (n >= 11 && n <= 14) return many
  if (last === 1) return one
  if (last >= 2 && last <= 4) return few
  return many
}

/** 1461 → '1 461' (narrow no-break space, as ru-RU writes it). */
export function formatInt(value: number): string {
  return Math.round(value).toLocaleString('ru-RU')
}

/** count with its word: '1 461 строка'. */
export function countOf(count: number, one: string, few: string, many: string): string {
  return `${formatInt(count)} ${plural(count, one, few, many)}`
}
