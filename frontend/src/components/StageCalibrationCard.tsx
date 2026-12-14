import { Alert, Button, Card, CardContent, FormControl, InputLabel, MenuItem, Select, Stack, Typography } from '@mui/material'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api } from '../api/client'
import type { PixelAspectResult } from '../types/api'

interface Props {
  recordings: Array<{ path: string; name: string }>
}

/**
 * Square-pixel (scale) calibration from a scan of an ID-1 bank card.
 *
 * Lives next to the laser calibration: both describe the rig, not a scan.
 * Stored per slider in data/calibration/stage/<device_id>.json and used by
 * auto-setup to pick the slider step per line. Independent of exposure, fps,
 * speed and vertical binning; horizontal binning is scaled automatically.
 */
export function StageCalibrationCard({ recordings }: Props) {
  const queryClient = useQueryClient()
  const [source, setSource] = useState('')
  const [result, setResult] = useState<PixelAspectResult | null>(null)
  const { data: profile } = useQuery({ queryKey: ['stage-profile'], queryFn: api.getStageProfile })

  const calibrate = useMutation({
    mutationFn: () => api.calibratePixelAspect({ source_path: source, object: 'id1_card', long_side: 'along' }),
    onSuccess: (value) => {
      setResult(value)
      queryClient.invalidateQueries({ queryKey: ['stage-profile'] })
    },
  })

  const calibrated = profile?.units_per_line != null
  const date = profile?.pixel_aspect_at ? new Date(profile.pixel_aspect_at).toLocaleDateString() : null

  return (
    <Card>
      <CardContent>
        <Stack spacing={1.5}>
          <Typography variant="h6">Масштаб: квадратный пиксель</Typography>
          <Typography variant="body2" color="text.secondary">
            Шаг слайдера на строку, при котором пиксель квадратный. Переделывать при смене высоты камеры
            или рабочего расстояния, объектива или зума и при заметно другой высоте объектов. Экспозиция,
            fps, скорость и биннинг на неё не влияют.
          </Typography>

          {calibrated ? (
            <Typography variant="body2">
              {profile!.units_per_line!.toFixed(1)} ед./строку при биннинге 1
              {profile?.mm_per_pixel ? ` · пиксель ${profile.mm_per_pixel.toFixed(4)} мм` : ''}
              {date ? ` · ${date}` : ''}
              {profile?.pixel_aspect_source ? ` · ${profile.pixel_aspect_source.split('/').pop()}` : ''}
            </Typography>
          ) : (
            <Alert severity="info">
              Не откалибровано. Отсканируйте банковскую карту (85.60×53.98 мм) длинной стороной вдоль хода
              слайдера, целиком внутри A↔B, и выберите эту запись.
            </Alert>
          )}

          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} sx={{ alignItems: { sm: 'center' } }}>
            <FormControl size="small" sx={{ minWidth: 260 }}>
              <InputLabel>Скан с картой</InputLabel>
              <Select value={source} label="Скан с картой" onChange={(event) => setSource(event.target.value)}>
                {recordings.map((file) => (
                  <MenuItem key={file.path} value={file.path}>
                    {file.name}
                  </MenuItem>
                ))}
              </Select>
            </FormControl>
            <Button variant="outlined" size="small" onClick={() => calibrate.mutate()} disabled={!source || calibrate.isPending}>
              {calibrate.isPending ? 'Считаю…' : calibrated ? 'Перекалибровать' : 'Калибровать по карте'}
            </Button>
          </Stack>

          {calibrate.error && <Alert severity="error">{calibrate.error.message}</Alert>}
          {result && (
            <Alert severity={result.warnings.length ? 'warning' : 'success'}>
              1 строка = {result.measurement.aspect.toFixed(3)} пикс. → шаг {result.square_units_per_line_1x.toFixed(1)} ед./строку
              {result.warnings.length ? ` (${result.warnings.join('; ')})` : ''}
            </Alert>
          )}
        </Stack>
      </CardContent>
    </Card>
  )
}
