/** Archive size shown on the export screen (components/review/ExportPanel). */

export function formatBytes(bytes: number): string {
  const units: Array<[string, number]> = [['ГБ', 2 ** 30], ['МБ', 2 ** 20], ['КБ', 2 ** 10]]
  for (const [unit, size] of units) {
    if (bytes >= size) return `${(bytes / size).toFixed(bytes < 10 * size ? 1 : 0).replace('.', ',')} ${unit}`
  }
  return `${bytes} Б`
}

/**
 * Sum of the parts whose size is known before writing. Generated parts
 * (images, report) have no size until they are written: they are listed, never
 * counted as zero, so «≈ 0 Б» is never shown for a non-empty archive.
 */
export function archiveSize<Id extends string>(selected: Id[], sizeOf: (id: Id) => number | null | undefined):
  { known: number; pending: Id[]; label: string } {
  let known = 0
  const pending: Id[] = []
  for (const id of selected) {
    const size = sizeOf(id)
    if (size == null) pending.push(id)
    else known += size
  }
  const label = !selected.length ? '—' : known > 0 ? `≈ ${formatBytes(known)}` : 'размер при записи'
  return { known, pending, label }
}
