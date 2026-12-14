import { Alert, Box, Button, Chip, Stack, Typography } from '@mui/material'
import { api } from '../api/client'
import type { useZifon } from '../hooks/useZifon'

export function ZifonIndicators({ control }: { control: ReturnType<typeof useZifon> }) {
  const { state, available } = control
  const controller = state?.port?.startsWith('nrf24://') ? 'SPI-контроллер' : 'ESP32'
  return <Stack direction="row" useFlexGap spacing={1} sx={{ flexWrap: 'wrap' }}>
    <Chip label={state?.phase === 'connecting' ? 'Подключение…' : state?.connected ? `${controller} ${controller === 'ESP32' ? 'подключена' : 'подключён'}` : `${controller} ${controller === 'ESP32' ? 'не подключена' : 'не подключён'}`}
      color={state?.connected && available ? 'success' : 'default'} />
    {state?.connected && <Chip label={!available ? 'Состояние неизвестно' : state.head_connected ? 'Головка на связи' : 'Нет ответа головки'}
      color={available && state.head_connected ? 'success' : 'warning'} />}
  </Stack>
}

export function ZifonErrors({ control }: { control: ReturnType<typeof useZifon> }) {
  const { state, query, error, pending, available, run } = control
  return <>
    {query.error && <Alert severity="error">Нет связи с CSBS. Показания не обновляются. Если головка движется, выключите её питание.</Alert>}
    {(error || state?.error) && <Alert severity="error" role="alert">{error ?? state?.error}</Alert>}
    {state?.fault && <Box>
      <Typography variant="body2" sx={{ mb: 1 }}>Сначала физически выключите головку. Подтверждение ниже не отключает её питание.</Typography>
      <Button color="warning" variant="contained" disabled={pending || !available}
        onClick={() => run(api.confirmZifonHeadOff)}>Головка выключена — подтвердить</Button>
    </Box>}
  </>
}
