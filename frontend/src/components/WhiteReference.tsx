import RotateRightIcon from '@mui/icons-material/RotateRight'
import { Alert, Box, Button, Checkbox, FormControlLabel, Slider, Stack, TextField, Typography } from '@mui/material'
import { useMemo, useRef, useState, type PointerEvent } from 'react'
import { WhiteMask } from './WhiteMask'
import { useElementSize } from '../hooks/useElementSize'
import type { HsiInfo, QuicklookInfo, Roi, SessionBuildRequest } from '../types/api'
import { rasterStyle, unrotatePoint } from '../utils/cubeGeometry'
import { dragRectangle, encodeSelection, selectWhite } from '../utils/whiteSelection'

function readPreview(img: HTMLImageElement, { samples, lines }: QuicklookInfo) {
  if (img.naturalWidth !== samples || img.naturalHeight !== lines) return null
  const canvas = document.createElement('canvas')
  canvas.width = samples
  canvas.height = lines
  const ctx = canvas.getContext('2d')
  if (!ctx) return null
  ctx.drawImage(img, 0, 0)
  return ctx.getImageData(0, 0, samples, lines)
}

interface Props {
  src: string
  info: QuicklookInfo
  result?: HsiInfo
  dark: boolean
  busy: boolean
  onBuild: (request: SessionBuildRequest) => void
}

