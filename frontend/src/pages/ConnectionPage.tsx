import BluetoothIcon from '@mui/icons-material/Bluetooth'
import ChevronLeftIcon from '@mui/icons-material/ChevronLeft'
import ChevronRightIcon from '@mui/icons-material/ChevronRight'
import SearchIcon from '@mui/icons-material/Search'
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  CircularProgress,
  Divider,
  Stack,
  TextField,
  Typography,
} from '@mui/material'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import type { SliderDevice, SliderStatus } from '../types/api'
import { ZifonConnection } from '../components/ZifonConnection'

// Coordinate units per second (≈ speed command); ≈0.000375 mm per unit, max 74800.
const JOG_SPEEDS = [
  { id: 'fine', label: 'Точно', speed: 3000 },
  { id: 'normal', label: 'Средне', speed: 15000 },
  { id: 'fast', label: 'Быстро', speed: 50000 },
] as const
type JogSpeedId = (typeof JOG_SPEEDS)[number]['id']

const sliderQueryKey = ['slider-status'] as const

export function ConnectionPage() {
  const queryClient = useQueryClient()
  const [serial, setSerial] = useState('')
  const [serialTouched, setSerialTouched] = useState(false)
  const [cameraError, setCameraError] = useState<string | null>(null)
  const [sliderError, setSliderError] = useState<string | null>(null)
  const [devices, setDevices] = useState<SliderDevice[] | null>(null)
  const activeJog = useRef(false)
  const jogHeartbeat = useRef<number | null>(null)
  const jogCommandChain = useRef<Promise<SliderStatus | undefined>>(Promise.resolve(undefined))

  const { data: cameraStatus, isLoading: cameraLoading } = useQuery({
    queryKey: ['camera-status'],
    queryFn: api.getCameraStatus,
    refetchInterval: 2000,
  })

  const { data: sliderStatus } = useQuery({
    queryKey: sliderQueryKey,
    queryFn: api.getSliderStatus,
    refetchInterval: (query) => (query.state.data?.connected ? 1000 : 5000),
  })

  useEffect(() => {
    if (cameraStatus?.connected) setCameraError(null)
  }, [cameraStatus?.connected])

  // Prefill the serial of the camera used last time (stored on the server).
  const rememberedSerial = cameraStatus?.remembered_serial ?? null
  useEffect(() => {
    if (rememberedSerial && !serialTouched) setSerial(rememberedSerial)
  }, [rememberedSerial, serialTouched])

  const connectCamera = useMutation({
    mutationFn: () => api.connectCamera(serial.trim() || undefined),
    onSuccess: () => {
      setCameraError(null)
      queryClient.invalidateQueries({ queryKey: ['camera-status'] })
    },
    onError: (err: Error) => setCameraError(err.message),
  })

  const disconnectCamera = useMutation({
    mutationFn: api.disconnectCamera,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['camera-status'] }),
    onError: (err: Error) => setCameraError(err.message),
  })

  const scanSliders = useMutation({
    mutationFn: api.scanSliders,
    onSuccess: (found) => {
      setDevices(found)
      setSliderError(null)
    },
    onError: (err: Error) => setSliderError(err.message),
  })

  const connectSlider = useMutation({
    mutationFn: api.connectSlider,
    onSuccess: (status) => {
      queryClient.setQueryData(sliderQueryKey, status)
      setSliderError(null)
    },
    onError: (err: Error) => setSliderError(err.message),
  })

  const disconnectSlider = useMutation({
    mutationFn: api.disconnectSlider,
    onSuccess: (status) => {
      queryClient.setQueryData(sliderQueryKey, status)
      setDevices(null)
    },
    onError: (err: Error) => setSliderError(err.message),
  })

  const setPoint = useMutation({
    mutationFn: api.setSliderPoint,
    onSuccess: (status) => {
      queryClient.setQueryData(sliderQueryKey, status)
      setSliderError(null)
    },
    onError: (err: Error) => setSliderError(err.message),
  })

  const gotoPoint = useMutation({
    mutationFn: api.gotoSliderPoint,
    onSuccess: (status) => {
      queryClient.setQueryData(sliderQueryKey, status)
      setSliderError(null)
    },
    onError: (err: Error) => setSliderError(err.message),
  })

  const clearJogHeartbeat = useCallback(() => {
    if (jogHeartbeat.current != null) {
      window.clearInterval(jogHeartbeat.current)
      jogHeartbeat.current = null
    }
  }, [])

  const [jogSpeedId, setJogSpeedId] = useState<JogSpeedId>('normal')
  const jogSpeedRef = useRef<number>(JOG_SPEEDS[1].speed)
  useEffect(() => {
    jogSpeedRef.current = JOG_SPEEDS.find((item) => item.id === jogSpeedId)?.speed ?? JOG_SPEEDS[0].speed
  }, [jogSpeedId])

  const queueJog = useCallback((direction: 'left' | 'right') => {
    const command = jogCommandChain.current
      .catch(() => undefined)
      .then(() => api.jogSlider(direction, jogSpeedRef.current))
    jogCommandChain.current = command
    void command
      .then((status) => queryClient.setQueryData(sliderQueryKey, status))
      .catch((err: Error) => {
        activeJog.current = false
        clearJogHeartbeat()
        setSliderError(err.message)
      })
  }, [clearJogHeartbeat, queryClient])

  const stopJog = useCallback((force = false) => {
    if (!activeJog.current && !force) return
    activeJog.current = false
    clearJogHeartbeat()
    const stopCommand = jogCommandChain.current
      .catch(() => undefined)
      .then(() => api.stopSlider())
    jogCommandChain.current = stopCommand
    void stopCommand
      .then((status) => queryClient.setQueryData(sliderQueryKey, status))
      .catch(async (stopError: Error) => {
        try {
          const status = await api.emergencyStopSlider()
          queryClient.setQueryData(sliderQueryKey, status)
        } catch (emergencyError) {
          const message = emergencyError instanceof Error ? emergencyError.message : stopError.message
          setSliderError(`Остановка не подтверждена: ${message}`)
        }
      })
  }, [clearJogHeartbeat, queryClient])

  const startJog = (direction: 'left' | 'right') => {
    if (activeJog.current) return
    activeJog.current = true
    setSliderError(null)
    queueJog(direction)
    jogHeartbeat.current = window.setInterval(() => {
      if (activeJog.current) queueJog(direction)
    }, 500)
  }

  useEffect(() => {
    const pointerReleaseStop = () => stopJog()
    const safetyStop = () => stopJog()
    const pageHideStop = () => {
      if (!activeJog.current) return
      stopJog()
      navigator.sendBeacon('/api/v1/slider/emergency-stop')
    }
    const visibilityStop = () => {
      if (document.visibilityState === 'hidden') pageHideStop()
    }
    window.addEventListener('pointerup', pointerReleaseStop)
    window.addEventListener('pointercancel', pointerReleaseStop)
    window.addEventListener('blur', safetyStop)
    window.addEventListener('pagehide', pageHideStop)
    document.addEventListener('visibilitychange', visibilityStop)
    return () => {
      window.removeEventListener('pointerup', pointerReleaseStop)
      window.removeEventListener('pointercancel', pointerReleaseStop)
      window.removeEventListener('blur', safetyStop)
      window.removeEventListener('pagehide', pageHideStop)
      document.removeEventListener('visibilitychange', visibilityStop)
      clearJogHeartbeat()
      if (activeJog.current) navigator.sendBeacon('/api/v1/slider/emergency-stop')
    }
  }, [clearJogHeartbeat, stopJog])

  if (cameraLoading && !cameraStatus) return <CircularProgress />

  const cameraConnected = cameraStatus?.connected ?? false
  const sliderConnected = sliderStatus?.connected ?? false

  return (
    <Stack spacing={3}>
      <Typography variant="h5">Подключение оборудования</Typography>
      {cameraStatus?.dark_current_active && (
        <Alert severity="info">
          Камера снимает тёмный ток. Перед отключением завершите или отмените съёмку на вкладке «Темновые токи».
        </Alert>
      )}

      <Card>
        <CardContent>
          <Stack direction="row" spacing={1.5} sx={{ mb: 2, alignItems: 'center' }}>
            <Chip label="1" color="primary" size="small" />
            <Typography variant="h6">Камера</Typography>
            <Chip
              label={cameraConnected ? 'Подключена' : 'Не подключена'}
              color={cameraConnected ? 'success' : 'default'}
              size="small"
            />
          </Stack>

          {cameraError && <Alert severity="error" sx={{ mb: 2 }}>{cameraError}</Alert>}

          {cameraConnected && cameraStatus && (
            <Box sx={{ display: 'grid', gridTemplateColumns: { xs: 'minmax(0, 1fr)', sm: '140px minmax(0, 1fr)' }, gap: 1, mb: 2 }}>
              <Typography color="text.secondary">Модель</Typography>
              <Typography>{cameraStatus.model}</Typography>
              <Typography color="text.secondary">Serial</Typography>
              <Typography>{cameraStatus.serial}</Typography>
              <Typography color="text.secondary">Производитель</Typography>
              <Typography>{cameraStatus.vendor}</Typography>
              <Typography color="text.secondary">Интерфейс</Typography>
              <Typography>{cameraStatus.usb_speed}</Typography>
            </Box>
          )}

          {!cameraConnected && (
            <TextField
              label="Serial (опционально)"
              value={serial}
              onChange={(event) => {
                setSerialTouched(true)
                setSerial(event.target.value)
              }}
              placeholder="02524135"
              helperText={
                rememberedSerial
                  ? `Последняя подключённая камера: ${rememberedSerial}. Пустое поле — сначала она, иначе любая найденная.`
                  : 'Пустое поле — первая найденная камера; serial запоминается после подключения.'
              }
              fullWidth
              sx={{ mb: 2 }}
            />
          )}

          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
            <Button
              variant="contained"
              onClick={() => connectCamera.mutate()}
              disabled={cameraConnected || connectCamera.isPending}
            >
              Подключить
            </Button>
            <Button
              variant="outlined"
              onClick={() => disconnectCamera.mutate()}
              disabled={!cameraConnected || !!cameraStatus?.dark_current_active || disconnectCamera.isPending}
            >
              Отключить
            </Button>
          </Stack>
        </CardContent>
      </Card>

      <Card>
        <CardContent>
          <Stack direction="row" spacing={1.5} sx={{ mb: 2, alignItems: 'center', flexWrap: 'wrap' }}>
            <Chip label="2" color="primary" size="small" />
            <Typography variant="h6">Моторизованный слайдер</Typography>
            <Chip label="Опционально" variant="outlined" size="small" />
            <Chip
              label={sliderConnected ? 'Подключён' : 'Не подключён'}
              color={sliderConnected ? 'success' : 'default'}
              size="small"
            />
            {sliderConnected && sliderStatus && (
              <Chip
                label={sliderStatus.control_available ? 'Автоуправление доступно' : 'Только ручной fallback'}
                color={sliderStatus.control_available ? 'success' : 'warning'}
                variant="outlined"
                size="small"
              />
            )}
          </Stack>

          {!cameraConnected && (
            <Alert severity="info" sx={{ mb: 2 }}>
              Камера не подключена. Слайдером можно управлять и без неё; для съёмки подключите камеру выше.
            </Alert>
          )}

          {sliderError && (
            <Alert severity="error" sx={{ mb: 2 }}>{sliderError}</Alert>
          )}

          {!sliderConnected && (
            <Box sx={{ mb: 2 }}>
              <Button
                variant="outlined"
                color="error"
                onClick={() => {
                  void api.emergencyStopSlider().catch((err: Error) => setSliderError(err.message))
                }}
              >
                Аварийный стоп слайдера
              </Button>
            </Box>
          )}

          {!sliderConnected && (
            <Stack spacing={2}>
              <Typography color="text.secondary">
                Включите мотор слайдера и закройте приложение YC Onion перед поиском.
              </Typography>
              <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
                {sliderStatus?.last_identifier && (
                  <Button
                    variant="contained"
                    startIcon={connectSlider.isPending ? <CircularProgress size={18} /> : <BluetoothIcon />}
                    onClick={() => connectSlider.mutate(sliderStatus.last_identifier!)}
                    disabled={connectSlider.isPending || scanSliders.isPending}
                  >
                    {connectSlider.isPending ? 'Подключаю…' : `Подключить ${sliderStatus.last_name ?? 'последний слайдер'}`}
                  </Button>
                )}
                <Button
                  variant={sliderStatus?.last_identifier ? 'outlined' : 'contained'}
                  startIcon={scanSliders.isPending ? <CircularProgress size={18} /> : <SearchIcon />}
                  onClick={() => scanSliders.mutate()}
                  disabled={scanSliders.isPending || connectSlider.isPending}
                >
                  {scanSliders.isPending ? 'Ищу…' : 'Найти слайдер'}
                </Button>
              </Stack>

              {devices?.length === 0 && (
                <Alert severity="warning">Совместимый YC Onion с сервисом FFE0 не найден.</Alert>
              )}

              {devices?.map((device) => (
                <Card key={device.identifier} variant="outlined">
                  <CardContent>
                    <Stack
                      direction={{ xs: 'column', sm: 'row' }}
                      spacing={2}
                      sx={{ alignItems: { sm: 'center' } }}
                    >
                      <BluetoothIcon color="primary" />
                      <Box sx={{ flexGrow: 1 }}>
                        <Typography sx={{ fontWeight: 600 }}>{device.name}</Typography>
                        <Typography variant="body2" color="text.secondary">
                          {device.local_name ?? 'Без рекламного имени'} · ID {device.device_id}
                          {device.rssi != null ? ` · ${device.rssi} dBm` : ''}
                        </Typography>
                      </Box>
                      <Button
                        variant="contained"
                        onClick={() => connectSlider.mutate(device.identifier)}
                        disabled={connectSlider.isPending}
                      >
                        Подключить
                      </Button>
                    </Stack>
                  </CardContent>
                </Card>
              ))}
            </Stack>
          )}

          {sliderConnected && sliderStatus && (
            <SliderSetup
              status={sliderStatus}
              pointPending={setPoint.isPending}
              gotoPending={gotoPoint.isPending}
              jogSpeedId={jogSpeedId}
              onJogSpeedChange={setJogSpeedId}
              onGoto={(point) => gotoPoint.mutate(point)}
              disconnectPending={disconnectSlider.isPending}
              onStartJog={startJog}
              onStopJog={() => stopJog()}
              onEmergencyStop={() => stopJog(true)}
              onSetPoint={(point) => setPoint.mutate(point)}
              onDisconnect={() => disconnectSlider.mutate()}
            />
          )}
        </CardContent>
      </Card>

      <ZifonConnection />
    </Stack>
  )
}

