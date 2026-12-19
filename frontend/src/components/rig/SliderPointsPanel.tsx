import { useQuery } from '@tanstack/react-query'
import { api } from '../../api/client'
import { distanceLabel, numberRu, timeLabel } from '../../utils/passEstimate'
import ChevronLeftIcon from '@mui/icons-material/ChevronLeft'
import ChevronRightIcon from '@mui/icons-material/ChevronRight'
import { Alert, Box, Button, Stack, ToggleButton, ToggleButtonGroup, Typography, useTheme } from '@mui/material'
import { JOG_SPEEDS } from '../../hooks/useRigHardware'
import type { JogSpeedId, RigHardware } from '../../hooks/useRigHardware'
import type { SliderStatus, StageProfile } from '../../types/api'
import { MONO_FONT } from '../../theme'
import { Panel } from '../scan/StepFrame'

/** Jogging, coordinate, start and end points (point_a/point_b; moved from pages/ConnectionPage.tsx: SliderSetup). */
export function SliderPointsPanel({ hw }: { hw: RigHardware }) {
  const status = hw.sliderStatus
  const { data: profile } = useQuery({
    queryKey: ['stage-profile', status?.device_id], queryFn: api.getStageProfile, enabled: !!status?.connected,
  })
  if (!status?.connected) return <Alert severity="info">Слайдер не подключён (шаг «Оборудование»).</Alert>
  return (
    <SliderPoints
      status={status}
      profile={profile}
      sliderError={hw.sliderError}
      onConfirm={() => hw.confirmPoints.mutate()}
      pointPending={hw.setPoint.isPending}
      gotoPending={hw.gotoPoint.isPending}
      jogSpeedId={hw.jogSpeedId}
      onJogSpeedChange={hw.setJogSpeedId}
      onGoto={(point) => hw.gotoPoint.mutate(point)}
      onStartJog={hw.startJog}
      onStopJog={() => hw.stopJog()}
      onEmergencyStop={() => hw.stopJog(true)}
      onSetPoint={(point) => hw.setPoint.mutate(point)}
    />
  )
}

interface SliderPointsProps {
  status: SliderStatus
  profile?: StageProfile
  sliderError: string | null
  onConfirm: () => void
  pointPending: boolean
  gotoPending: boolean
  jogSpeedId: JogSpeedId
  onJogSpeedChange: (id: JogSpeedId) => void
  onGoto: (point: 'a' | 'b') => void
  onStartJog: (direction: 'left' | 'right') => void
  onStopJog: () => void
  onEmergencyStop: () => void
  onSetPoint: (point: 'a' | 'b') => void
}

