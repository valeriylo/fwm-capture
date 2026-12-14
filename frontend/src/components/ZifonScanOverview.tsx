import { useEffect, useState } from 'react'
import { Box, Button, Card, CardContent, MenuItem, Stack, TextField, Tooltip, Typography } from '@mui/material'
import type { ZifonScanStatus, ZifonStatus } from '../types/api'

interface Props {
  angleDeg: number
  speed: number
  head: ZifonStatus | undefined
  updatedAt: number
  apiError: boolean
  scan?: ZifonScanStatus | null
  disabled: boolean
  ready: boolean
  positionReady: boolean
  onAngleChange: (value: number) => void
  onSpeedChange: (value: number) => void
  onMove: (direction: 'left' | 'right') => void
  onPosition: (side: 'left' | 'center' | 'right') => void
  onSaveCenter: () => void
}

const finite = (value: number | null | undefined): value is number => value != null && Number.isFinite(value)
const relative = (angle: number, center: number) => ((angle - center + 180) % 360 + 360) % 360 - 180
const signed = (value: number) => `${Math.abs(value) < .05 ? '0.0' : `${value > 0 ? '+' : '−'}${Math.abs(value).toFixed(1)}`}°`
const point = (angle: number, radius: number) => {
  const radians = angle * Math.PI / 180
  return `${160 + radius * Math.sin(radians)},${174 - radius * Math.cos(radians)}`
}

