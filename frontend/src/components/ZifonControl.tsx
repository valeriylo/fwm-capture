import {
  Accordion, AccordionDetails, AccordionSummary, Alert, Box, Button, DialogActions, DialogContent,
  MenuItem, Stack, TextField, Typography,
} from '@mui/material'
import { api } from '../api/client'
import { useSessionState } from '../hooks/useSessionState'
import { useZifon, zifonAngle } from '../hooks/useZifon'
import { ZifonErrors, ZifonIndicators } from './ZifonFeedback'

const phases: Record<string, string> = {
  connecting: 'Проверка контроллера…', polling: 'Опрос головки', queued: 'Отправка команды…',
  preflight: 'Проверка перед движением…', moving: 'Головка движется', stopping: 'Проверка остановки…',
  retrying_start: 'Повтор старта после подтверждённой остановки…',
  saving_point: 'Сохранение точки…', setting_speed: 'Установка скорости…', fault: 'Требуется выключить головку',
}

export function ZifonControl({ onClose }: { onClose: () => void }) {
  const control = useZifon()
  const { state, ready, pending, available, run } = control
  const [seconds, setSeconds] = useSessionState('connection', 'zifon-seconds', 1)
  const vertical = !!state?.capabilities?.vertical
  const points = !!state?.capabilities?.points
  return <>
    <DialogContent dividers>
      <Stack spacing={2.5}>
        <ZifonIndicators control={control} />
        <ZifonErrors control={control} />
        {state?.reserved_by && <Alert severity="info">Головка используется съёмкой. Ручное управление заблокировано; «Остановить» прервёт весь проход.</Alert>}
        {!state?.connected && <Alert severity="info">Подключите контроллер во вкладке «Подключение», затем вернитесь в окно «Zyfon».</Alert>}
        <Box component="section" aria-label="Текущее положение">
          <Typography variant="subtitle1" sx={{ mb: 1 }}>Текущее положение</Typography>
          <Box sx={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: 2 }}>
            <Box><Typography color="text.secondary">Горизонталь H</Typography><Typography variant="h4">{zifonAngle(state?.h)}</Typography></Box>
            <Box><Typography color="text.secondary">Наклон V</Typography><Typography variant="h4">{zifonAngle(state?.v)}</Typography></Box>
          </Box>
          <Typography variant="body2" color="text.secondary" sx={{ mt: 1 }}>
            {!available ? 'Показания не обновляются. ' : !state?.head_connected ? 'Ожидаем ответ головки на CH:05. ' : !state.fresh ? 'Показаны последние полученные углы. ' : ''}
            Углы соответствуют дисплею головки. После выключения проверьте угловую привязку заново.
          </Typography>
        </Box>
        <Box sx={{ display: 'grid', gridTemplateColumns: { xs: 'minmax(0, 1fr)', sm: 'minmax(0, 1fr) minmax(0, 1fr)' }, gap: 3 }}>
          <Stack spacing={1.5} component="section" aria-label="Повороты головки">
            <Typography variant="subtitle1">Повороты</Typography>
            <Box sx={{ display: 'grid', gridTemplateColumns: 'repeat(3, minmax(0, 1fr))', gap: 1 }}>
              {([
                ['up', 'Вверх', '1 / 2'], ['right', 'Влево', '2 / 1'],
                ['left', 'Вправо', '2 / 3'], ['down', 'Вниз', '3 / 2'],
              ] as const).map(([direction, label, area]) => <Button key={direction} variant="outlined"
                sx={{ gridArea: area, minWidth: 0, minHeight: { xs: 52, sm: 44 } }}
                disabled={!ready || ((direction === 'up' || direction === 'down') && !vertical)}
                onClick={() => run(() => api.moveZifon(direction, seconds))}>{label}</Button>)}
            </Box>
            <TextField select label="Поворот, с" fullWidth value={seconds} disabled={!!state?.operation || pending}
              onChange={(event) => setSeconds(Number(event.target.value))} helperText="Автоматическая остановка через 1–5 с">
              {[1, 2, 3, 4, 5].map((n) => <MenuItem key={n} value={n}>{n}</MenuItem>)}
            </TextField>
            {!vertical && <Typography variant="body2" color="text.secondary">Для поворотов вверх/вниз нужна новая прошивка ESP32.</Typography>}
            {vertical && !state?.capabilities?.vertical_poll && <Typography variant="body2" color="warning.main">В прошивке ESP32 до v4.9 наклон может прерываться из-за отсутствия опроса положения. Обновите прошивку.</Typography>}
          </Stack>
          <Stack spacing={1.5} component="section" aria-label="Скорости головки">
            <Typography variant="subtitle1">Скорости</Typography>
            {(['H', 'V'] as const).map((axis) => <TextField key={axis} select fullWidth label={`Скорость ${axis}`}
              value={(axis === 'H' ? state?.h_speed : state?.v_speed) ?? ''} disabled={!ready}
              onChange={(event) => run(() => api.setZifonSpeed(axis, Number(event.target.value)))} helperText={axis === 'H' ? 'Горизонталь · ступень 1–8' : 'Наклон · ступень 1–8'}>
              <MenuItem value="" disabled>Нет данных</MenuItem>
              {Array.from({ length: 8 }, (_, i) => i + 1).map((n) => <MenuItem key={n} value={n}>{n}</MenuItem>)}
            </TextField>)}
          </Stack>
        </Box>
        <Box component="section" aria-label="Точки A и B">
          <Typography variant="subtitle1">Точки A и B</Typography>
          <Typography variant="body2" color="text.secondary" sx={{ mb: 1.5 }}>
            Сохраните текущее положение, затем нажмите «Перейти». Точки действуют до отключения контроллера. После выключения головки сохраните их заново.
          </Typography>
          <Box sx={{ display: 'grid', gridTemplateColumns: { xs: 'minmax(0, 1fr)', sm: 'repeat(2, minmax(0, 1fr))' }, gap: 2 }}>
            {(['A', 'B'] as const).map((name) => {
              const point = state?.points?.[name]
              return <Stack key={name} spacing={1} sx={{ p: 2, border: 1, borderColor: 'divider', borderRadius: 2 }}>
                <Typography variant="subtitle2">Точка {name}</Typography>
                <Typography variant="body2">{point ? `H ${zifonAngle(point.h)} · V ${zifonAngle(point.v)}` : 'Не задана'}</Typography>
                <Button variant="outlined" disabled={!ready || !points}
                  onClick={() => run(() => api.setZifonPoint(name))}>{point ? `Перезаписать ${name}` : `Сохранить ${name}`}</Button>
                <Button variant="contained" disabled={!ready || !points || !point}
                  onClick={() => run(() => api.gotoZifonPoint(name))}>Перейти в {name}</Button>
              </Stack>
            })}
          </Box>
          {!points && <Typography variant="body2" color="text.secondary" sx={{ mt: 1 }}>Для сохранения и вызова A/B нужна новая прошивка ESP32.</Typography>}
        </Box>
        <Typography role="status" aria-live="polite" variant="body2">
          {state?.operation || state?.fault ? phases[state.phase] ?? 'Выполнение команды…' : state?.last_result ?? (ready ? 'Готова к управлению' : state?.connected ? 'Проверка устойчивости связи…' : 'Нет подключения')}
        </Typography>
        {state?.capabilities?.experimental && <Alert severity="info">Наклон и A/B — экспериментальные команды: механическую точность и плавность нужно проверить на вашей головке. Сохранение A/B в памяти головки не подтверждается ответом; достижение точки проверяется по углам H/V.</Alert>}
        <Accordion disableGutters elevation={0}>
          <AccordionSummary expandIcon={<span aria-hidden="true">⌄</span>}>Диагностика связи</AccordionSummary>
          <AccordionDetails><Typography variant="body2" color="text.secondary">
            Прошивка: {state?.firmware_version ?? '—'}. {state?.control_mode === 'live' ? 'Непрерывный сеанс' : 'Совместимый режим v4.4'}.
            {' '}Возраст данных: {available ? state?.age_ms ?? '—' : '—'} мс.
            {' '}Ожидание команды в сервисе: {state?.command_queue_ms ?? '—'} мс.
            {' '}Максимальная пауза радиосвязи: {state?.max_gap_ms ?? '—'} мс.
            {' '}Пауз ≥200 мс: {state?.radio_gap_count ?? '—'}. Получено состояний: {state?.feedback_count ?? '—'}.
            {' '}H raw: {state?.h_raw ?? '—'}, V raw: {state?.v_raw ?? '—'}.
            {state?.last_operation?.result.queries != null && <> Последняя команда: запросов положения {state.last_operation.result.queries}, пакетов движения {state.last_operation.result.motion_packets}, пауза до {state.last_operation.result.max_gap_ms} мс.</>}
          </Typography></AccordionDetails>
        </Accordion>
        <Alert severity="warning">Наблюдайте за движением и держите выключатель под рукой. При потере питания радиоконтроллера головка может продолжить вращение — выключите её вручную.</Alert>
      </Stack>
    </DialogContent>
    <DialogActions sx={{ px: { xs: 2, sm: 3 }, py: 2, flexWrap: 'wrap', gap: 1, '& > .MuiButton-root': { flex: { xs: 1, sm: 'initial' } } }}>
      {state?.operation && <Typography variant="caption" color="text.secondary" sx={{ mr: 'auto', width: { xs: '100%', sm: 'auto' } }}>Закрытие окна не останавливает команду.</Typography>}
      <Button variant="contained" color="error" disabled={!available || (!state?.operation && !state?.may_be_moving && !state?.reserved_by)}
        onClick={() => run(api.stopZifon)}>Остановить</Button>
      <Button onClick={onClose}>Закрыть</Button>
    </DialogActions>
  </>
}
