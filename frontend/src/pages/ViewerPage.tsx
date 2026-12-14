import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  FormControl,
  InputLabel,
  MenuItem,
  Select,
  Slider,
  Stack,
  Tab,
  Tabs,
  TextField,
  Typography,
} from '@mui/material'
import { useQuery } from '@tanstack/react-query'
import { useEffect, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useSessionState, useSessionRef } from '../hooks/useSessionState'
import { api } from '../api/client'

export function ViewerPage() {
  const [params] = useSearchParams()
  const hsiFromUrl = params.get('hsi')
  const initializedCube = useSessionRef('viewer', 'initializedCube', '')
  const lastUrl = useSessionRef<string | null>('viewer', 'lastUrl', null)
  const [selectedId, setSelectedId] = useSessionState('viewer', 'selectedId', '')
  const [viewTab, setViewTab] = useSessionState('viewer', 'viewTab', 0)
  const [bandIndex, setBandIndex] = useSessionState('viewer', 'bandIndex', 0)
  const [rBand, setRBand] = useSessionState('viewer', 'rBand', 0)
  const [gBand, setGBand] = useSessionState('viewer', 'gBand', 0)
  const [bBand, setBBand] = useSessionState('viewer', 'bBand', 0)
  const [rgbUrl, setRgbUrl] = useState<string | null>(null)
  const [rgbError, setRgbError] = useState<string | null>(null)

  const { data: files } = useQuery({
    queryKey: ['hsi-files'],
    queryFn: api.listHsiFiles,
  })

  const fileList = useMemo(() => files?.files ?? [], [files?.files])

  const activeId = useMemo(() => {
    if (selectedId) return selectedId
    if (hsiFromUrl) return hsiFromUrl
    return fileList[0]?.hsi_id ?? ''
  }, [selectedId, hsiFromUrl, fileList])

  const activeFile = fileList.find((f) => f.hsi_id === activeId)

  const { data: hsiInfo, error: infoError } = useQuery({
    queryKey: ['hsi-info', activeId],
    queryFn: () => api.getHsiInfo(activeId),
    enabled: !!activeId,
  })

  useEffect(() => {
    if (hsiFromUrl && lastUrl.current !== hsiFromUrl) {
      lastUrl.current = hsiFromUrl
      setSelectedId(hsiFromUrl)
    }
  }, [hsiFromUrl, lastUrl, setSelectedId])

  useEffect(() => {
    if (!hsiInfo) return
    const signature = `${hsiInfo.hsi_id}:${hsiInfo.hsi_path}:${hsiInfo.bands}`
    if (initializedCube.current === signature) return
    initializedCube.current = signature
    setRgbUrl(null)
    const mid = Math.floor(hsiInfo.bands / 2)
    setBandIndex(mid)
    setRBand(Math.min(hsiInfo.bands - 1, Math.floor(hsiInfo.bands * 0.7)))
    setGBand(mid)
    setBBand(Math.floor(hsiInfo.bands * 0.2))
  }, [hsiInfo, initializedCube, setBandIndex, setRBand, setGBand, setBBand])

  useEffect(() => {
    return () => {
      if (rgbUrl) URL.revokeObjectURL(rgbUrl)
    }
  }, [rgbUrl])

  const bandImageUrl =
    activeId && hsiInfo ? `${api.hsiBandUrl(activeId, bandIndex)}?t=${bandIndex}&source=${encodeURIComponent(hsiInfo.hsi_path)}` : ''

  const wavelengthLabel =
    hsiInfo && hsiInfo.wavelengths_nm[bandIndex] != null
      ? `${hsiInfo.wavelengths_nm[bandIndex].toFixed(1)} nm`
      : `канал ${bandIndex}`

  const renderRgb = async (mode: 'simplified' | 'bands') => {
    if (!activeId) return
    setRgbError(null)
    try {
      const blob = await api.fetchHsiRgb(
        activeId,
        mode === 'simplified'
          ? { mode: 'simplified' }
          : { mode: 'bands', r_band: rBand, g_band: gBand, b_band: bBand },
      )
      if (rgbUrl) URL.revokeObjectURL(rgbUrl)
      setRgbUrl(URL.createObjectURL(blob))
    } catch (err) {
      setRgbError(err instanceof Error ? err.message : 'Ошибка синтеза RGB')
    }
  }

  return (
    <Stack spacing={3}>
      <Typography variant="h5">Просмотр HSI</Typography>

      <Card>
        <CardContent>
          <FormControl fullWidth sx={{ mb: 2 }}>
            <InputLabel>HSI куб</InputLabel>
            <Select value={activeId} label="HSI куб" onChange={(e) => setSelectedId(e.target.value)}>
              {fileList.map((f) => (
                <MenuItem key={f.hsi_id ?? f.path} value={f.hsi_id ?? ''}>
                  {f.name}
                  {f.format === 'envi' ? ' [ENVI]' : ''}
                </MenuItem>
              ))}
            </Select>
          </FormControl>

          {!activeId && (
            <Typography color="text.secondary">
              Нет собранных HSI. Выполните сборку на вкладке «Сборка HSI».
            </Typography>
          )}

          {infoError && <Alert severity="error">Не удалось загрузить куб</Alert>}

          {hsiInfo && (
            <Typography color="text.secondary" sx={{ mb: 2 }}>
              {hsiInfo.width}×{hsiInfo.height}, {hsiInfo.bands} каналов
              {hsiInfo.wavelengths_nm.length > 0 &&
                `, λ ${hsiInfo.wavelengths_nm[0].toFixed(0)}–${hsiInfo.wavelengths_nm.at(-1)?.toFixed(0)} nm`}
            </Typography>
          )}

          {activeFile && (
            <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} sx={{ mb: 2 }}>
              <Button size="small" variant="outlined" href={api.downloadUrl(activeFile.path)} target="_blank" rel="noreferrer">
                Скачать данные
              </Button>
              {activeFile.hdr_path && (
                <Button size="small" variant="outlined" href={api.downloadUrl(activeFile.hdr_path)} target="_blank" rel="noreferrer">
                  Скачать .hdr
                </Button>
              )}
            </Stack>
          )}

          {hsiInfo && hsiInfo.bands > 0 && (
            <>
              <Tabs value={viewTab} onChange={(_, v) => setViewTab(v)} sx={{ mb: 2 }}>
                <Tab label="По каналам" />
                <Tab label="Цветосинтез" />
              </Tabs>

              {viewTab === 0 && (
                <Stack spacing={2}>
                  <Typography>
                    Канал {bandIndex + 1} / {hsiInfo.bands} ({wavelengthLabel})
                  </Typography>
                  <Slider
                    min={0}
                    max={Math.max(0, hsiInfo.bands - 1)}
                    value={bandIndex}
                    onChange={(_, v) => setBandIndex(v as number)}
                    valueLabelDisplay="auto"
                  />
                  <Box sx={{ bgcolor: '#111', borderRadius: 2, p: 1, textAlign: 'center' }}>
                    <img src={bandImageUrl} alt={`band ${bandIndex}`} style={{ maxWidth: '100%', maxHeight: 480 }} />
                  </Box>
                </Stack>
              )}

              {viewTab === 1 && (
                <Stack spacing={2}>
                  <Button variant="contained" onClick={() => renderRgb('simplified')}>
                    Упрощённый RGB
                  </Button>

                  <Typography variant="subtitle2">RGB по индексам каналов</Typography>
                  <TextField label="R канал" type="number" value={rBand} onChange={(e) => setRBand(Number(e.target.value))} />
                  <TextField label="G канал" type="number" value={gBand} onChange={(e) => setGBand(Number(e.target.value))} />
                  <TextField label="B канал" type="number" value={bBand} onChange={(e) => setBBand(Number(e.target.value))} />
                  <Button variant="outlined" onClick={() => renderRgb('bands')}>
                    Собрать RGB
                  </Button>
                  {rgbError && <Alert severity="error">{rgbError}</Alert>}
                  {rgbUrl && (
                    <Box sx={{ bgcolor: '#111', borderRadius: 2, p: 1, textAlign: 'center' }}>
                      <img src={rgbUrl} alt="rgb" style={{ maxWidth: '100%', maxHeight: 480 }} />
                    </Box>
                  )}
                </Stack>
              )}
            </>
          )}
        </CardContent>
      </Card>
    </Stack>
  )
}
