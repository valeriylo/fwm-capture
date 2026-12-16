import { Box, Button, FormControl, InputLabel, MenuItem, Select, Stack, TextField, Typography } from '@mui/material'
import { useState } from 'react'
import { PIXEL_FORMAT_OPTIONS, RECORDING_FPS_MODES, SCAN_BINNING_OPTIONS, fpsFromMode } from '../../constants/capture'
import type { BinningId, ScanWorkflow } from '../../hooks/useScanWorkflow'
import { MONO_FONT } from '../../theme'

const SOURCE_LABELS = {
  auto: { label: 'из автонастройки', color: 'text.secondary' },
  manual: { label: 'изменены вручную', color: 'warning.main' },
  dark: { label: 'как у тёмного кадра', color: 'text.secondary' },
  default: { label: 'по умолчанию — нужна автонастройка', color: 'text.secondary' },
} as const

function Row({ name, value }: { name: string; value: string }) {
  return (
    <Box sx={{ display: 'flex', justifyContent: 'space-between', gap: 1.5, py: 0.5, borderBottom: '1px dashed', borderColor: 'divider' }}>
      <Typography variant="body2" color="text.secondary">{name}</Typography>
      <Typography variant="body2" sx={{ fontFamily: MONO_FONT, textAlign: 'right' }}>{value}</Typography>
    </Box>
  )
}

/**
 * Right pane of the scan page: what the next dark frame and scan record with.
 *
 * Read-only by default, filled by auto-setup; «Изменить» opens the fields
 * (the rig parameters stay hidden but can be overridden). Each value is shown
 * here only; the steps refer to it instead of repeating it.
 */
