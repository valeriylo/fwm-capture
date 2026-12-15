import CheckIcon from '@mui/icons-material/Check'
import { Alert, Box, Button, LinearProgress, Slider, Stack, Typography } from '@mui/material'
import { useState } from 'react'
import { useFocusMetric } from '../../hooks/useFocusMetric'
import { usePreviewStream } from '../../hooks/usePreviewStream'
import type { RigHardware } from '../../hooks/useRigHardware'
import type { ScanWorkflow } from '../../hooks/useScanWorkflow'
import { MONO_FONT } from '../../theme'
import { PreviewCard } from '../PreviewCard'
import { CameraPanel } from '../rig/CameraPanel'
import { SliderConnectPanel } from '../rig/SliderConnectPanel'
import { SliderPointsPanel } from '../rig/SliderPointsPanel'
import { Panel } from './StepFrame'

/** Step 1: camera and slider (components/rig/*, shared with «Установка → Оборудование»). */
export function HardwareStep({ hw }: { hw: RigHardware }) {
  return (
    <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', lg: '1fr 1fr' }, gap: 2 }}>
      <Panel title="Камера"><CameraPanel hw={hw} /></Panel>
      <Panel title="Слайдер"><SliderConnectPanel hw={hw} /></Panel>
    </Box>
  )
}

function ConfirmButton({ done, onConfirm, label }: { done: boolean; onConfirm: () => void; label: string }) {
  return (
    <Box>
      <Button variant={done ? 'outlined' : 'contained'} startIcon={done ? <CheckIcon /> : undefined} onClick={onConfirm}>
        {done ? `${label} — отмечено` : label}
      </Button>
    </Box>
  )
}

/** Step 2: objects and the PTFE panel. Nothing to measure: the operator confirms. */
export function SceneStep({ flow }: { flow: ScanWorkflow }) {
  return (
    <Stack spacing={2}>
      <Panel>
        <Box component="ul" sx={{ m: 0, pl: 2.5, '& li': { mb: 1 } }}>
          <li>
            <b>Объекты</b> — под щелью, в пределах хода A↔B. Во время скана ничего не должно сдвигаться.
          </li>
          <li>
            <b>PTFE-панель</b> — поперёк хода, на всю ширину щели, в начале или в конце прохода, полосой не уже
            1 см вдоль хода. По строкам, где щель видит только PTFE, сборка переводит скан в отражение (шаг 8).
          </li>
          <li>
            <b>Свет</b> — лампа прогрета, на PTFE нет бликов и теней. Свет не меняется до конца сессии: тёмный кадр
            и автонастройка рассчитаны на него.
          </li>
        </Box>
      </Panel>
      <ConfirmButton done={!!flow.checks.scene} onConfirm={() => flow.confirm('scene', !flow.checks.scene)} label="Сцена готова" />
    </Stack>
  )
}

/** Step 3: jog the slider, set A and B (components/rig/SliderPointsPanel). */
export function RangeStep({ hw }: { hw: RigHardware }) {
  return <Panel><SliderPointsPanel hw={hw} /></Panel>
}

/**
 * Step 4: focus and aperture on the live preview.
 *
 * The preview runs only while this step is open. Its exposure is a preview
 * setting, not the scan's: auto-setup sets the scan exposure in step 5.
 * Sharpness (utils/focusMetric.ts) is shown against the best value seen, so
 * the operator turns the focus ring to the peak; the peak level guides the
 * aperture.
 */
export function FocusStep({ flow }: { flow: ScanWorkflow }) {
  const { settings } = flow
  const [exposureMs, setExposureMs] = useState(() => Math.round(settings.exposureUs / 1000))
  const { imgRef, statistics, error } = usePreviewStream(flow.cameraFree, {
    mode: settings.mode,
    pixelFormat: 'mono8',
    exposureUs: exposureMs * 1000,
    gainDb: settings.gainDb,
    binning: flow.cameraSettings.binning,
    roi: settings.roi,
  })
  const focus = useFocusMetric(imgRef, flow.cameraFree)
  const relative = focus.value != null && focus.best ? focus.value / focus.best : null
  const peak = statistics?.max != null ? (statistics.raw_max ?? statistics.max) / 255 : null
  const clipped = statistics?.raw_near_clipped_pixels ?? 0

  if (!flow.cameraConnected) {
    return <Alert severity="info">Подключите камеру (шаг «Оборудование»): превью нужно для фокуса.</Alert>
  }
  return (
    <Stack spacing={2}>
      {!flow.cameraFree && <Alert severity="info">Камера занята другой операцией. Превью — после её завершения.</Alert>}
      {error && <Alert severity="warning">{error}</Alert>}
      <PreviewCard imgRef={imgRef} placeholder={flow.cameraFree ? null : 'Камера занята'} />
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', md: '1fr 1fr' }, gap: 2 }}>
        <Panel title="Фокус" action={<Button size="small" onClick={focus.reset} disabled={focus.best == null}>Сбросить</Button>}>
          <Stack spacing={1}>
            <Typography sx={{ fontFamily: MONO_FONT, fontSize: 22 }}>
              {relative != null ? `${Math.round(relative * 100)} %` : '—'}
              <Typography component="span" variant="body2" color="text.secondary" sx={{ ml: 1 }}>от лучшего</Typography>
            </Typography>
            <LinearProgress variant="determinate" value={relative != null ? Math.min(100, relative * 100) : 0}
              color={relative != null && relative > 0.95 ? 'success' : 'primary'} />
            <Typography variant="caption" color="text.secondary">
              Резкость деталей вдоль щели. Медленно поверните кольцо фокуса через максимум и вернитесь к нему: 100 % —
              лучшее значение с последнего сброса. Сбросьте после смены сцены или диафрагмы.
            </Typography>
          </Stack>
        </Panel>
        <Panel title="Свет и диафрагма">
          <Stack spacing={1}>
            <Typography sx={{ fontFamily: MONO_FONT, fontSize: 22 }}>
              {peak != null ? `${Math.round(peak * 100)} %` : '—'}
              <Typography component="span" variant="body2" color="text.secondary" sx={{ ml: 1 }}>пик кадра</Typography>
            </Typography>
            <Stack direction="row" spacing={2} sx={{ alignItems: 'center' }}>
              <Typography variant="body2" color="text.secondary" sx={{ whiteSpace: 'nowrap' }}>Экспозиция превью</Typography>
              <Slider size="small" min={1} max={500} value={exposureMs} onChange={(_event, value) => setExposureMs(value as number)}
                valueLabelDisplay="auto" valueLabelFormat={(value) => `${value} мс`} aria-label="Экспозиция превью" />
              <Typography sx={{ fontFamily: MONO_FONT, minWidth: 64, textAlign: 'right' }}>{exposureMs} мс</Typography>
            </Stack>
            {clipped > 0 && <Alert severity="warning">Пересвет: {clipped} пикс. Прикройте диафрагму или уменьшите экспозицию превью.</Alert>}
            <Typography variant="caption" color="text.secondary">
              Только для превью: экспозицию скана подберёт автонастройка. Диафрагму выбирают по резкости и свету: если
              пик ниже 30 % при 200 мс — откройте её; глубже прикрытая даёт больше глубины резкости, но меньше света.
            </Typography>
          </Stack>
        </Panel>
      </Box>
      <ConfirmButton done={!!flow.checks.focus} onConfirm={() => flow.confirm('focus', !flow.checks.focus)} label="Фокус и диафрагма проверены" />
    </Stack>
  )
}
