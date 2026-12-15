import { Alert, Box, Button, Stack, TextField, Typography } from '@mui/material'
import type { RigHardware } from '../../hooks/useRigHardware'

/** Camera connection (moved from pages/ConnectionPage.tsx). */
export function CameraPanel({ hw }: { hw: RigHardware }) {
  const { cameraStatus, cameraError, serial, setSerial, setSerialTouched, rememberedSerial, connectCamera, disconnectCamera } = hw
  const cameraConnected = cameraStatus?.connected ?? false
  return (
    <Box>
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
    </Box>
  )
}