function SliderPoints({
  status, profile, sliderError, onConfirm,
  pointPending,
  gotoPending,
  jogSpeedId,
  onJogSpeedChange,
  onGoto,
  onStartJog,
  onStopJog,
  onEmergencyStop,
  onSetPoint,
}: SliderPointsProps) {
  // B may lie on either side of A; the pass direction is recorded in metadata.
  const canSetB =
    status.point_a != null && status.coordinate != null && Math.abs(status.coordinate - status.point_a) >= 20
  const movementReady = status.control_available && !status.error && !status.motion_active
  const restoredOutside =
    status.coordinate != null &&
    status.point_a != null &&
    status.point_b != null &&
    (status.coordinate < Math.min(status.point_a, status.point_b) - 20 ||
      status.coordinate > Math.max(status.point_a, status.point_b) + 20)

  const restored = !!status.points_restored_at && status.point_a != null
  const span = status.point_a != null && status.point_b != null ? Math.abs(status.point_b - status.point_a) : null
  const gotoBlocked = !movementReady || gotoPending || status.jogging || restored
  const scale = profile?.mm_per_unit
  const distance = span && scale ? distanceLabel(span * scale) : null
  const offset = scale && status.coordinate != null && status.point_a != null
    ? distanceLabel(Math.abs(status.coordinate - status.point_a) * scale) : null
  const ratio = profile?.velocity_ratio ?? 1
  const destination = status.motion_target === status.point_a ? 'началу' : status.motion_target === status.point_b ? 'концу' : null

  const pointColumn = (point: 'a' | 'b') => {
    const value = point === 'a' ? status.point_a : status.point_b
    const name = point === 'a' ? 'начало' : 'конец'
    const primary = point === 'a' ? status.point_a == null : status.point_a != null && status.point_b == null
    return (
      <Stack spacing={1} sx={{ minWidth: 0 }}>
        <Stack direction="row" spacing={1} sx={{ alignItems: 'baseline' }}>
          <Typography sx={{ fontWeight: 600 }}>{point === 'a' ? 'Начало' : 'Конец'}</Typography>
          <Typography sx={{ fontFamily: MONO_FONT, color: value == null ? 'text.secondary' : 'text.primary' }}>
            {value == null ? (point === 'a' ? 'не задано' : 'не задан') : point === 'a' ? 'задано' : distance ? `≈ ${distance} от начала` : 'задан'}
          </Typography>
        </Stack>
        <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: 'wrap' }}>
          <Button size="small" variant={primary ? 'contained' : 'outlined'} onClick={() => onSetPoint(point)}
            disabled={point === 'a'
              ? !movementReady || status.coordinate == null || pointPending || status.jogging
              : restored || !movementReady || !canSetB || pointPending || status.jogging}>
            {value == null ? `Задать ${name} здесь` : `Перенести ${name} сюда`}
          </Button>
          {status.points_ready && (
            <Button size="small" onClick={() => onGoto(point)} disabled={gotoBlocked}>Перейти к {point === 'a' ? 'началу' : 'концу'}</Button>
          )}
        </Stack>
      </Stack>
    )
  }

  return (
    <Stack spacing={2.5}>
      {sliderError && <Alert severity="error">{sliderError}</Alert>}
      {status.error && <Alert severity="warning">{status.error}</Alert>}
      {status.motion_active && (
        <Alert severity="info">
          Слайдер выполняет автоматическое перемещение{destination ? ` к ${destination}` : ''}.
          Ручное управление заблокировано; СТОП доступен.
        </Alert>
      )}
      {!status.status_ready && (
        <Alert severity="info">
          Связь Bluetooth сохранена, но координата ещё не получена. Движение заблокировано; СТОП доступен.
        </Alert>
      )}
      {/* Before any button that moves to the start or end: restored points may be off. */}
      {restored && (
        <Alert severity="warning">
          Начало и конец восстановлены из прошлой сессии ({formatSavedAt(status.points_restored_at!)}) и не проверены.
          {restoredOutside ? ' Каретка сейчас за пределами съёмки.' : ''} Если мотор выключали или каретку двигали руками, задайте обе точки заново.
          {status.points_ready && <Box sx={{ mt: 1 }}><Button size="small" variant="outlined" color="inherit"
            disabled={!movementReady || status.jogging} onClick={onConfirm}>Точки проверены · без движения</Button></Box>}
        </Alert>
      )}

      {status.point_a != null && status.point_b != null && (
        <PassRail a={status.point_a} b={status.point_b} carriage={status.coordinate} distance={distance} />
      )}

      <Panel>
        <Stack spacing={2}>
          <Stack direction="row" spacing={1} useFlexGap sx={{ alignItems: 'center', flexWrap: 'wrap' }}>
            <Typography variant="body2" color="text.secondary">Каретка</Typography>
            <Typography sx={{ fontFamily: MONO_FONT, minWidth: 96 }}>{offset ? `≈ ${offset} от начала` : status.jogging ? 'в движении' : '—'}</Typography>
            <Box sx={{ flex: 1 }} />
            <ToggleButtonGroup size="small" exclusive value={jogSpeedId} disabled={status.jogging}
              onChange={(_event, value) => value && onJogSpeedChange(value)} aria-label="Скорость стрелок">
              {JOG_SPEEDS.map((item) => (
                <ToggleButton key={item.id} value={item.id} sx={{ px: 1.25, flexDirection: 'column', lineHeight: 1.45 }}>
                  {item.label}
                  {scale && <Typography variant="caption">{numberRu(item.speed * ratio * scale, 2)} мм/с</Typography>}
                  {span && <Typography variant="caption">≈ {timeLabel(span / (item.speed * ratio))}</Typography>}
                </ToggleButton>
              ))}
            </ToggleButtonGroup>
          </Stack>
          <Stack direction="row" spacing={1.5}>
            {(['left', 'right'] as const).map((direction) => (
              <Button key={direction} fullWidth variant="outlined" size="large"
                startIcon={direction === 'left' ? <ChevronLeftIcon /> : undefined}
                endIcon={direction === 'right' ? <ChevronRightIcon /> : undefined}
                onPointerDown={(event) => {
                  event.preventDefault()
                  event.currentTarget.setPointerCapture(event.pointerId)
                  onStartJog(direction)
                }}
                onPointerUp={() => onStopJog()}
                onPointerCancel={() => onStopJog()}
                onLostPointerCapture={() => onStopJog()}
                onContextMenu={(event) => event.preventDefault()}
                disabled={!movementReady}
                sx={{ minHeight: 72, touchAction: 'none', fontSize: 16 }}>
                {direction === 'left' ? 'Влево' : 'Вправо'}
              </Button>
            ))}
            <Button variant="contained" color="error" size="large" onClick={onEmergencyStop}
              sx={{ minHeight: 72, minWidth: 112, fontWeight: 700, flex: 'none' }}>
              СТОП
            </Button>
          </Stack>
          <Typography variant="caption" color="text.secondary">
            Удерживайте стрелку для движения, отпустите для остановки. Время под кнопками — оценка ручного прохода от начала до конца.
            Скорость записи рассчитывается отдельно при автонастройке.
            {!scale && ' Для расстояния в см откалибруйте масштаб по карте.'}
          </Typography>
        </Stack>
      </Panel>

      <Panel>
        <Stack spacing={1.5}>
          <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: '1fr 1fr' }, gap: 2 }}>
            {pointColumn('a')}
            {pointColumn('b')}
          </Box>
          <Typography variant="caption" color="text.secondary">
            {status.points_ready
              ? 'Новое начало сбрасывает конец. Съёмка возможна в обе стороны.'
              : status.point_a == null
                ? 'Подведите каретку к краю объекта, с которого начнётся съёмка, и задайте начало.'
                : 'Подведите каретку к другому краю объекта и задайте конец. Новое начало сбрасывает конец.'}
          </Typography>
        </Stack>
      </Panel>
    </Stack>
  )
}

