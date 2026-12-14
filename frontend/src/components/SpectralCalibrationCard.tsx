import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  FormControl,
  InputLabel,
  LinearProgress,
  MenuItem,
  Select,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  TextField,
  Typography,
} from '@mui/material'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api } from '../api/client'
import type { FileEntry, SpectralCalibration, SpectralLaserCalibrationResult } from '../types/api'

interface Props {
  profile: string
  recordings: FileEntry[]
}

function CalibrationSummary({ calibration }: { calibration: SpectralCalibration }) {
  const roi = calibration.derived.recommended_capture_roi
  const [lo, hi] = calibration.range_nm
  const [first, last] = calibration.derived.rows_for_range
  return (
    <Box sx={{ display: 'grid', gridTemplateColumns: 'max-content 1fr', columnGap: 2, rowGap: 0.5 }}>
      <Typography color="text.secondary">Нулевой порядок</Typography>
      <Typography>строка {calibration.zero_order_row.toFixed(1)}</Typography>
      <Typography color="text.secondary">{lo}–{hi} нм</Typography>
      <Typography>
        строки сенсора {first.toFixed(0)}–{last.toFixed(0)} ({calibration.side < 0 ? '−1' : '+1'} порядок,{' '}
        {calibration.derived.nm_per_row_at_center.toFixed(3)} нм/строку)
      </Typography>
      <Typography color="text.secondary">ROI захвата</Typography>
      <Typography>
        x {roi.x}, y {roi.y}, {roi.width}×{roi.height}
      </Typography>
      <Typography color="text.secondary">Метод</Typography>
      <Typography>
        {calibration.method === 'laser_2nd_order' ? 'лазер, 1-й и 2-й порядок' : 'лазер, линейная'}
        {calibration.created_at ? ` · ${new Date(calibration.created_at).toLocaleString()}` : ''}
      </Typography>
    </Box>
  )
}

export function SpectralCalibrationCard({ profile, recordings }: Props) {
  const queryClient = useQueryClient()
  const [sourcePath, setSourcePath] = useState('')
  const [laserNm, setLaserNm] = useState(532)
  const [offsetY, setOffsetY] = useState('')
  const [result, setResult] = useState<SpectralLaserCalibrationResult | null>(null)

  const { data: calibration } = useQuery({ queryKey: ['calibration'], queryFn: api.getCalibration })
  const current = calibration?.profiles.find((item) => item.name === profile)?.spectral

  const run = useMutation({
    mutationFn: () =>
      api.calibrateSpectralLaser(profile, {
        source_path: sourcePath,
        laser_nm: laserNm,
        sensor_offset_y: offsetY.trim() === '' ? null : Number(offsetY),
        save: true,
      }),
    onSuccess: (data) => {
      setResult(data)
      void queryClient.invalidateQueries({ queryKey: ['calibration'] })
    },
  })

  const shown = result?.calibration ?? current

  return (
    <Card>
      <CardContent>
        <Stack spacing={2}>
          <Typography variant="h6">Спектральная калибровка ({profile})</Typography>
          <Typography variant="body2" color="text.secondary">
            Запишите кадры, где лазер светит на линию сканирования: лазер неподвижно в поле щели или
            проход слайдера через пятно лазера. Нужен широкий кадр (без ROI или с ROI, где видны нулевой
            порядок и линия лазера). По нулевому порядку и линиям лазера (1-й и 2-й порядок) рассчитываются
            длины волн каждой строки и ROI захвата.
          </Typography>

          {shown ? (
            <CalibrationSummary calibration={shown} />
          ) : (
            <Alert severity="warning">Калибровки нет: длины волн берутся из статического списка профиля.</Alert>
          )}

          <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', md: '2fr 1fr 1fr' }, gap: 1 }}>
            <FormControl fullWidth>
              <InputLabel>Запись с лазером</InputLabel>
              <Select value={sourcePath} label="Запись с лазером" onChange={(event) => setSourcePath(event.target.value)}>
                {recordings.map((file) => (
                  <MenuItem key={file.path} value={file.path}>
                    {file.name}
                  </MenuItem>
                ))}
              </Select>
            </FormControl>
            <TextField
              label="Лазер, нм"
              type="number"
              value={laserNm}
              onChange={(event) => setLaserNm(Number(event.target.value))}
            />
            <TextField
              label="Первая строка сенсора"
              type="number"
              placeholder="из метаданных"
              value={offsetY}
              onChange={(event) => setOffsetY(event.target.value)}
            />
          </Box>
          <Box>
            <Button variant="contained" onClick={() => run.mutate()} disabled={!sourcePath || run.isPending}>
              Калибровать по лазеру
            </Button>
          </Box>
          {run.isPending && <LinearProgress />}
          {run.error && <Alert severity="error">{run.error.message}</Alert>}

          {result && (
            <Stack spacing={1}>
              <Alert severity={result.warnings.length ? 'warning' : 'success'}>
                Кадров с лазером: {result.laser_frames} из {result.frames_total}
                {result.symmetry_error_rows != null
                  ? ` · симметрия ±1 порядков: ${result.symmetry_error_rows.toFixed(2)} строки`
                  : ''}
                {result.saved_path ? ' · сохранено' : ''}
              </Alert>
              {result.warnings.map((warning) => (
                <Alert key={warning} severity="warning">
                  {warning}
                </Alert>
              ))}
              <Table size="small">
                <TableHead>
                  <TableRow>
                    <TableCell>Линия</TableCell>
                    <TableCell align="right">Строка сенсора</TableCell>
                    <TableCell align="right">Модель, нм</TableCell>
                    <TableCell align="right">Ширина, строк</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {result.calibration.lines.map((line) => (
                    <TableRow key={`${line.label}-${line.sensor_row}`}>
                      <TableCell>
                        {line.label}
                        {line.used_in_fit ? ' ✓' : ''}
                      </TableCell>
                      <TableCell align="right">{line.sensor_row.toFixed(2)}</TableCell>
                      <TableCell align="right">{line.predicted_nm != null ? line.predicted_nm.toFixed(1) : '—'}</TableCell>
                      <TableCell align="right">{line.fwhm_rows != null ? line.fwhm_rows.toFixed(1) : '—'}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </Stack>
          )}
        </Stack>
      </CardContent>
    </Card>
  )
}