export function ZifonScanOverview({ angleDeg, speed, head, updatedAt, apiError, scan,
  disabled, ready, positionReady, onAngleChange, onSpeedChange, onMove,
  onPosition, onSaveCenter }: Props) {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    // A stalled request must not leave cached feedback or motion controls looking live.
    const timer = window.setInterval(() => setNow(Date.now()), 500)
    return () => window.clearInterval(timer)
  }, [])
  const centered = finite(head?.center?.h)
  // Screen left/right mirror the device H axis; raw H/V still match the head display.
  const offset = centered && finite(head?.h) ? relative(head!.center!.h, head.h) : null
  const current = !apiError && !!head?.connected && !!head.head_connected && head.fresh
    && now - updatedAt <= 1000
  const angle = scan?.requested_deg ?? angleDeg
  const selectedSpeed = scan?.speed ?? speed
  const validAngle = finite(angle) && angle >= 2 && angle <= 180 && Math.abs(angle * 5 - Math.round(angle * 5)) < 1e-6
  // Keep enlarged click targets from covering adjacent rays at small angles.
  const hitWidth = validAngle ? Math.max(1.5, Math.min(28, 64 * Math.sin(angle * Math.PI / 360))) : 28
  const outside = offset != null && validAngle && Math.abs(offset) > angle / 2 + .1
  const color = !current ? 'text.secondary' : outside ? 'warning.main' : 'primary.main'
  const position = offset == null ? '—' : signed(offset)
  const tiltChanged = centered && finite(head?.v) && finite(head?.center?.v) && Math.abs(head.v - head.center.v) > .2
  const stateText = apiError ? 'Нет связи с CSBS' : !head?.connected ? 'Zyfon не подключена'
    : !current ? 'Показания устарели' : !centered ? 'Задайте центр кадра' : offset == null ? 'Ожидаем положение' : null
  const canMove = ready && current && !disabled
  const canPosition = positionReady && canMove && validAngle && centered && !tiltChanged
  const description = `Угол прохода ${validAngle ? angle : 'не задан'} градусов. Скорость съёмки H${selectedSpeed}. ${offset == null ? 'Положение относительно центра неизвестно.' : `${current ? 'Текущее' : 'Последнее известное'} положение ${position}.`}`
  const targetLine = (side: 'left' | 'center' | 'right') => {
    const label = side === 'center' ? 'Вернуться в центр' : side === 'left' ? 'Перейти на левый край' : 'Перейти на правый край'
    const commandSide = side === 'left' ? 'right' : side === 'right' ? 'left' : 'center'
    const end = side === 'center' ? '160,28' : point((side === 'left' ? -1 : 1) * angle / 2, 128)
    return <Box component="g" key={side} role="button" aria-label={label} aria-disabled={!canPosition} tabIndex={0}
      onClick={() => { if (canPosition) onPosition(commandSide) }}
      onKeyDown={(event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault()
          if (canPosition) onPosition(commandSide)
        }
      }}
      sx={{ color: canPosition ? 'text.secondary' : 'text.disabled', cursor: canPosition ? 'pointer' : 'default',
        '&:focus-visible': { outline: 'none', color: canPosition ? 'primary.main' : 'text.disabled', '& .target-line': { strokeWidth: 3.5 } },
        ...(canPosition ? { '&:hover': { color: 'primary.main', '& .target-line': { strokeWidth: 3.5 } } } : {}) }}>
      <title>{label}</title>
      {side === 'center'
        ? <rect x={160 - hitWidth / 2} y={28} width={hitWidth} height={146} fill="transparent" />
        : <path d={`M 160 174 L ${end}`} fill="none" stroke="transparent" strokeWidth={hitWidth} />}
      <path className="target-line" d={`M 160 174 L ${end}`} fill="none" stroke="currentColor" strokeWidth={1.5}
        strokeDasharray={side === 'center' ? '5 5' : undefined} pointerEvents="none" />
    </Box>
  }

  return <Card component="section" aria-label="Угол и положение Zyfon" variant="outlined">
    <CardContent sx={{ p: 2.5, '&:last-child': { pb: 2.5 } }}>
      {stateText && <Typography variant="caption" color="warning.main">{stateText}</Typography>}
      <Box sx={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) minmax(0, 1fr)', gap: 1, mt: 2 }}>
        <TextField label="Угол прохода, °" type="number" size="small" value={angle} disabled={disabled}
          onChange={event => onAngleChange(Number(event.target.value))} error={!validAngle}
          slotProps={{ htmlInput: { min: 2, max: 180, step: .2 } }} helperText={!validAngle ? '2–180°, шаг 0,2°' : undefined} />
        <TextField select label="Скорость H" size="small" value={selectedSpeed} disabled={disabled}
          onChange={event => onSpeedChange(Number(event.target.value))}>
          {[1,2,3,4,5,6,7,8].map(value => <MenuItem key={value} value={value}>H{value}</MenuItem>)}
        </TextField>
      </Box>
      <Box component="svg" viewBox={`0 0 320 ${offset != null && Math.abs(offset) > 90 ? 320 : 220}`}
        role="group" aria-label={description}
        sx={{ display: 'block', width: '100%', maxWidth: 280, mx: 'auto', my: 1, overflow: 'visible' }}>
        {validAngle && <>
          <Box component="path" d={`M 160 174 L ${point(-angle / 2, 128)} A 128 128 0 0 1 ${point(angle / 2, 128)} Z`}
            fill="currentColor" opacity={.12} sx={{ color: 'primary.main', pointerEvents: 'none' }} />
          <Box component="path" d={`M ${point(-angle / 2, 128)} A 128 128 0 0 1 ${point(angle / 2, 128)}`}
            fill="none" stroke="currentColor" strokeWidth={2} sx={{ color: 'primary.main', pointerEvents: 'none' }} />
          {targetLine('left')}{targetLine('right')}
        </>}
        {targetLine('center')}
        <Box component="text" x={160} y={18} textAnchor="middle" fill="currentColor"
          sx={{ color: 'text.secondary', fontSize: 13, pointerEvents: 'none' }}>{centered ? 'Центр · 0°' : 'Центр не задан'}</Box>
        {offset != null && <Box component="g" transform={`rotate(${offset} 160 174)`} sx={{ color, pointerEvents: 'none' }}>
          <path d="M 160 151 V 69 M 154 77 L 160 67 L 166 77" fill="none" stroke="currentColor" strokeWidth={3}
            strokeLinecap="round" strokeLinejoin="round" strokeDasharray={current ? undefined : '4 4'} />
          <rect x={146} y={166} width={28} height={22} rx={4} fill="currentColor" />
          <path d="M 152 164 V 155 H 168 V 164" fill="none" stroke="currentColor" strokeWidth={3} strokeLinejoin="round" />
          <Box component="circle" cx={160} cy={177} r={3} fill="currentColor" sx={{ color: 'background.paper' }} />
        </Box>}
        {offset == null && <Box component="circle" cx={160} cy={174} r={5} fill="currentColor" sx={{ color: 'text.disabled', pointerEvents: 'none' }} />}
      </Box>
      <Stack direction="row" sx={{ alignItems: 'center', justifyContent: 'space-between', gap: 1 }}>
        <Tooltip title={`Влево · 1 с · H${head?.h_speed ?? '—'}`}><span>
          <Button variant="outlined" aria-label="Повернуть влево" disabled={!canMove} onClick={() => onMove('right')}
            sx={{ minWidth: 44, px: 1, fontSize: 22 }}>←</Button>
        </span></Tooltip>
        <Typography aria-label={offset == null ? 'Положение неизвестно' : `${current ? 'Смещение от центра' : 'Последнее положение'} ${position}`}
          sx={{ fontSize: 27, lineHeight: 1.3, color, whiteSpace: 'nowrap', fontVariantNumeric: 'tabular-nums' }}>{position}</Typography>
        <Tooltip title={`Вправо · 1 с · H${head?.h_speed ?? '—'}`}><span>
          <Button variant="outlined" aria-label="Повернуть вправо" disabled={!canMove} onClick={() => onMove('left')}
            sx={{ minWidth: 44, px: 1, fontSize: 22 }}>→</Button>
        </span></Tooltip>
      </Stack>
      <Stack spacing={1} sx={{ mt: 2 }}>
        <Button variant="outlined" fullWidth disabled={!canMove} onClick={onSaveCenter}>
          {centered ? 'Обновить центр кадра' : 'Задать центр кадра'}
        </Button>
        {tiltChanged && <Typography variant="caption" color="warning.main">Наклон изменился. Задайте центр заново.</Typography>}
        {head?.error && <Typography variant="caption" color="error.main">{head.error}</Typography>}
      </Stack>
    </CardContent>
  </Card>
}
