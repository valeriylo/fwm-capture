import BluetoothIcon from '@mui/icons-material/Bluetooth'
import SearchIcon from '@mui/icons-material/Search'
import { Alert, Box, Button, Card, CardContent, Chip, CircularProgress, Stack, Typography } from '@mui/material'
import { useEffect } from 'react'
import { api } from '../../api/client'
import type { RigHardware } from '../../hooks/useRigHardware'

/**
 * Slider connection: search, connect, device facts, disconnect (moved from
 * pages/ConnectionPage.tsx). Jogging and the start/end points are in SliderPointsPanel.
 *
 * The last slider is reconnected by its motor ID (the server matches it in a
 * fresh search), so a changed Bluetooth address does not lose it. With no
 * slider remembered yet, the search starts by itself, once per app start.
 */
let searchedOnOpen = false

export function SliderConnectPanel({ hw }: { hw: RigHardware }) {
  const { sliderStatus, sliderError, setSliderError, devices, scanSliders, connectSlider, disconnectSlider } = hw
  const sliderConnected = sliderStatus?.connected ?? false
  const { mutate: search } = scanSliders
  const searchOnOpen = !!sliderStatus && !sliderConnected && !sliderStatus.last_identifier && devices == null
  useEffect(() => {
    if (!searchOnOpen || searchedOnOpen) return
    searchedOnOpen = true
    search()
  }, [searchOnOpen, search])
  return (
    <Box>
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
                    <Typography sx={{ fontWeight: 600 }}>
                      {device.name}
                      {device.device_id === sliderStatus?.last_device_id && (
                        <Chip size="small" variant="outlined" label="последний" sx={{ ml: 1, verticalAlign: 'text-bottom' }} />
                      )}
                    </Typography>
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
        <Stack spacing={2}>
          {sliderStatus.low_battery && (
            <Alert severity="warning">
              Низкий заряд слайдера: {sliderStatus.battery_percent}%. Перед съёмкой рекомендуется зарядить мотор.
            </Alert>
          )}
          <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: 'repeat(3, minmax(0, 1fr))' }, gap: 2 }}>
            <Box>
              <Typography variant="caption" color="text.secondary">Устройство</Typography>
              <Typography>{sliderStatus.name}</Typography>
            </Box>
            <Box>
              <Typography variant="caption" color="text.secondary">ID</Typography>
              <Typography>{sliderStatus.device_id}</Typography>
            </Box>
            <Box>
              <Typography variant="caption" color="text.secondary">Управление</Typography>
              <Typography>{sliderStatus.control_available ? 'автоматическое' : 'только вручную'}</Typography>
            </Box>
          </Box>
          <Box>
            <Button variant="outlined" color="inherit" onClick={() => disconnectSlider.mutate()} disabled={disconnectSlider.isPending}>
              Отключить слайдер
            </Button>
          </Box>
        </Stack>
      )}
    </Box>
  )
}
