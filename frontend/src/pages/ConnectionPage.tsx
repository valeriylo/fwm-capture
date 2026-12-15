import { Alert, Card, CardContent, Chip, CircularProgress, Stack, Typography } from '@mui/material'
import { CameraPanel } from '../components/rig/CameraPanel'
import { SliderConnectPanel } from '../components/rig/SliderConnectPanel'
import { SliderPointsPanel } from '../components/rig/SliderPointsPanel'
import { ZifonConnection } from '../components/ZifonConnection'
import { useRigHardware } from '../hooks/useRigHardware'

/**
 * «Установка → Оборудование»: camera, slider and Zyfon in one place. The
 * scan steps «Оборудование» and «Точки A и B» use the same panels.
 */
export function ConnectionPage() {
  const hw = useRigHardware()
  const { cameraStatus, cameraLoading, sliderStatus } = hw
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

          <CameraPanel hw={hw} />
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
          </Stack>

          {!cameraConnected && (
            <Alert severity="info" sx={{ mb: 2 }}>
              Камера не подключена. Слайдером можно управлять и без неё; для съёмки подключите камеру выше.
            </Alert>
          )}
          <Stack spacing={3}>
            <SliderConnectPanel hw={hw} />
            {sliderConnected && <SliderPointsPanel hw={hw} />}
          </Stack>
        </CardContent>
      </Card>

      <ZifonConnection />
    </Stack>
  )
}

