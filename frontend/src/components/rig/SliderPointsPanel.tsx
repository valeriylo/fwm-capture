import ChevronLeftIcon from '@mui/icons-material/ChevronLeft'
import ChevronRightIcon from '@mui/icons-material/ChevronRight'
import { Alert, Box, Button, Stack, Typography } from '@mui/material'
import { JOG_SPEEDS } from '../../hooks/useRigHardware'
import type { JogSpeedId, RigHardware } from '../../hooks/useRigHardware'
import type { SliderStatus } from '../../types/api'
import { MONO_FONT } from '../../theme'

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

  return (
    <Stack spacing={2.5}>
      {status.error && <Alert severity="warning">{status.error}</Alert>}
      {status.motion_active && (
        <Alert severity="info">
          Слайдер выполняет автоматическое перемещение{status.motion_target != null ? ` к ${status.motion_target}` : ''}.
          Ручное управление заблокировано; СТОП доступен.
        </Alert>
      )}
      {!status.status_ready && (
        <Alert severity="info">
          Связь Bluetooth сохранена, но координата ещё не получена. Движение заблокировано; STOP доступен.
        </Alert>
      )}

      <Typography color="text.secondary">
        Если смотреть на мотор: A находится слева, B — справа. Удерживайте стрелку для движения,
        отпустите для остановки.
      </Typography>

      <Stack direction="row" spacing={1} sx={{ alignItems: 'center', flexWrap: 'wrap', rowGap: 1 }}>
        <Typography variant="body2" color="text.secondary">Координата</Typography>
        <Typography sx={{ fontFamily: MONO_FONT, minWidth: 90 }}>{status.coordinate ?? '—'}</Typography>
        <Box sx={{ flex: 1 }} />
        <Typography variant="body2" color="text.secondary">Скорость:</Typography>
        {JOG_SPEEDS.map((item) => (
          <Button
            key={item.id}
            size="small"
            variant={jogSpeedId === item.id ? 'contained' : 'outlined'}
            onClick={() => onJogSpeedChange(item.id)}
            disabled={status.jogging}
          >
            {item.label}
          </Button>
        ))}
      </Stack>

      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
        <Button
          fullWidth
          variant="outlined"
          size="large"
          startIcon={<ChevronLeftIcon />}
          onPointerDown={(event) => {
            event.preventDefault()
            event.currentTarget.setPointerCapture(event.pointerId)
            onStartJog('left')
          }}
          onPointerUp={() => onStopJog()}
          onPointerCancel={() => onStopJog()}
          onLostPointerCapture={() => onStopJog()}
          onContextMenu={(event) => event.preventDefault()}
          disabled={!movementReady}
          sx={{ minHeight: 88, touchAction: 'none', fontSize: 18 }}
        >
          Влево
        </Button>
        <Button
          fullWidth
          variant="outlined"
          size="large"
          endIcon={<ChevronRightIcon />}
          onPointerDown={(event) => {
            event.preventDefault()
            event.currentTarget.setPointerCapture(event.pointerId)
            onStartJog('right')
          }}
          onPointerUp={() => onStopJog()}
          onPointerCancel={() => onStopJog()}
          onLostPointerCapture={() => onStopJog()}
          onContextMenu={(event) => event.preventDefault()}
          disabled={!movementReady}
          sx={{ minHeight: 88, touchAction: 'none', fontSize: 18 }}
        >
          Вправо
        </Button>
      </Stack>

      <Button
        variant="contained"
        color="error"
        size="large"
        onClick={onEmergencyStop}
        sx={{ minHeight: 56, fontWeight: 700 }}
      >
        СТОП
      </Button>

      <Box
        sx={{
          display: 'grid',
          gridTemplateColumns: { xs: '1fr', sm: '1fr 1fr' },
          gap: 2,
        }}
      >
        <Button
          variant={status.point_a == null ? 'contained' : 'outlined'}
          onClick={() => onSetPoint('a')}
          disabled={status.coordinate == null || pointPending || status.jogging}
        >
          {status.point_a == null ? 'Установить точку A' : `A = ${status.point_a}`}
        </Button>
        <Button
          variant={status.point_a != null && status.point_b == null ? 'contained' : 'outlined'}
          onClick={() => onSetPoint('b')}
          disabled={!canSetB || pointPending || status.jogging}
        >
          {status.point_b == null ? 'Установить точку B' : `B = ${status.point_b}`}
        </Button>
      </Box>

      {status.points_ready && (
        <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
          <Button
            fullWidth
            variant="outlined"
            onClick={() => onGoto('a')}
            disabled={!movementReady || gotoPending || status.jogging}
          >
            Перейти в A
          </Button>
          <Button
            fullWidth
            variant="outlined"
            onClick={() => onGoto('b')}
            disabled={!movementReady || gotoPending || status.jogging}
          >
            Перейти в B
          </Button>
        </Stack>
      )}

      {status.points_restored_at && status.point_a != null && (
        <Alert severity={restoredOutside ? 'warning' : 'info'}>
          A и B восстановлены из прошлой сессии ({formatSavedAt(status.points_restored_at)}).
          {restoredOutside
            ? ' Каретка сейчас вне A–B: если мотор выключали или каретку двигали руками, координаты могли сдвинуться. Перед «Перейти в A/B» проверьте точки или задайте их заново.'
            : ' Если мотор выключали или каретку двигали руками, проверьте их перед съёмкой.'}
        </Alert>
      )}

      {status.points_ready ? (
        <Alert severity="success">
          Точки A и B установлены ({Math.abs((status.point_b ?? 0) - (status.point_a ?? 0))} ед.). Экспозиция,
          усиление, fps и скорость подбираются на шаге «Автонастройка».
        </Alert>
      ) : status.point_a == null ? (
        <Alert severity="info">Переместите каретку к началу объекта и установите точку A.</Alert>
      ) : (
        <Alert severity="info">Переместите каретку к концу объекта и установите точку B.</Alert>
      )}

    </Stack>
  )
}

function formatSavedAt(value: string): string {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('ru-RU', { dateStyle: 'short', timeStyle: 'short' })
}
