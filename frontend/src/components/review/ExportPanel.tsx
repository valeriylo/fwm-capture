import { Alert, Box, Button, Checkbox, LinearProgress, Radio, Stack, Typography } from '@mui/material'
import { useQuery } from '@tanstack/react-query'
import { api } from '../../api/client'
import { useSessionState } from '../../hooks/useSessionState'
import { MONO_FONT } from '../../theme'
import type { CubeExportFormat, ExportPart, ExportPartId } from '../../types/api'
import { archiveSize, formatBytes } from '../../utils/exportSize'

const PARTS: Record<ExportPartId, { title: string; note: string }> = {
  raw: { title: 'Запись скана', note: 'кадры без потерь, параметры съёмки и время кадров: по ним куб собирается заново' },
  dark: { title: 'Тёмный кадр', note: 'кадры с крышкой на объективе, с теми же настройками' },
  cube: { title: 'Куб', note: 'длины волн, единицы и параметры съёмки — в .hdr' },
  images: { title: 'Изображения', note: 'куб в естественном цвете и быстрый просмотр скана · PNG' },
  report: { title: 'Отчёт', note: 'проверки, параметры съёмки и сборки, след слайдера, сессия · JSON' },
}
const GROUPS: Array<{ title: string; parts: ExportPartId[] }> = [
  { title: 'Сырые данные', parts: ['raw', 'dark'] },
  { title: 'Результаты', parts: ['cube', 'images', 'report'] },
]
const FORMATS: Array<{ id: CubeExportFormat; title: string; note: string }> = [
  { id: 'tiff', title: 'TIFF', note: 'один файл, открывается везде' },
  { id: 'envi', title: 'ENVI', note: '.dat + .hdr: ENVI, Spectronon, spectral' },
  { id: 'both', title: 'Оба', note: 'куб дважды' },
]

/**
 * What leaves the lab for one cube, as one ZIP (services/hsi/export.py).
 * The archive is written while it downloads; a cube in the other format is
 * converted on the way. Files on disk are not changed.
 */
