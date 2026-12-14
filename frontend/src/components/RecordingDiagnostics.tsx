import { Accordion, AccordionDetails, AccordionSummary, Alert, Box, Stack, Typography } from '@mui/material'
import ExpandMoreIcon from '@mui/icons-material/ExpandMore'
import type { RecordingStatus } from '../types/api'

function diagnosticNumber(value: number | null | undefined, digits = 0, unit = ''): string {
  return typeof value === 'number' && Number.isFinite(value) ? `${value.toFixed(digits)}${unit}` : '—'
}

const formatNames = { raw: 'RAW без сжатия', avi: 'AVI', mkv: 'MKV (FFV1)', png: 'PNG' }

export function RecordingDiagnostics({ status }: { status: RecordingStatus }) {
  const diagnostics = status.diagnostics
  const native = diagnostics?.stream_statistics
  const captureTime = status.capture_elapsed_s ?? diagnostics?.capture_elapsed_s
  const processingTime = status.processing_elapsed_s ?? diagnostics?.processing_elapsed_s
  const main = [
    ['FPS камеры', diagnosticNumber(diagnostics?.camera_fps, 1)],
    ['FPS записи', diagnosticNumber(diagnostics?.writer_fps, 1)],
    ['Получено кадров', diagnosticNumber(diagnostics?.delivered_frames)],
    [diagnostics ? 'Записано кадров' : 'Кадров (старый статус)', diagnosticNumber(diagnostics ? diagnostics.written_frames : status.frame_count)],
    ['Очередь', `${diagnosticNumber(diagnostics?.io_queue_depth)} / ${diagnosticNumber(diagnostics?.queue_capacity)}`],
    ['Пропуски, не менее', diagnosticNumber(diagnostics?.dropped_frames)],
    ['Время съёмки', diagnosticNumber(captureTime, 1, ' с')],
    ['Завершение и обработка', diagnosticNumber(processingTime, 1, ' с')],
  ]
  const details = [
    ['Backend', diagnostics?.backend ?? '—'],
    ['Получение кадров', diagnostics?.acquisition ?? '—'],
    ['Запрошено FPS', diagnosticNumber(diagnostics?.requested_fps, 1)],
    ['FPS в настройках камеры', diagnosticNumber(diagnostics?.actual_fps, 1)],
    ['FPS по времени устройства', diagnosticNumber(diagnostics?.device_fps, 1)],
    ['Кодек', diagnostics?.actual_codec ?? '—'],
    ['Размещение пикселей', diagnostics?.pixel_layout ?? '—'],
    ['Размер кадра', diagnosticNumber(diagnostics?.frame_bytes == null ? null : diagnostics.frame_bytes / 1024 / 1024, 2, ' МиБ')],
    ['Буферы камеры', diagnosticNumber(diagnostics?.native_pool_size)],
    ['Пик очереди', diagnosticNumber(diagnostics?.io_queue_peak)],
    ['Разрывы нумерации', diagnosticNumber(diagnostics?.frame_number_gaps)],
    ['Пропуски записи', diagnosticNumber(diagnostics?.io_dropped_frames)],
    ['Запись кадра, среднее', diagnosticNumber(diagnostics?.write_ms_avg, 2, ' мс')],
    ['Запись кадра, p95', diagnosticNumber(diagnostics?.write_ms_p95, 2, ' мс')],
    ['Запись кадра, максимум', diagnosticNumber(diagnostics?.write_ms_max, 2, ' мс')],
    ['Дозапись очереди', diagnosticNumber(diagnostics?.drain_elapsed_s, 2, ' с')],
    ['Закрытие файла', diagnosticNumber(diagnostics?.close_elapsed_s, 2, ' с')],
    ['Счётчик потока', diagnosticNumber(native?.delivered)],
    ['Ошибки передачи', diagnosticNumber(native?.transmission_errors)],
    ['Нехватка буферов', diagnosticNumber(native?.underruns)],
    ['Игнорировано потоком', diagnosticNumber(native?.ignored)],
  ]
  const warnings = [...new Set((diagnostics?.warnings ?? []).filter((value) => value.trim()))]
  const nonzero = (value: number | null | undefined): value is number => typeof value === 'number' && Number.isFinite(value) && value > 0
  if (nonzero(diagnostics?.dropped_frames)) warnings.push(`Пропущено не менее ${diagnostics.dropped_frames} кадров.`)
  for (const [label, value] of [
    ['Ошибки передачи', native?.transmission_errors], ['Нехватка буферов', native?.underruns],
    ['Игнорировано потоком', native?.ignored],
  ] as const) {
    if (nonzero(value)) warnings.push(`${label}: ${value}.`)
  }

  return (
    <Stack spacing={2}>
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: 'repeat(2, minmax(0, 1fr))', md: 'repeat(4, minmax(0, 1fr))' }, gap: 2 }}>
        {main.map(([label, value]) => <Box key={label}>
          <Typography variant="body2" color="text.secondary">{label}</Typography>
          <Typography variant="h6">{value}</Typography>
        </Box>)}
      </Box>
      <Typography variant="body2">Формат: {diagnostics?.actual_format ? formatNames[diagnostics.actual_format] : '—'}</Typography>
      {!diagnostics && <Typography variant="caption" color="text.secondary">Подробные показатели недоступны для этой записи.</Typography>}
      {warnings.map((warning) => <Alert severity="warning" key={warning}>{warning}</Alert>)}
      <Accordion disableGutters>
        <AccordionSummary expandIcon={<ExpandMoreIcon />} aria-controls="recording-diagnostics-details" id="recording-diagnostics-summary">
          <Typography>Диагностика записи</Typography>
        </AccordionSummary>
        <AccordionDetails>
          <Box component="dl" sx={{ display: 'grid', gridTemplateColumns: { xs: 'minmax(0, 1fr) auto', md: 'minmax(0, 1fr) auto minmax(0, 1fr) auto' }, gap: 1, m: 0 }}>
            {details.map(([label, value]) => <Box key={label} sx={{ display: 'contents' }}>
              <Typography component="dt" variant="body2" color="text.secondary">{label}</Typography>
              <Typography component="dd" variant="body2" sx={{ m: 0, overflowWrap: 'anywhere', maxWidth: 240 }}>{value}</Typography>
            </Box>)}
          </Box>
        </AccordionDetails>
      </Accordion>
    </Stack>
  )
}
