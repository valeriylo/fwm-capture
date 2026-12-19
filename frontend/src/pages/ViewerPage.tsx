import FolderZipOutlinedIcon from '@mui/icons-material/FolderZipOutlined'
import { Alert, Box, Button, ButtonBase, LinearProgress, ListSubheader, MenuItem, Typography } from '@mui/material'
import { useQuery } from '@tanstack/react-query'
import { useEffect, useMemo } from 'react'
import { Link as RouterLink, useSearchParams } from 'react-router-dom'
import { api } from '../api/client'
import { CubeReview } from '../components/review/CubeReview'
import { CrumbMenu } from '../components/shell/CrumbMenu'
import { ShellSlot } from '../components/shell/ShellSlots'
import { useSessionState } from '../hooks/useSessionState'
import { MONO_FONT } from '../theme'
import type { FileEntry } from '../types/api'

function shortDate(iso?: string | null): string {
  if (!iso) return ''
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })
}

/** Identify a session by its earliest available scan, keeping the complete ID on hover. */
function sessionLabel(id: string, entries: FileEntry[]): string {
  if (!id) return 'Без данных о сессии'
  const first = entries.map((entry) => Date.parse(entry.camera_start_timestamp ?? '')).filter(Number.isFinite)
  const date = first.length ? new Date(Math.min(...first)).toLocaleString('ru-RU', {
    day: '2-digit', month: '2-digit', year: '2-digit', hour: '2-digit', minute: '2-digit',
  }) : id.slice(-6)
  return `Сессия · ${date}`
}

/**
 * «Архив съёмок»: any built cube. Sidebar: grouped by session, newest first.
 * Main: the cube workspace (components/review/CubeReview) — image, probe
 * points, spectra and how the cube was made, a check per part
 * (services/hsi/review.py). Export is its own screen (pages/ExportPage),
 * opened from the end of the cube's toolbar. The top bar switches cubes too.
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
  const groups = useMemo(() => {
    const sessions = new Map<string, FileEntry[]>()
    for (const cube of cubes) {
      const id = cube.session_id || ''
      if (!sessions.has(id)) sessions.set(id, [])
      sessions.get(id)!.push(cube)
    }
    return Array.from(sessions.entries())
  }, [cubes])
  const fromUrl = params.get('hsi')
  const activeId = fromUrl || (cubes.some((cube) => cube.hsi_id === remembered) ? remembered : cubes[0]?.hsi_id) || ''
  const active = cubes.find((cube) => cube.hsi_id === activeId)
  useEffect(() => {
    if (activeId && activeId !== remembered) setRemembered(activeId)
  }, [activeId, remembered, setRemembered])

  const review = useQuery({
    // A rebuild under the same name changes the file time.
    queryKey: ['hsi-review', activeId, active?.path, active?.modified_at],
    queryFn: () => api.getHsiReview(activeId),
    enabled: !!activeId,
  })

  return (
    <>
      <ShellSlot slot="sidebar">
        <Box component="nav" aria-label="Кубы" sx={{ display: 'flex', flexDirection: 'column', gap: 0.25, pl: 1.75 }}>
          {groups.map(([id, entries]) => (
            <Box key={id}>
              <Typography variant="caption" color="text.secondary" component="p" title={id} sx={{ px: 1, mt: 1, mb: 0.25, fontWeight: 600 }}>
                {sessionLabel(id, entries)}
              </Typography>
              {entries.map((cube) => {
                const on = cube.hsi_id === activeId
                return (
                  <ButtonBase key={cube.path} onClick={() => setParams({ hsi: cube.hsi_id ?? '' })} aria-current={on ? 'true' : undefined}
                    title={cube.name}
                    sx={{ justifyContent: 'flex-start', width: '100%', gap: 1, minHeight: 30, px: 1, borderRadius: 1, textAlign: 'left',
                      bgcolor: on ? 'action.selected' : 'transparent', '&:hover': { bgcolor: 'action.hover' } }}>
                    <Typography noWrap sx={{ flex: 1, minWidth: 0, fontSize: 13, color: on ? 'text.primary' : 'text.secondary', fontWeight: on ? 500 : 400 }}>
                      {cube.hsi_id}
                    </Typography>
                    <Typography sx={{ flex: 'none', fontFamily: MONO_FONT, fontSize: 11, color: 'text.secondary' }}>
                      {shortDate(cube.camera_start_timestamp ?? cube.modified_at)}
                    </Typography>
                  </ButtonBase>
                )
              })}
            </Box>
          ))}
        </Box>
      </ShellSlot>
      <ShellSlot slot="header">
        {activeId && <Typography sx={{ color: 'text.secondary' }}>/</Typography>}
        {activeId && (
          <CrumbMenu label={activeId} name={`Куб ${activeId}: открыть другой`}>
            {(close) => groups.flatMap(([id, entries]) => [
              <ListSubheader key={`session:${id}`} title={id} sx={{ lineHeight: '32px', fontSize: 12 }}>{sessionLabel(id, entries)}</ListSubheader>,
              ...entries.map((cube) => (
                <MenuItem key={cube.path} selected={cube.hsi_id === activeId} sx={{ gap: 2, fontSize: 14 }}
                  onClick={() => { close(); setParams({ hsi: cube.hsi_id ?? '' }) }}>
                  <Box component="span" sx={{ flex: 1 }}>{cube.hsi_id}</Box>
                  <Box component="span" sx={{ fontFamily: MONO_FONT, fontSize: 11, color: 'text.secondary' }}>
                    {shortDate(cube.camera_start_timestamp ?? cube.modified_at)}
                  </Box>
                </MenuItem>
              )),
            ])}
          </CrumbMenu>
        )}
      </ShellSlot>

      <Box sx={{ minWidth: 0, p: { xs: 2, md: 3 } }}>
        {files.isSuccess && !cubes.length && (
          <Alert severity="info">Собранных кубов нет. Соберите скан на шаге «Сборка и КСЯ».</Alert>
        )}
        {files.error && <Alert severity="error">{files.error.message}</Alert>}
        {review.isPending && activeId && <LinearProgress />}
        {review.error && <Alert severity="error">Куб {activeId}: {review.error.message}</Alert>}
        {review.data && (
          <CubeReview review={review.data} toolbarAction={
            <Button variant="contained" startIcon={<FolderZipOutlinedIcon />} component={RouterLink}
              to={`/viewer/export?hsi=${encodeURIComponent(activeId)}`} sx={{ height: 40 }}>
              Выгрузка
            </Button>
          } />
        )}
      </Box>
    </>
  )
}
