import ChevronLeftIcon from '@mui/icons-material/ChevronLeft'
import ChevronRightIcon from '@mui/icons-material/ChevronRight'
import { Alert, Box, Button, Stack, ToggleButton, ToggleButtonGroup, Typography, useTheme } from '@mui/material'
import { JOG_SPEEDS } from '../../hooks/useRigHardware'
import type { JogSpeedId, RigHardware } from '../../hooks/useRigHardware'
import type { SliderStatus } from '../../types/api'
import { MONO_FONT } from '../../theme'
import { Panel } from '../scan/StepFrame'

/** Jogging, coordinate, A and B (moved from pages/ConnectionPage.tsx: SliderSetup). */
export function SliderPointsPanel({ hw }: { hw: RigHardware }) {
  const status = hw.sliderStatus
  if (!status?.connected) return <Alert severity="info">Слайдер не подключён (шаг «Оборудование»).</Alert>
  return (
    <SliderPoints
      status={status}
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
  status,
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
  const gotoBlocked = !movementReady || gotoPending || status.jogging

  const pointColumn = (point: 'a' | 'b') => {
    const value = point === 'a' ? status.point_a : status.point_b
    const name = point.toUpperCase()
    const primary = point === 'a' ? status.point_a == null : status.point_a != null && status.point_b == null
    return (
      <Stack spacing={1} sx={{ minWidth: 0 }}>
        <Stack direction="row" spacing={1} sx={{ alignItems: 'baseline' }}>
          <Typography sx={{ fontWeight: 600, width: 18 }}>{name}</Typography>
          <Typography sx={{ fontFamily: MONO_FONT, color: value == null ? 'text.secondary' : 'text.primary' }}>
            {value == null ? 'не задана' : formatUnits(value)}
          </Typography>
        </Stack>
        <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: 'wrap' }}>
          <Button size="small" variant={primary ? 'contained' : 'outlined'} onClick={() => onSetPoint(point)}
            disabled={point === 'a'
              ? status.coordinate == null || pointPending || status.jogging
              : !canSetB || pointPending || status.jogging}>
            {value == null ? `Задать ${name} здесь` : `Заменить ${name} текущей`}
          </Button>
          {status.points_ready && (
            <Button size="small" onClick={() => onGoto(point)} disabled={gotoBlocked}>Перейти в {name}</Button>
          )}
        </Stack>
      </Stack>
    )
  }

  return (
    <Stack spacing={2.5}>
      {status.error && <Alert severity="warning">{status.error}</Alert>}
      {status.motion_active && (
        <Alert severity="info">
          Слайдер выполняет автоматическое перемещение{status.motion_target != null ? ` к ${formatUnits(status.motion_target)}` : ''}.
          Ручное управление заблокировано; СТОП доступен.
        </Alert>
      )}
      {!status.status_ready && (
        <Alert severity="info">
          Связь Bluetooth сохранена, но координата ещё не получена. Движение заблокировано; СТОП доступен.
        </Alert>
      )}
      {/* Before any button that moves to A or B: restored points may be off. */}
      {restored && (
        <Alert severity="warning">
          A и B восстановлены из прошлой сессии ({formatSavedAt(status.points_restored_at!)}) и не проверены.
          {restoredOutside ? ' Каретка сейчас вне A–B.' : ''} Если мотор выключали или каретку двигали руками, координаты
          могли сдвинуться: подведите каретку к началу объекта стрелками и сравните с A, прежде чем нажимать «Перейти в A/B».
        </Alert>
      )}

      {status.point_a != null && <PassRail a={status.point_a} b={status.point_b} carriage={status.coordinate} />}

      <Panel>
        <Stack spacing={2}>
          <Stack direction="row" spacing={1} useFlexGap sx={{ alignItems: 'center', flexWrap: 'wrap' }}>
            <Typography variant="body2" color="text.secondary">Каретка</Typography>
            <Typography sx={{ fontFamily: MONO_FONT, minWidth: 96 }}>{status.coordinate != null ? formatUnits(status.coordinate) : '—'}</Typography>
            <Box sx={{ flex: 1 }} />
            <ToggleButtonGroup size="small" exclusive value={jogSpeedId} disabled={status.jogging}
              onChange={(_event, value) => value && onJogSpeedChange(value)} aria-label="Скорость стрелок">
              {JOG_SPEEDS.map((item) => <ToggleButton key={item.id} value={item.id} sx={{ px: 1.25 }}>{item.label}</ToggleButton>)}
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
            Удерживайте стрелку — каретка едет, отпустите — останавливается. Если смотреть на мотор, A слева, B справа.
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
              ? `Проход ${formatUnits(span ?? 0)} ед. Новая точка A сбрасывает B.`
              : status.point_a == null
                ? 'Подведите каретку к началу объекта и задайте A.'
                : 'Подведите каретку к концу объекта и задайте B. Новая точка A сбрасывает B.'}
          </Typography>
        </Stack>
      </Panel>
    </Stack>
  )
}

/**
 * The pass drawn from A to B (direction-agnostic: A is always on the left,
 * whichever way the coordinate grows), with the carriage on it. Outside
 * the pass the carriage is pinned to the edge and marked.
 */
function PassRail({ a, b, carriage }: { a: number; b: number | null; carriage: number | null }) {
  const theme = useTheme()
  if (b == null) {
    return (
      <Typography variant="body2" color="text.secondary">
        A {formatUnits(a)}{carriage != null ? ` · каретка в ${formatUnits(Math.abs(carriage - a))} ед. от A` : ''}
      </Typography>
    )
  }
  const length = b - a
  const at = carriage == null || length === 0 ? null : (carriage - a) / length
  const outside = at != null && (at < -0.01 || at > 1.01)
  const left = at == null ? null : Math.max(0, Math.min(1, at)) * 100
  return (
    <Box role="img" aria-label={`Проход от A ${formatUnits(a)} до B ${formatUnits(b)}${carriage != null ? `, каретка ${formatUnits(carriage)}` : ''}`}>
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
        <Box component="span">A {formatUnits(a)}</Box>
        <Box component="span" sx={{ flex: 1, textAlign: 'center', color: outside ? 'warning.main' : 'text.secondary' }}>
          {carriage == null ? '' : outside ? `каретка вне прохода: ${formatUnits(carriage)}` : `каретка ${formatUnits(carriage)}`}
        </Box>
        <Box component="span">B {formatUnits(b)}</Box>
      </Stack>
    </Box>
  )
}

function formatUnits(value: number): string {
  return Math.round(value).toLocaleString('ru-RU')
}

function formatSavedAt(value: string): string {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('ru-RU', { dateStyle: 'short', timeStyle: 'short' })
}
