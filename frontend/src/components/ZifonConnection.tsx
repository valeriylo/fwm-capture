import { Alert, Button, Card, CardContent, LinearProgress, MenuItem, Stack, TextField, Typography } from '@mui/material'
import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import { useSessionState } from '../hooks/useSessionState'
import { useZifon } from '../hooks/useZifon'
import { ZifonErrors, ZifonIndicators } from './ZifonFeedback'

export function ZifonConnection() {
  const control = useZifon()
  const { state, pending, available, run } = control
  const [port, setPort] = useSessionState('connection', 'zifon-port', '')
  const catalog = useQuery({ queryKey: ['zifon-ports'], queryFn: api.getZifonPorts, refetchOnWindowFocus: false })
  const connecting = state?.phase === 'connecting'
  const connected = state?.connected ?? false
  const ports = catalog.data?.ports ?? []
  const selected = connected ? state?.port ?? port : port
  const present = ports.some((item) => item.device === selected)
  const spi = selected?.startsWith('nrf24://') || ports.some(item => item.device.startsWith('nrf24://'))
  return (
    <Card component="section" aria-labelledby="zifon-title">
      <CardContent>
        <Stack spacing={2}>
          <Typography id="zifon-title" variant="h6">Zyfon YT-2000</Typography>
          <ZifonIndicators control={control} />
          <Typography variant="body2" color="text.secondary">
            {spi ? 'Выберите nRF24L01 на SPI0 Raspberry Pi или USB-контроллер ESP32. ' : 'Подключите USB-модуль ESP32 с прошивкой управления ZIFON v4.9-dev (или совместимой v4.8/v4.7/v4.6/v4.4). '}
            Головка должна быть неподвижна в радиорежиме CH:05, штатный пульт — выключен.
          </Typography>
          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} sx={{ alignItems: { sm: 'flex-start' } }}>
            <TextField select label={spi ? 'Контроллер Zyfon' : 'USB-порт ESP32'} value={selected} fullWidth
              disabled={connected || connecting || pending || catalog.isPending}
              onChange={(event) => setPort(event.target.value)}
              helperText={catalog.isPending ? 'Поиск портов…' : !ports.length && !catalog.isError ? 'Портов нет. Подключите модуль и обновите список.' : spi ? 'SPI0 работает без ESP32; подключение запускает радиоконтроллер.' : 'Выберите порт модуля с установленной прошивкой.'}>
              <MenuItem value="" disabled>Выберите порт</MenuItem>
              {selected && !present && <MenuItem value={selected} disabled>{selected} — недоступен</MenuItem>}
              {ports.map((item) => <MenuItem key={item.device} value={item.device}>{item.description && item.description !== 'n/a' ? item.description : 'Последовательный порт'} — {item.device}</MenuItem>)}
            </TextField>
            <Button variant="outlined" disabled={catalog.isFetching} onClick={() => catalog.refetch()} sx={{ flexShrink: 0 }}>Обновить порты</Button>
          </Stack>
          <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: 'wrap' }}>
            <Button variant="contained" disabled={connected || connecting || !present || pending || !available || !!state?.fault}
              onClick={() => run(() => api.connectZifon(port))}>{spi ? 'Подключить контроллер' : 'Подключить ESP32'}</Button>
            <Button variant="outlined" disabled={(!connected && !connecting) || pending}
              onClick={() => run(api.disconnectZifon)}>{spi ? 'Отключить контроллер' : 'Отключить ESP32'}</Button>
          </Stack>
          {connecting && <LinearProgress aria-label="Подключение ESP32" />}
          {catalog.error && <Alert severity="error">Не удалось получить USB-порты: {(catalog.error as Error).message}</Alert>}
          <ZifonErrors control={control} />
          <Typography variant="body2" color="text.secondary">Положение, скорости, повороты и точки A/B — в окне «Zyfon» на верхней панели.</Typography>
        </Stack>
      </CardContent>
    </Card>
  )
}
