import { Box, Tooltip, Typography } from '@mui/material'
import { useQuery } from '@tanstack/react-query'
import { api } from '../../api/client'
import { describeLaserCalibration, rigLaserCalibration } from '../../constants/calibration'

type Tone = 'ok' | 'busy' | 'off' | 'warn'

const TONES: Record<Tone, string> = { ok: '#3fcf8e', busy: '#8189ff', off: '#5b616e', warn: '#f5b94a' }

function Item({ tone, text, hint }: { tone: Tone; text: string; hint?: string }) {
  const body = (
    <Box component="span" sx={{ display: 'inline-flex', alignItems: 'center', gap: 0.75, minWidth: 0 }}>
      <Box component="span" aria-hidden sx={{ width: 7, height: 7, borderRadius: '50%', flex: 'none', bgcolor: TONES[tone] }} />
      <Typography component="span" variant="caption" noWrap color="text.secondary">{text}</Typography>
    </Box>
  )
  return hint ? <Tooltip title={hint}>{body}</Tooltip> : body
}

/**
 * Bottom bar of every page: what is connected and which calibration is in
 * use. These facts are shown here only; pages do not repeat them.
 */
export function StatusBar() {
  const { data: camera } = useQuery({ queryKey: ['camera-status'], queryFn: api.getCameraStatus, refetchInterval: 2000 })
  const { data: slider } = useQuery({
    queryKey: ['slider-status'],
    queryFn: api.getSliderStatus,
    refetchInterval: (query) => (query.state.data?.connected ? 1000 : 5000),
  })
  const { data: calibration } = useQuery({ queryKey: ['calibration'], queryFn: api.getCalibration, staleTime: 60_000 })
  const laser = rigLaserCalibration(calibration?.profiles)

  const activity = camera?.recording_active
    ? 'запись'
    : camera?.dark_current_active
      ? 'тёмный ток'
      : camera?.busy_with
        ? camera.busy_with
        : camera?.preview_active
          ? 'превью'
          : null
  const cameraText = camera?.connected
    ? `${camera.model ?? 'Камера'}${camera.usb_speed ? ` · ${camera.usb_speed}` : ''}${activity ? ` · ${activity}` : ''}`
    : 'Камера не подключена'
  const power = slider?.external_power
    ? 'сеть'
    : slider?.battery_percent != null
      ? `батарея ${slider.battery_percent}%`
      : null
  const sliderText = slider?.connected
    ? `${slider.name ?? 'Слайдер'}${power ? ` · ${power}` : ''}${slider.control_available ? '' : ' · без управления'}`
    : 'Слайдер не подключён'

  return (
    <Box
      component="footer"
      sx={{
        display: 'flex', alignItems: 'center', flexWrap: 'wrap', columnGap: 2.5, rowGap: 0.5,
        px: 2, py: 0.5, minHeight: 28, borderTop: 1, borderColor: 'divider',
        bgcolor: (theme) => (theme.palette.mode === 'dark' ? '#0e0f11' : '#f0f1f4'),
        pb: 'max(4px, env(safe-area-inset-bottom))',
      }}
    >
      <Item tone={camera?.connected ? (activity ? 'busy' : 'ok') : 'off'} text={cameraText} hint={camera?.serial ? `Serial ${camera.serial}` : undefined} />
      <Item
        tone={slider?.connected ? (slider.low_battery || !slider.control_available ? 'warn' : 'ok') : 'off'}
        text={sliderText}
      />
      <Item
        tone={laser ? 'ok' : 'warn'}
        text={laser ? `Калибровка: ${describeLaserCalibration(laser)}` : 'Нет лазерной калибровки'}
        hint={laser ? `${laser.range_nm[0]}–${laser.range_nm[1]} нм = строки сенсора ${Math.round(laser.derived.rows_for_range[0])}–${Math.round(laser.derived.rows_for_range[1])}` : 'Установка → Калибровка'}
      />
    </Box>
  )
}