export function AcquisitionInspector({ flow }: { flow: ScanWorkflow }) {
  const [editing, setEditing] = useState(false)
  const { settings, source, editSettings, plan, laser, stageProfile } = flow
  const locked = flow.scanOpen || flow.darkRunning || flow.autoSetupRunning
  const binning = SCAN_BINNING_OPTIONS.find((item) => item.id === settings.binningId) ?? SCAN_BINNING_OPTIONS[0]
  const sourceInfo = SOURCE_LABELS[source]
  const roi = settings.roi
  const rows = laser?.derived.rows_for_range
  const pixelMm = stageProfile?.mm_per_pixel ? stageProfile.mm_per_pixel * binning.horizontal : null
  const planned = source === 'auto' ? plan : null

  return (
    <Stack spacing={2} component="aside" aria-label="Параметры съёмки">
      <Stack direction="row" spacing={1} sx={{ alignItems: 'flex-start' }}>
        <Box sx={{ flex: 1, minWidth: 0 }}>
          <Typography variant="subtitle2" component="h2">Параметры съёмки</Typography>
          <Typography variant="caption" sx={{ color: sourceInfo.color }}>{sourceInfo.label}</Typography>
        </Box>
        <Button size="small" onClick={() => setEditing(!editing)} disabled={locked && !editing} sx={{ flex: 'none', mt: -0.5 }}>
          {editing ? 'Готово' : 'Изменить'}
        </Button>
      </Stack>

      {!editing ? (
        <Box>
          <Row name="Экспозиция" value={`${(settings.exposureUs / 1000).toFixed(1)} мс`} />
          <Row name="Усиление" value={`${settings.gainDb.toFixed(1)} дБ`} />
          <Row name="Частота кадров" value={`${fpsFromMode(settings.mode)} fps`} />
          <Row name="Биннинг" value={`${binning.horizontal} × ${binning.vertical}`} />
          <Row name="Разрядность" value={settings.pixelFormat === 'mono16' ? '16 бит' : '8 бит, MJPEG'} />
          {pixelMm != null && <Row name="Пиксель" value={`${pixelMm.toFixed(3)} мм`} />}
          {planned?.expected_lines != null && <Row name="Строк в проходе" value={String(planned.expected_lines)} />}
          {planned?.expected_duration_s != null && <Row name="Длительность" value={`${planned.expected_duration_s.toFixed(1)} с`} />}
          {planned?.stage_speed != null && <Row name="Скорость слайдера" value={`${planned.stage_speed} ед./с`} />}
          <Row name="Имя файла" value={flow.outputName ?? '—'} />
        </Box>
      ) : (
        <Stack spacing={1.5}>
          <TextField size="small" label="Экспозиция, мс" type="number" value={settings.exposureUs / 1000}
            onChange={(event) => editSettings({ exposureUs: Math.round(Number(event.target.value) * 1000) })} disabled={locked} />
          <TextField size="small" label="Усиление, дБ" type="number" value={settings.gainDb}
            onChange={(event) => editSettings({ gainDb: Number(event.target.value) })} disabled={locked} />
          <FormControl size="small" fullWidth>
            <InputLabel>Частота кадров</InputLabel>
            <Select label="Частота кадров" value={settings.mode} onChange={(event) => editSettings({ mode: event.target.value })} disabled={locked}>
              {RECORDING_FPS_MODES.map((option) => <MenuItem key={option.id} value={option.id}>{option.label}</MenuItem>)}
              {!RECORDING_FPS_MODES.some((option) => option.id === settings.mode) && (
                <MenuItem value={settings.mode}>{fpsFromMode(settings.mode)} fps (автонастройка)</MenuItem>
              )}
            </Select>
          </FormControl>
          <FormControl size="small" fullWidth>
            <InputLabel>Биннинг</InputLabel>
            <Select label="Биннинг" value={settings.binningId} onChange={(event) => editSettings({ binningId: event.target.value as BinningId })} disabled={locked}>
              {SCAN_BINNING_OPTIONS.map((option) => <MenuItem key={option.id} value={option.id}>{option.label}</MenuItem>)}
            </Select>
          </FormControl>
          <FormControl size="small" fullWidth>
            <InputLabel>Разрядность</InputLabel>
            <Select label="Разрядность" value={settings.pixelFormat} onChange={(event) => editSettings({ pixelFormat: event.target.value as 'mono8' | 'mono16' })} disabled={locked}>
              {PIXEL_FORMAT_OPTIONS.map((option) => <MenuItem key={option.id} value={option.id}>{option.label}</MenuItem>)}
            </Select>
          </FormControl>
          <TextField size="small" label="Имя файла" value={flow.outputNameDraft}
            onChange={(event) => flow.setOutputName(event.target.value)} disabled={locked}
            helperText="Не меняет параметры съёмки. Пусто — следующее свободное имя." />
          {!planned && (
            <TextField size="small" label="Длительность прохода, с (пусто — до «Стоп»)" type="number"
              value={settings.maxDurationS ?? ''} disabled={locked}
              onChange={(event) => editSettings({ maxDurationS: event.target.value === '' ? null : Number(event.target.value) })} />
          )}

          <Typography variant="caption" color="text.secondary" sx={{ pt: 1 }}>
            Область сенсора (полное разрешение). По умолчанию — полоса 400–1000 нм из лазерной калибровки.
          </Typography>
          <Box sx={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 1 }}>
            {(['x', 'y', 'width', 'height'] as const).map((key) => (
              <TextField key={key} size="small" type="number" label={{ x: 'X', y: 'Y', width: 'Ширина', height: 'Высота' }[key]}
                value={roi?.[key] ?? ''} disabled={locked || !roi}
                onChange={(event) => roi && editSettings({ roi: { ...roi, [key]: Number(event.target.value) } })} />
            ))}
          </Box>
          <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap', rowGap: 1 }}>
            {laser && (
              <Button size="small" disabled={locked} onClick={() => editSettings({ roi: laser.derived.recommended_capture_roi })}>
                ROI из калибровки
              </Button>
            )}
            <Button size="small" disabled={locked} onClick={() => editSettings({ roi: roi ? null : laser?.derived.recommended_capture_roi ?? { x: 0, y: 0, width: 2048, height: 1536 } })}>
              {roi ? 'Весь кадр' : 'Задать ROI'}
            </Button>
            {plan && source === 'manual' && (
              <Button size="small" disabled={locked} onClick={flow.restorePlan}>Вернуть автонастройку</Button>
            )}
          </Stack>
          {plan && source === 'manual' && (
            <Typography variant="caption" color="warning.main">
              Изменено после автонастройки: скорость слайдера и число строк из плана не используются, проход идёт до «Стоп» или заданной длительности. Тёмный кадр нужен с этими же настройками.
            </Typography>
          )}
        </Stack>
      )}

      {rows && roi && (
        <Typography variant="caption" color="text.secondary">
          Строки сенсора {roi.y}–{roi.y + roi.height}; спектр 400–1000 нм — строки {Math.round(rows[0])}–{Math.round(rows[1])}.
        </Typography>
      )}
    </Stack>
  )
}
