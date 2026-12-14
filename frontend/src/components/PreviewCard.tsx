import FullscreenIcon from '@mui/icons-material/Fullscreen'
import FullscreenExitIcon from '@mui/icons-material/FullscreenExit'
import { Box, Card, CardContent, IconButton, Stack, Tooltip, Typography } from '@mui/material'
import { useEffect, useRef, useState, type RefObject, type SyntheticEvent } from 'react'

// A spectral ROI (e.g. 2048×272) is far wider than tall: at its true aspect it
// is a sliver, so a strip is stretched vertically to this height instead.
const STRIP_ASPECT = 0.4
const STRIP_HEIGHT = 'clamp(240px, 45vh, 560px)'

interface PreviewCardProps {
  imgRef: RefObject<HTMLImageElement | null>
  // Shown instead of the image while the camera is busy (scan, processing).
  placeholder: string | null
}

export function PreviewCard({ imgRef, placeholder }: PreviewCardProps) {
  const boxRef = useRef<HTMLDivElement>(null)
  const [natural, setNatural] = useState<{ w: number; h: number } | null>(null)
  const [rendered, setRendered] = useState<{ w: number; h: number } | null>(null)
  const [fullscreen, setFullscreen] = useState(false)

  useEffect(() => {
    const onChange = () => setFullscreen(document.fullscreenElement === boxRef.current)
    document.addEventListener('fullscreenchange', onChange)
    return () => document.removeEventListener('fullscreenchange', onChange)
  }, [])

  // Rendered size, for the stretch factor in the caption.
  useEffect(() => {
    const img = imgRef.current
    if (!img || placeholder) return
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect
      setRendered((prev) => (prev && prev.w === width && prev.h === height ? prev : { w: width, h: height }))
    })
    observer.observe(img)
    return () => observer.disconnect()
  }, [imgRef, placeholder])

  // Runs for every frame; state changes only when the frame size changes.
  const onFrame = (event: SyntheticEvent<HTMLImageElement>) => {
    const w = event.currentTarget.naturalWidth
    const h = event.currentTarget.naturalHeight
    setNatural((prev) => (prev && prev.w === w && prev.h === h ? prev : { w, h }))
  }

  const strip = natural != null && natural.h / natural.w < STRIP_ASPECT
  const stretch =
    strip && natural && rendered && rendered.w > 0 ? rendered.h / ((rendered.w * natural.h) / natural.w) : null

  const toggleFullscreen = () => {
    if (document.fullscreenElement) void document.exitFullscreen()
    else void boxRef.current?.requestFullscreen()
  }

  const imageStyle: React.CSSProperties = fullscreen
    ? { width: '100%', height: '100%', objectFit: strip ? 'fill' : 'contain' }
    : strip
      ? { width: '100%', height: STRIP_HEIGHT, objectFit: 'fill' }
      : { width: '100%', height: 'auto', maxHeight: '70vh', objectFit: 'contain' }

  return (
    <Card>
      <CardContent>
        <Stack direction="row" spacing={1} sx={{ alignItems: 'baseline', mb: 1 }}>
          <Typography variant="subtitle1">Превью</Typography>
          {natural && !placeholder && (
            <Typography variant="caption" color="text.secondary">
              {natural.w}×{natural.h} px
              {strip && stretch != null
                ? ` · растянуто по вертикали ×${stretch.toFixed(1)}: по горизонтали — вдоль щели, по вертикали — спектр`
                : ''}
            </Typography>
          )}
        </Stack>
        <Box
          ref={boxRef}
          sx={{
            position: 'relative',
            bgcolor: '#000',
            borderRadius: fullscreen ? 0 : 1,
            width: '100%',
            overflow: 'hidden',
            lineHeight: 0,
            minHeight: natural || placeholder ? undefined : 200,
            ...(fullscreen ? { display: 'flex', alignItems: 'center', justifyContent: 'center' } : {}),
          }}
        >
          {placeholder ? (
            <Box sx={{ minHeight: 200, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
              <Typography color="grey.500">{placeholder}</Typography>
            </Box>
          ) : (
            <>
              <img
                ref={imgRef}
                alt="preview"
                onLoad={onFrame}
                style={{ display: 'block', verticalAlign: 'top', ...imageStyle }}
              />
              <Tooltip title={fullscreen ? 'Выйти из полноэкранного режима (Esc)' : 'На весь экран'}>
                <IconButton
                  size="small"
                  onClick={toggleFullscreen}
                  sx={{ position: 'absolute', top: 8, right: 8, color: 'grey.300', bgcolor: 'rgba(0,0,0,0.45)', '&:hover': { bgcolor: 'rgba(0,0,0,0.7)' } }}
                >
                  {fullscreen ? <FullscreenExitIcon /> : <FullscreenIcon />}
                </IconButton>
              </Tooltip>
            </>
          )}
        </Box>
      </CardContent>
    </Card>
  )
}
