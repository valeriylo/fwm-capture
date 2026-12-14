import { Box, Stack, Typography } from '@mui/material'
import type { PreviewStatistics } from '../types/api'

export function PreviewRange({ statistics, bitDepth, showHeading = true }: {
  statistics: PreviewStatistics | null
  bitDepth: 8 | 16
  showHeading?: boolean
}) {
  const limit = bitDepth === 16 ? 65535 : 255
  const minimum = statistics?.min ?? 0
  const maximum = statistics?.max ?? 0
  const hasRange = statistics != null && statistics.min != null && statistics.max != null
  const span = hasRange ? (maximum - minimum) / limit : 0
  const rawClipped = (statistics?.raw_near_clipped_pixels ?? 0) > 0
  const color = rawClipped ? 'error.main' : span >= 0.9 ? 'success.main' : span >= 0.5 ? 'warning.main' : 'error.main'
  const format = (value: number) => Number.isInteger(value) ? value : value.toFixed(1)
  const label = hasRange
    ? `Мин.: ${format(minimum)} · Макс.: ${format(maximum)} · ${(span * 100).toFixed(1)}% шкалы`
    : statistics ? `Область Y выходит за кадр высотой ${statistics.frame_height}. Исправьте Y начало/конец.` : 'Ожидание измерений…'

  return (
    <Stack spacing={0.5} sx={{ mt: 2 }}>
      {showHeading && <Typography variant="body2">Диапазон в спектральной области · {bitDepth} бит</Typography>}
      <Typography variant="caption" color="text.secondary">{label}</Typography>
      {rawClipped && <Typography variant="caption" color="error.main" role="alert">
        Насыщение исходного сигнала камеры. Уменьшите Exposure или Gain.
      </Typography>}
      <Box role="img" aria-label={`Диапазон измерений: ${label}`} sx={{ py: 1 }}>
        <Box sx={{ position: 'relative', height: 10, borderRadius: 5, bgcolor: 'action.disabledBackground' }}>
          {hasRange && (
            <Box sx={{
              position: 'absolute', left: `${minimum / limit * 100}%`,
              width: `${span * 100}%`, minWidth: 2, maxWidth: '100%',
              height: 10, borderRadius: 5, bgcolor: color,
              '&::before, &::after': {
                content: '""', position: 'absolute', top: -3, width: 4,
                height: 16, borderRadius: 2, bgcolor: color,
              },
              '&::before': { left: 0 }, '&::after': { right: 0 },
            }} />
          )}
        </Box>
      </Box>
      <Box sx={{ display: 'flex', justifyContent: 'space-between' }}>
        <Typography variant="caption">0</Typography>
        <Typography variant="caption">{limit}</Typography>
      </Box>
    </Stack>
  )
}
