import EditOutlinedIcon from '@mui/icons-material/EditOutlined'
import { Box, Button, Chip, Dialog, DialogActions, DialogContent, DialogTitle, Stack, TextField, Typography } from '@mui/material'
import { useState, type Dispatch, type SetStateAction } from 'react'
import type { ProbePoint } from './CubeImage'

/** Names are local to this cube revision. Marker numbers stay stable across edits. */
export function ProbeList({ points, setPoints, chartColor, errors }: {
  points: ProbePoint[]
  setPoints: Dispatch<SetStateAction<ProbePoint[]>>
  chartColor: (id: number) => string
  errors: boolean[]
}) {
  const [editing, setEditing] = useState<ProbePoint | null>(null)
  const save = () => {
    if (!editing) return
    setPoints((previous) => previous.map((point) =>
      point.id === editing.id ? { ...point, name: editing.name?.trim() } : point))
    setEditing(null)
  }
  return (
    <Box sx={{ mt: 1 }}>
      <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: 'wrap', alignItems: 'center' }}>
        {points.map((point, index) => (
          <Chip key={point.id} variant="outlined" sx={{ '& .MuiChip-icon': { color: 'background.default', ml: 0.75 } }}
            icon={<Box component="span" sx={{ minWidth: 18, height: 18, borderRadius: '50%', bgcolor: chartColor(point.id),
              fontSize: 12, fontWeight: 600, textAlign: 'center', lineHeight: '18px' }}>{point.id}</Box>}
            label={<Stack component="span" direction="row" spacing={0.75} sx={{ alignItems: 'center' }}>
              {point.name && <Typography noWrap component="span" sx={{ fontSize: 13, maxWidth: 124 }}>{point.name}</Typography>}
              <Typography component="span" variant="caption" sx={{ color: errors[index] ? 'error.main' : 'text.secondary', flex: 'none' }}>
                {point.x}, {point.y}{errors[index] ? ' · ошибка' : ''}
              </Typography>
              <EditOutlinedIcon sx={{ color: 'text.secondary', fontSize: 14 }} />
            </Stack>}
            title={`${point.name || 'Точка ' + point.id} · ${point.x}, ${point.y} · Переименовать`}
            onClick={() => setEditing(point)}
            onDelete={() => setPoints((previous) => previous.filter((item) => item.id !== point.id))}
            aria-label={`Переименовать точку ${point.id} ${point.name ?? ''}. Координаты ${point.x}, ${point.y}. Delete — убрать`} />
        ))}
        <Button size="small" color="inherit" onClick={() => setPoints([])} sx={{ color: 'text.secondary' }}>Убрать все</Button>
      </Stack>
      <Dialog open={!!editing} onClose={() => setEditing(null)} aria-labelledby="probe-name-title" fullWidth maxWidth="xs">
        <Box component="form" onSubmit={(event) => { event.preventDefault(); save() }}>
          <DialogTitle id="probe-name-title">Переименовать точку {editing?.id}</DialogTitle>
          <DialogContent>
            <TextField autoFocus fullWidth margin="dense" label="Название точки" value={editing?.name ?? ''}
              slotProps={{ htmlInput: { maxLength: 32 } }}
              helperText="Оставьте поле пустым, чтобы сохранить только номер."
              onChange={(event) => editing && setEditing({ ...editing, name: event.target.value })} />
          </DialogContent>
          <DialogActions>
            <Button color="inherit" onClick={() => setEditing(null)}>Отмена</Button>
            <Button type="submit" variant="contained">Сохранить</Button>
          </DialogActions>
        </Box>
      </Dialog>
    </Box>
  )
}