export function WhiteReference({ src, info, result, dark, busy, onBuild }: Props) {
  const { samples, lines, suggested_white_lines: band, min_white_lines: minimum } = info
  const whole = { x: 0, y: 0, width: samples, height: lines }
  const suggested = band && { ...whole, y: band[0], height: band[1] - band[0] }
  const saved = result?.white_roi
  const previous = saved && saved.x + saved.width <= samples && saved.y + saved.height <= lines ? saved : null
  const [roi, setRoi] = useState<Roi>(() => previous ?? suggested ?? whole)
  const [threshold, setThreshold] = useState(previous?.threshold ?? (suggested ? 0 : 180))
  const [factor, setFactor] = useState(() => String(result?.white_reflectance ?? 0.99).replace('.', ','))
  const [confirmed, setConfirmed] = useState(false)
  const [image, setImage] = useState<ImageData | null>(null)
  const [error, setError] = useState(false)
  const [rotation, setRotation] = useState(0)
  const [boxRef, box] = useElementSize<HTMLDivElement>()
  const drag = useRef<{ x: number; y: number; id: number } | null>(null)
  const aspect = rotation % 180 ? lines / samples : samples / lines
  const selection = useMemo(() => dark && image ? selectWhite(image, roi, threshold, minimum) : null,
    [dark, image, roi, threshold, minimum])
  const covered = selection?.supported === roi.width
  const cropped = roi.width < samples
  const value = Number(factor.replace(',', '.'))
  const validFactor = value > 0 && value <= 1.2
  const canConfirm = dark && covered && validFactor && !busy
  const choose = (rectangle: Roi) => {
    setConfirmed(false)
    setRoi(rectangle)
  }
  const hit = (event: PointerEvent<HTMLDivElement>) => {
    const rect = event.currentTarget.getBoundingClientRect()
    const p = unrotatePoint((event.clientX - rect.left) / rect.width, (event.clientY - rect.top) / rect.height, rotation)
    return {
      x: Math.max(0, Math.min(samples - 1, Math.floor(p.x * samples))),
      y: Math.max(0, Math.min(lines - 1, Math.floor(p.y * lines))),
    }
  }
  const draw = (event: PointerEvent<HTMLDivElement>) => {
    if (drag.current?.id === event.pointerId) choose(dragRectangle(drag.current, hit(event)))
  }
  const build = () => {
    if (!selection || !confirmed || !canConfirm) return
    setConfirmed(false)
    onBuild({
      reflectance: true, white_reflectance: value,
      white_roi: { x: roi.x, y: roi.y, width: roi.width, height: roi.height,
        threshold, mask: threshold ? encodeSelection(selection.bits) : null },
    })
  }

  return (
    <Stack ref={boxRef} direction={box.width >= 710 ? 'row' : 'column'} spacing={2.5} sx={{ alignItems: 'flex-start' }}>
      <Stack spacing={1} sx={{ flex: '1 1 auto', width: '100%', minWidth: 0 }}>
        <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: 'wrap', alignItems: 'center' }}>
          <Button size="small" startIcon={<RotateRightIcon />} onClick={() => setRotation(r => (r + 90) % 360)}>Повернуть на 90°</Button>
          <Typography variant="caption" color="text.secondary">{samples} × {lines} пикс. · {info.bands} каналов</Typography>
        </Stack>
        <Box sx={{ display: 'flex', justifyContent: 'center', bgcolor: 'action.hover', borderRadius: 1 }}>
          <Box onPointerDown={event => {
            if (!dark || !image || !event.isPrimary || event.button !== 0 || busy) return
            event.currentTarget.setPointerCapture(event.pointerId)
            drag.current = { ...hit(event), id: event.pointerId }
          }} onPointerMove={draw} onPointerUp={event => { draw(event); drag.current = null }}
          onLostPointerCapture={() => { drag.current = null }}
          sx={{ position: 'relative', aspectRatio: aspect, width: '100%', maxWidth: `calc(clamp(280px, 58vh, 700px) * ${aspect})`,
            touchAction: dark ? 'none' : 'auto', overflow: 'hidden', cursor: dark && image && !busy ? 'crosshair' : 'default' }}>
            <div style={{ ...rasterStyle(rotation, samples, lines), pointerEvents: 'none' }}>
              <img src={src} alt="Быстрый просмотр скана для выделения белого эталона" draggable={false}
                onLoad={event => {
                  const data = readPreview(event.currentTarget, info)
                  setImage(data)
                  setError(!data)
                }} onError={() => setError(true)} style={{ display: 'block', width: '100%', height: '100%' }} />
              {selection && cropped && <Box sx={{ position: 'absolute', insetBlock: 0, left: roi.x / samples * 100 + '%',
                width: roi.width / samples * 100 + '%', boxShadow: '0 0 0 100vmax rgba(0,0,0,.56)',
                borderInline: '1px dashed rgba(255,255,255,.8)' }} />}
              {selection && <WhiteMask editing mask={selection.bits} roi={roi} samples={samples} lines={lines} />}
            </div>
          </Box>
        </Box>
        {error && <Alert severity="error">Не удалось прочитать изображение. Обновите быстрый просмотр.</Alert>}
        {dark && <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: 'wrap' }}>
          {suggested && <Button size="small" disabled={busy} onClick={() => { choose(suggested); setThreshold(0) }}>Вернуть подсказку</Button>}
          <Button size="small" disabled={busy} onClick={() => choose({ ...roi, x: 0, width: samples })}>На всю ширину щели</Button>
          <Button size="small" disabled={busy} onClick={() => choose(whole)}>Весь снимок</Button>
        </Stack>}
      </Stack>
      <Stack spacing={1.5} sx={{ flex: '0 1 auto', width: box.width >= 710 ? 'min(47%, 410px)' : '100%', flexShrink: 0, minWidth: 0 }}>
        {!dark ? <Alert severity="warning">Нет тёмного кадра с настройками этого скана. Доступна сборка в отсчётах камеры.</Alert> : <>
          <Box>
            <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>Белый эталон</Typography>
            <Typography variant="body2" color="text.secondary">
              Обведите эталон мышью и настройте порог. В расчёт войдут только зелёные пиксели. Исключите объекты, тени и блики.
            </Typography>
          </Box>
          <Box>
            <Typography variant="body2">Порог яркости · {threshold} из 255</Typography>
            <Box sx={{ px: 1 }}>
              <Slider aria-label="Порог яркости белого эталона" value={threshold} min={0} max={255} disabled={busy}
                onChange={(_, n) => { setThreshold(n as number); setConfirmed(false) }} valueLabelDisplay="auto" />
            </Box>
            <Typography variant="body2" sx={{ fontVariantNumeric: 'tabular-nums' }}>
              {selection?.count.toLocaleString('ru-RU') ?? '—'} пикс. · {selection?.supported ?? 0} из {samples} точек по щели
            </Typography>
          </Box>
          {selection && !covered && <Alert severity="warning">
            В каждом столбце нужно хотя бы {minimum} пикселей вдоль хода. Уменьшите порог или измените рамку.
            {selection.contiguous && <Button size="small" disabled={busy} onClick={() => choose(selection.contiguous!)}>
              Оставить участок шириной {selection.contiguous.width} пикс.
            </Button>}
          </Alert>}
          {covered && cropped && <Alert severity="warning">
            В куб войдут {roi.width} из {samples} точек по щели. Затемнённые края будут обрезаны. Исходная запись сохранится целиком.
          </Alert>}
          <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center' }}>
            <TextField size="small" label="КСЯ эталона" value={factor} disabled={busy} error={!validFactor}
              helperText={!validFactor ? 'Больше 0 и до 1,2' : undefined} sx={{ width: 124, flexShrink: 0 }}
              onChange={event => { setFactor(event.target.value); setConfirmed(false) }} />
            <Typography variant="caption" color="text.secondary">Один коэффициент для всех длин волн. По умолчанию 0,99.</Typography>
          </Stack>
          <Typography variant="caption" color="text.secondary">
            Коэффициент спектральной яркости (КСЯ) оценивается относительно белого эталона отдельно для каждой точки щели и длины волны. Освещение вдоль хода должно быть одинаковым.
          </Typography>
          <FormControlLabel disabled={!canConfirm} control={<Checkbox checked={confirmed} onChange={e => setConfirmed(e.target.checked)} />}
            label={<Typography variant="body2">{cropped ? 'Подтверждаю эталон и обрезку куба' : 'Подтверждаю область эталона'}</Typography>} />
        </>}
        <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: 'wrap' }}>
          {dark && <Button variant="contained" disabled={!canConfirm || !confirmed} onClick={build}>
            {result?.reflectance_scale_factor ? 'Пересобрать КСЯ' : 'Собрать КСЯ'}
          </Button>}
          <Button variant={dark ? 'outlined' : 'contained'} disabled={busy} onClick={() => onBuild({ reflectance: false })}>Без КСЯ</Button>
        </Stack>
      </Stack>
    </Stack>
  )
}