/**
 * The pass drawn from start to end (direction-agnostic: the start is always on the left,
 * whichever way the coordinate grows), with the carriage on it. Outside
 * the pass the carriage is pinned to the edge and marked.
 */
function PassRail({ a, b, carriage, distance }: { a: number; b: number; carriage: number | null; distance: string | null }) {
  const theme = useTheme()
  const length = b - a
  const at = carriage == null || length === 0 ? null : (carriage - a) / length
  const outside = at != null && (at < -0.01 || at > 1.01)
  const left = at == null ? null : Math.max(0, Math.min(1, at)) * 100
  return (
    <Box role="img" aria-label={`Проход от начала до конца ${distance ?? ''}`}>
      <Box sx={{ position: 'relative', height: 28, mx: 1 }}>
        <Box sx={{ position: 'absolute', left: 0, right: 0, top: 13, height: 2, bgcolor: 'divider' }} />
        <Box sx={{ position: 'absolute', left: 0, right: 0, top: 12, height: 4, borderRadius: 2, bgcolor: 'primary.main', opacity: 0.45 }} />
        {[0, 100].map((x) => (
          <Box key={x} sx={{ position: 'absolute', left: `${x}%`, top: 6, width: 2, height: 16, ml: '-1px', bgcolor: 'primary.main' }} />
        ))}
        {left != null && (
          <Box sx={{ position: 'absolute', left: `${left}%`, top: 4, width: 20, height: 20, ml: '-10px', borderRadius: '50%',
            bgcolor: outside ? theme.palette.warning.main : theme.palette.text.primary,
            border: `3px solid ${theme.palette.background.default}` }} />
        )}
      </Box>
      <Stack direction="row" sx={{ fontFamily: MONO_FONT, fontSize: 12, color: 'text.secondary', mt: 0.5 }}>
        <Box component="span">Начало</Box>
        <Box component="span" sx={{ flex: 1, textAlign: 'center', color: outside ? 'warning.main' : 'text.secondary' }}>
          {distance && `≈ ${distance} · `}{left == null ? 'начало → конец' : outside ? 'каретка вне прохода' : `пройдено ${Math.round(left)} %`}
        </Box>
        <Box component="span">Конец</Box>
      </Stack>
    </Box>
  )
}

function formatSavedAt(value: string): string {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('ru-RU', { dateStyle: 'short', timeStyle: 'short' })
}