export function ExportPanel({ hsiId }: { hsiId: string }) {
  const plan = useQuery({ queryKey: ['export-plan', hsiId], queryFn: () => api.getExportPlan(hsiId) })
  const [chosen, setChosen] = useSessionState<ExportPartId[] | null>('export', `parts:${hsiId}`, null)
  const [format, setFormat] = useSessionState<CubeExportFormat | null>('export', `format:${hsiId}`, null)

  if (plan.isPending) return <LinearProgress />
  if (plan.error) return <Alert severity="error">{plan.error.message}</Alert>
  const data = plan.data
  const parts = Object.fromEntries(data.parts.map((part) => [part.id, part])) as Record<ExportPartId, ExportPart>
  const available = data.parts.filter((part) => part.available).map((part) => part.id)
  const selected = (chosen ?? available).filter((id) => parts[id]?.available)
  const cubeFormat = format ?? data.native_format
  const cubeBytes = cubeFormat === 'both'
    ? Object.values(data.cube_sizes).reduce((sum, value) => sum + value, 0)
    : data.cube_sizes[cubeFormat] ?? 0
  const sizeOf = (id: ExportPartId) => (id === 'cube' ? cubeBytes : parts[id]?.size_bytes ?? null)
  const size = archiveSize(selected, sizeOf)
  const converts = selected.includes('cube') && cubeFormat !== data.native_format
  const toggle = (id: ExportPartId) =>
    setChosen(selected.includes(id) ? selected.filter((item) => item !== id) : [...selected, id])

  return (
    <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 3, alignItems: 'flex-start' }}>
      <Stack spacing={2.5} sx={{ flex: '999 1 440px', maxWidth: 760, minWidth: 0 }}>
        {GROUPS.map((group) => (
          <Box key={group.title} component="section" aria-label={group.title}>
            <Typography variant="subtitle2" sx={{ mb: 0.75, fontSize: 12, color: 'text.secondary' }}>{group.title}</Typography>
            <Box sx={{ border: 1, borderColor: 'divider', borderRadius: 2, bgcolor: 'background.paper', overflow: 'hidden' }}>
              {group.parts.map((id) => {
                const part = parts[id]
                const partSize = sizeOf(id)
                return (
                  <Box key={id} component="label" sx={{ display: 'flex', alignItems: 'center', gap: 1.5, px: 1.5, py: 1, minHeight: 56,
                    borderBottom: 1, borderColor: 'divider', '&:last-of-type': { borderBottom: 0 },
                    cursor: part?.available ? 'pointer' : 'default', opacity: part?.available ? 1 : 0.55 }}>
                    <Checkbox size="small" checked={selected.includes(id)} disabled={!part?.available} onChange={() => toggle(id)} />
                    <Box sx={{ flex: 1, minWidth: 0 }}>
                      <Typography sx={{ fontSize: 13, fontWeight: 500 }}>{PARTS[id].title}</Typography>
                      <Typography sx={{ fontSize: 12, color: 'text.secondary' }}>{part?.available ? PARTS[id].note : part?.reason}</Typography>
                    </Box>
                    <Typography sx={{ fontFamily: MONO_FONT, fontSize: 12, color: 'text.secondary', textAlign: 'right', flex: 'none' }}>
                      {part?.available && partSize ? formatBytes(partSize) : ''}
                    </Typography>
                  </Box>
                )
              })}
            </Box>
          </Box>
        ))}
        <Box component="section" aria-label="Формат куба" sx={{ opacity: selected.includes('cube') ? 1 : 0.55 }}>
          <Typography variant="subtitle2" sx={{ mb: 0.75, fontSize: 12, color: 'text.secondary' }}>Формат куба</Typography>
          <Box role="radiogroup" sx={{ display: 'flex', flexWrap: 'wrap', gap: 1 }}>
            {FORMATS.map((item) => {
              const on = cubeFormat === item.id
              const native = item.id === data.native_format
              return (
                <Box key={item.id} component="label" sx={{ flex: '1 1 180px', display: 'flex', gap: 1, alignItems: 'flex-start', p: 1.25,
                  borderRadius: 2, border: 1, borderColor: on ? 'primary.main' : 'divider', bgcolor: on ? 'action.selected' : 'background.paper',
                  cursor: 'pointer' }}>
                  <Radio size="small" name="cube-format" value={item.id} checked={on} onChange={() => setFormat(item.id)} disabled={!selected.includes('cube')}
                    sx={{ p: 0.25 }} />
                  <Box>
                    <Typography sx={{ fontSize: 13, fontWeight: 500 }}>{item.title}{native ? ' · как собран' : ''}</Typography>
                    <Typography sx={{ fontSize: 12, color: 'text.secondary' }}>{item.note}</Typography>
                  </Box>
                </Box>
              )
            })}
          </Box>
        </Box>
      </Stack>

      <Stack spacing={1.5} sx={{ flex: '1 1 240px', maxWidth: { md: 320 }, position: { md: 'sticky' }, top: 16 }}>
        <Typography variant="subtitle2" sx={{ fontSize: 12, color: 'text.secondary' }}>Архив</Typography>
        <Box>
          <Typography sx={{ fontFamily: MONO_FONT, fontSize: size.known > 0 || !selected.length ? 26 : 18 }}>{size.label}</Typography>
          {size.known > 0 && size.pending.length > 0 && (
            <Typography sx={{ fontSize: 12, color: 'text.secondary' }}>
              и {size.pending.map((id) => PARTS[id].title.toLowerCase()).join(', ')} — размер при записи
            </Typography>
          )}
          <Typography sx={{ fontSize: 12, color: 'text.secondary' }}>{hsiId}.zip · без сжатия</Typography>
        </Box>
        {converts && (
          <Typography sx={{ fontSize: 12, color: 'text.secondary' }}>
            Куб в формате {cubeFormat === 'both' ? (data.native_format === 'envi' ? 'TIFF' : 'ENVI') : cubeFormat.toUpperCase()} создаётся
            при выгрузке: скачивание начнётся через несколько секунд.
          </Typography>
        )}
        <Button variant="contained" size="large" disabled={!selected.length} component="a"
          href={selected.length ? api.exportZipUrl(hsiId, selected, cubeFormat) : undefined} download={`${hsiId}.zip`}>
          Скачать .zip
        </Button>
        <Typography sx={{ fontSize: 12, color: 'text.secondary' }}>Файлы в папке данных остаются как были.</Typography>
      </Stack>
    </Box>
  )
}
