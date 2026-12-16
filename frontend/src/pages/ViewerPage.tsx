import { Alert, Box, Button, ButtonBase, LinearProgress, Typography } from '@mui/material'
import { useQuery } from '@tanstack/react-query'
import { useEffect, useMemo } from 'react'
import { Link as RouterLink, useSearchParams } from 'react-router-dom'
import { api } from '../api/client'
import { CubeReview } from '../components/review/CubeReview'
import { ReviewSections } from '../components/review/ReviewSections'
import { ShellSlot } from '../components/shell/ShellSlots'
import { useSessionState } from '../hooks/useSessionState'
import { MONO_FONT } from '../theme'

function shortDate(iso?: string | null): string {
  if (!iso) return ''
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })
}

/**
 * «Просмотр» (milestone 5): any built cube. Sidebar: cubes, newest first.
 * Centre: the image, probe points and spectra (components/review/CubeReview).
 * Right: how the cube was made, a check per part (services/hsi/review.py).
 * Export is its own screen (pages/ExportPage).
 */
export function ViewerPage() {
  const [params, setParams] = useSearchParams()
  const [remembered, setRemembered] = useSessionState('viewer', 'selectedId', '')
  const files = useQuery({ queryKey: ['hsi-files'], queryFn: api.listHsiFiles })
  const cubes = useMemo(
    () => (files.data?.files ?? [])
      .filter((file) => file.hsi_id)
      .sort((a, b) => (b.modified_at ?? '').localeCompare(a.modified_at ?? '')),
    [files.data],
  )
  const fromUrl = params.get('hsi')
  const activeId = fromUrl || (cubes.some((cube) => cube.hsi_id === remembered) ? remembered : cubes[0]?.hsi_id) || ''
  const active = cubes.find((cube) => cube.hsi_id === activeId)
  useEffect(() => {
    if (activeId && activeId !== remembered) setRemembered(activeId)
  }, [activeId, remembered, setRemembered])

  const review = useQuery({
    // A rebuild under the same name changes the file time.
    queryKey: ['hsi-review', activeId, active?.modified_at],
    queryFn: () => api.getHsiReview(activeId),
    enabled: !!activeId,
  })

  return (
    <>
      <ShellSlot slot="sidebar">
        <Box component="nav" aria-label="Кубы" sx={{ display: 'flex', flexDirection: 'column', gap: 0.25, pl: 1.75 }}>
          {cubes.map((cube) => {
            const on = cube.hsi_id === activeId
            return (
              <ButtonBase key={cube.path} onClick={() => setParams({ hsi: cube.hsi_id ?? '' })} aria-current={on ? 'true' : undefined}
                sx={{ justifyContent: 'flex-start', gap: 1, minHeight: 30, px: 1, borderRadius: 1, textAlign: 'left',
                  bgcolor: on ? 'action.selected' : 'transparent', '&:hover': { bgcolor: 'action.hover' } }}>
                <Typography noWrap sx={{ flex: 1, minWidth: 0, fontSize: 13, color: on ? 'text.primary' : 'text.secondary', fontWeight: on ? 500 : 400 }}>
                  {cube.hsi_id}
                </Typography>
                <Typography sx={{ flex: 'none', fontFamily: MONO_FONT, fontSize: 11, color: 'text.secondary' }}>{shortDate(cube.modified_at)}</Typography>
              </ButtonBase>
            )
          })}
        </Box>
      </ShellSlot>
      <ShellSlot slot="header">
        {activeId && <Typography sx={{ color: 'text.secondary' }}>/</Typography>}
        <Typography noWrap sx={{ fontSize: 14, fontWeight: 600, minWidth: 0 }}>{activeId}</Typography>
        <Box sx={{ flex: 1 }} />
        {activeId && (
          <Button size="small" variant="contained" component={RouterLink} to={`/viewer/export?hsi=${encodeURIComponent(activeId)}`}>
            Выгрузка
          </Button>
        )}
      </ShellSlot>

      <Box sx={{ display: 'flex', flexWrap: 'wrap', minHeight: '100%' }}>
        <Box sx={{ flex: '999 1 560px', minWidth: 0, p: { xs: 2, md: 3 } }}>
          {files.isSuccess && !cubes.length && (
            <Alert severity="info">Собранных кубов нет. Соберите скан на шаге «Сборка и отражение».</Alert>
          )}
          {files.error && <Alert severity="error">{files.error.message}</Alert>}
          {review.isPending && activeId && <LinearProgress />}
          {review.error && <Alert severity="error">Куб {activeId}: {review.error.message}</Alert>}
          {review.data && <CubeReview review={review.data} />}
        </Box>
        {review.data && (
          <Box component="aside" aria-label="Как получен куб" sx={{ flex: '1 1 280px', maxWidth: { xs: '100%', lg: 340 },
            borderLeft: { lg: 1 }, borderTop: { xs: 1, lg: 0 }, borderColor: 'divider', px: 2.5, py: 1.5,
            bgcolor: (theme) => (theme.palette.mode === 'dark' ? '#0e0f11' : '#f7f8fa') }}>
            <Typography variant="subtitle2" sx={{ pt: 1 }}>Как получен куб</Typography>
            <ReviewSections sections={review.data.sections} />
          </Box>
        )}
      </Box>
    </>
  )
}