interface SliderSetupProps {
  status: SliderStatus
  pointPending: boolean
  gotoPending: boolean
  jogSpeedId: JogSpeedId
  onJogSpeedChange: (id: JogSpeedId) => void
  onGoto: (point: 'a' | 'b') => void
  disconnectPending: boolean
  onStartJog: (direction: 'left' | 'right') => void
  onStopJog: () => void
  onEmergencyStop: () => void
  onSetPoint: (point: 'a' | 'b') => void
  onDisconnect: () => void
}

function SliderSetup({
  status,
  pointPending,
  gotoPending,
  jogSpeedId,
  onJogSpeedChange,
  onGoto,
  disconnectPending,
  onStartJog,
  onStopJog,
  onEmergencyStop,
  onSetPoint,
  onDisconnect,
}: SliderSetupProps) {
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
      {status.low_battery && (
        <Alert severity="warning">
          Низкий заряд слайдера: {status.battery_percent}%. Перед съёмкой рекомендуется зарядить мотор.
        </Alert>
      )}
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

      <Box
        sx={{
          display: 'grid',
          gridTemplateColumns: { xs: '1fr', sm: 'repeat(4, minmax(0, 1fr))' },
          gap: 2,
        }}
      >
        <Box>
          <Typography variant="caption" color="text.secondary">Устройство</Typography>
          <Typography>{status.name}</Typography>
        </Box>
        <Box>
          <Typography variant="caption" color="text.secondary">ID</Typography>
          <Typography>{status.device_id}</Typography>
        </Box>
        <Box>
          <Typography variant="caption" color="text.secondary">Питание</Typography>
          <Typography>
            {status.external_power ? 'Сеть (без батареи)' : status.battery_percent != null ? `${status.battery_percent}%` : '—'}
          </Typography>
        </Box>
        <Box>
          <Typography variant="caption" color="text.secondary">Координата</Typography>
          <Typography>{status.coordinate ?? '—'}</Typography>
        </Box>
      </Box>

      <Divider />

      <Box>
        <Typography variant="subtitle1" sx={{ fontWeight: 600 }} gutterBottom>Настройка точек A и B</Typography>
        <Typography color="text.secondary">
          Если смотреть на мотор: A находится слева, B — справа. Удерживайте стрелку для движения,
          отпустите для остановки.
        </Typography>
      </Box>

      <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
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
          усиление, fps и скорость подбираются автоматически на вкладке «Съёмка».
        </Alert>
      ) : status.point_a == null ? (
        <Alert severity="info">Переместите каретку к началу объекта и установите точку A.</Alert>
      ) : (
        <Alert severity="info">Переместите каретку к концу объекта и установите точку B.</Alert>
      )}

      <Box>
        <Button variant="outlined" color="inherit" onClick={onDisconnect} disabled={disconnectPending}>
          Отключить слайдер
        </Button>
      </Box>
    </Stack>
  )
}

function formatSavedAt(value: string): string {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('ru-RU', { dateStyle: 'short', timeStyle: 'short' })
}
