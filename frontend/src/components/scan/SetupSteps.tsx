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

/** Top view. The travelling slit and the reference are parallel. */
function SceneDiagram() {
  return (
    <Box component="svg" role="img" aria-label="Вид сверху. Слайдер едет от начала к концу съёмки. Белая полоса перекрывает всю ширину поля перед образцами."
      viewBox="0 0 560 244" sx={{ width: '100%', maxWidth: 680, display: 'block', mx: 'auto', fontSize: 14 }}>
      <rect x="40" y="48" width="480" height="156" rx="10" fill="#192230" />
      <g fill="currentColor" fontWeight="600">
        <text x="40" y="33">Начало</text>
        <text x="520" y="33" textAnchor="end">Конец</text>
        <text x="280" y="19" textAnchor="middle">Ход каретки</text>
      </g>
      <path stroke="currentColor" strokeWidth="1.5" d="M104 28H462m-7 -5 7 5-7 5" fill="none" />
      <rect x="78" y="41" width="80" height="170" fill="white" stroke="#9da6b4" rx="3"/>
      <rect x="85" y="49" width="66" height="154" stroke="#00965e" strokeWidth="2" strokeDasharray="5 3" fill="#3fcf8e" fillOpacity=".16" />
      <path d="M40 57H520M40 195H520" stroke="#a7afbf" fill="none" strokeDasharray="5 5" />
      <g fill="#6ad3fc" textAnchor="middle">
        <path stroke="#6ad3fc" strokeWidth="2.5" d="M230 57V195m-6 -138h12m-12 138h12" />
        <text x="230" y="234" fill="currentColor">Щель</text>
      </g>
      <g transform="translate(337 123) rotate(-32)">
        <path d="M-53 0 Q-14 -54 49 0 Q-10 52 -53 0" fill="#5cba87" />
        <path d="M-66 0H38M-21 0l17 -17M-21 0l17 16M3 0l12 -12M3 0l12 12" fill="none" stroke="#24634b" strokeWidth="3" />
      </g>
      <circle cx="439" cy="111" r="29" fill="#e77152" />
      <path d="m439 92 6 10 11 3-12 3-5 9-4-9-11-3 11-3Z" fill="#50854c" />
      <circle cx="424" cy="158" r="16" fill="#e4a24f" />
      <g fill="currentColor" textAnchor="middle">
        <text x="118" y="234">Белый эталон</text>
        <text x="382" y="234">Образцы</text>
      </g>
    </Box>
  )
}

export function SceneStep({ flow }: { flow: ScanWorkflow }) {
  const width = flow.stageProfile?.mm_per_pixel
  const line = width && width * (flow.cameraSettings.binning?.horizontal ?? 1)
  const field = width && width * (flow.settings.roi?.width ?? 2048)
  return (
    <Stack spacing={2}>
      <Panel title="Вид сверху">
        <SceneDiagram />
        <Box component="ul" sx={{ mt: 2, mb: 0, pl: 2.5, '& li': { mb: 1, typography: 'body2' } }}>
          <li>
            <b>Белый эталон</b> положите у начала или конца съёмки поперёк движения на всю ширину поля
            {field ? ` (около ${(field / 10).toLocaleString('ru-RU', { maximumFractionDigits: 1 })} см)` : ''}.
            Подойдёт чистая матовая пластина из фторопласта или Spectralon.
          </li>
          <li>
            Оставьте вдоль хода запас не менее {line ? Math.max(1, Math.ceil(20 * line / 10)) : 1} см.
            Для расчёта КСЯ нужно хотя бы 20 чистых пикселей на каждую точку щели.
            Если эталон уже поля, при сборке придётся обрезать края куба.
          </li>
          <li>
            <b>Образцы и эталон</b> должны быть на одной высоте. Прогрейте лампу, уберите блики и тени.
            Проверьте равномерность света на всём пути и не двигайте сцену до конца записи.
          </li>
        </Box>
      </Panel>
      <ConfirmButton done={!!flow.checks.scene} onConfirm={() => flow.confirm('scene', !flow.checks.scene)} label="Сцена готова" />
    </Stack>
  )
}

/** Step 3: jog the slider, set the start and end of the scan (components/rig/SliderPointsPanel). */
export function RangeStep({ hw }: { hw: RigHardware }) {
  return <SliderPointsPanel hw={hw} />
}

/**
 * Preview exposure in thirds of a stop around a default in the middle of the
 * slider: −3…+3 EV is 12.5…800 ms. 100 ms because 15 ms (the scan default
 * before auto-setup) left the preview dark under the rig's lamp.
 */
const PREVIEW_EXPOSURE_MS = 100
const PREVIEW_EXPOSURE_THIRDS = 9
const previewExposureMs = (thirds: number) => PREVIEW_EXPOSURE_MS * 2 ** (thirds / 3)
const exposureLabel = (ms: number) => `${ms < 20 ? ms.toFixed(1).replace('.', ',') : Math.round(ms)} мс`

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
  const [exposureThirds, setExposureThirds] = useState(0)
  const exposureMs = previewExposureMs(exposureThirds)
  const { imgRef, statistics, error } = usePreviewStream(flow.cameraFree, {
    mode: settings.mode,
    pixelFormat: 'mono8',
    exposureUs: Math.round(exposureMs * 1000),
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
              <Typography variant="body2" color="text.secondary" sx={{ whiteSpace: 'nowrap' }} id="preview-exposure">Экспозиция превью</Typography>
              <Slider size="small" min={-PREVIEW_EXPOSURE_THIRDS} max={PREVIEW_EXPOSURE_THIRDS} step={1} marks={[{ value: 0 }]} track={false}
                value={exposureThirds} onChange={(_event, value) => setExposureThirds(value as number)}
                valueLabelDisplay="auto" valueLabelFormat={(value) => exposureLabel(previewExposureMs(value))}
                getAriaValueText={(value) => exposureLabel(previewExposureMs(value))} aria-labelledby="preview-exposure" />
              <Button size="small" onClick={() => setExposureThirds(0)} disabled={exposureThirds === 0}
                aria-label={`Сбросить экспозицию превью на ${exposureLabel(PREVIEW_EXPOSURE_MS)}`}
                sx={{ minWidth: 72, flex: 'none', fontFamily: MONO_FONT, justifyContent: 'flex-end' }}>
                {exposureLabel(exposureMs)}
              </Button>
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
