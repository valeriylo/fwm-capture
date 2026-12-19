import LinearScaleIcon from '@mui/icons-material/LinearScale'
import MenuOpenIcon from '@mui/icons-material/MenuOpen'
import MenuIcon from '@mui/icons-material/Menu'
import CameraAltIcon from '@mui/icons-material/CameraAlt'
import BuildIcon from '@mui/icons-material/Build'
import VisibilityIcon from '@mui/icons-material/Visibility'
import TuneIcon from '@mui/icons-material/Tune'
import Brightness3Icon from '@mui/icons-material/Brightness3'
import LinkIcon from '@mui/icons-material/Link'
import SettingsOutlinedIcon from '@mui/icons-material/SettingsOutlined'
import ThreeSixtyIcon from '@mui/icons-material/ThreeSixty'
import { useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode, Ref } from 'react'
import {
  Box, Button, Container, Dialog, DialogActions, DialogContent, DialogTitle, Drawer, FormControl,
  FormControlLabel, FormLabel, IconButton, Alert, LinearProgress, Link as MuiLink, Radio, RadioGroup, Stack, TextField,
  Typography, useMediaQuery,
} from '@mui/material'
import { useTheme } from '@mui/material/styles'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, Outlet, useLocation } from 'react-router-dom'
import { api } from '../api/client'
import { chooseOutputDirectory, hasFolderPicker } from '../utils/desktop'
import { useAppearance } from '../hooks/useAppearance'
import { NetworkSettings } from './NetworkSettings'
import { ZifonControl } from './ZifonControl'
import { ShellSlotsContext } from './shell/shellSlotsContext'
import { StatusBar } from './shell/StatusBar'
import universityDarkLogo from '../assets/samara-university-dark.svg'
import universityLightLogo from '../assets/samara-university-light.svg'

interface Section { path: string; label: string; icon: ReactNode }

/** The scanner workflow and its results. */
const MAIN_SECTIONS: Section[] = [
  { path: '/scan', label: 'Скан', icon: <LinearScaleIcon fontSize="small" /> },
  { path: '/viewer', label: 'Архив съёмок', icon: <VisibilityIcon fontSize="small" /> },
]
/**
 * «Установка»: the rig and the tools behind the scan steps. Rarely needed
 * during a scan, so they sit below the steps; nothing from the old tabs was
 * removed.
 */
const RIG_SECTIONS: Section[] = [
  { path: '/connection', label: 'Оборудование', icon: <LinkIcon fontSize="small" /> },
  { path: '/calibration', label: 'Калибровка', icon: <TuneIcon fontSize="small" /> },
  { path: '/build', label: 'Сборка вручную', icon: <BuildIcon fontSize="small" /> },
  { path: '/dark-current', label: 'Профили тёмного тока', icon: <Brightness3Icon fontSize="small" /> },
  { path: '/capture', label: 'Ручная съёмка', icon: <CameraAltIcon fontSize="small" /> },
]
const ALL_SECTIONS = [...MAIN_SECTIONS, ...RIG_SECTIONS]
const SIDEBAR_WIDTH = 264

/** Pages laid out edge to edge in the content area (their own panes). */
const FULL_BLEED = ['/scan', '/viewer']
const WIDE = ['/capture', '/dark-current', '/calibration']

function NavItem({ section, active, onClick }: { section: Section; active: boolean; onClick?: () => void }) {
  return (
    <Box
      component={Link}
      to={section.path}
      onClick={onClick}
      aria-current={active ? 'page' : undefined}
      sx={{
        display: 'flex', alignItems: 'center', gap: 1.25, minHeight: 32, px: 1, borderRadius: 1.5,
        color: active ? 'text.primary' : 'text.secondary', textDecoration: 'none', fontSize: 14,
        fontWeight: active ? 600 : 400, bgcolor: active ? 'action.selected' : 'transparent',
        '&:hover': { bgcolor: 'action.hover', color: 'text.primary' },
        '& svg': { opacity: 0.8 },
      }}
    >
      {section.icon}
      {section.label}
    </Box>
  )
}

export function Layout() {
  const theme = useTheme()
  const desktop = useMediaQuery(theme.breakpoints.up('md'))
  const mobile = useMediaQuery(theme.breakpoints.down('sm'))
  const location = useLocation()
  const { mode, setMode } = useAppearance()
  const [collapsed, setCollapsed] = useState(() => {
    try { return localStorage.getItem('sidebarCollapsed') === '1' } catch { return false }
  })
  const [drawerOpen, setDrawerOpen] = useState(false)
  const menuOpen = desktop ? !collapsed : drawerOpen
  const menuLabel = menuOpen ? 'Свернуть меню' : 'Развернуть меню'
  // The menu button is in the sidebar while it is open and in the top bar
  // while it is closed, at the same spot. Keyboard focus follows it across.
  const sidebarMenuButton = useRef<HTMLButtonElement>(null)
  const headerMenuButton = useRef<HTMLButtonElement>(null)
  const moveMenuFocus = useRef(false)
  useEffect(() => {
    if (!moveMenuFocus.current) return
    moveMenuFocus.current = false
    ;(collapsed ? headerMenuButton : sidebarMenuButton).current?.focus()
  }, [collapsed])
  const toggleMenu = () => {
    if (!desktop) return setDrawerOpen(!drawerOpen)
    moveMenuFocus.current = true
    setCollapsed(!collapsed)
    try { localStorage.setItem('sidebarCollapsed', collapsed ? '0' : '1') } catch { /* session only */ }
  }
  const menuButton = (ref: Ref<HTMLButtonElement>) => (
    <IconButton ref={ref} aria-label={menuLabel} title={menuLabel} aria-expanded={menuOpen} onClick={toggleMenu} sx={{ flex: 'none' }}>
      {menuOpen ? <MenuOpenIcon /> : <MenuIcon />}
    </IconButton>
  )
  const [sidebarSlot, setSidebarSlot] = useState<HTMLElement | null>(null)
  const [headerSlot, setHeaderSlot] = useState<HTMLElement | null>(null)
  const slots = useMemo(() => ({ sidebar: sidebarSlot, header: headerSlot }), [sidebarSlot, headerSlot])
  const current = ALL_SECTIONS.find((section) => location.pathname.startsWith(section.path))
  useEffect(() => setDrawerOpen(false), [location.pathname])

  const [settingsOpen, setSettingsOpen] = useState(() => new URLSearchParams(location.search).has('network'))
  const [zifonOpen, setZifonOpen] = useState(false)
  const [folderPicker, setFolderPicker] = useState(hasFolderPicker)
  useEffect(() => {
    const ready = () => setFolderPicker(hasFolderPicker())
    ready()
    window.addEventListener('pywebviewready', ready)
    return () => window.removeEventListener('pywebviewready', ready)
  }, [])
  const queryClient = useQueryClient()
  const [folderPath, setFolderPath] = useState('')
  const [folderMessage, setFolderMessage] = useState<{ severity: 'error' | 'success'; text: string } | null>(null)
  const [choosingFolder, setChoosingFolder] = useState(false)
  const output = useQuery({ queryKey: ['output-settings'], queryFn: api.getOutputSettings,
    enabled: settingsOpen, refetchOnWindowFocus: false })
  useEffect(() => {
    if (settingsOpen && output.data) { setFolderPath(output.data.directory); setFolderMessage(null) }
  }, [settingsOpen, output.data])
  const saveFolder = useMutation({
    mutationFn: () => api.setOutputDirectory(folderPath.trim()),
    onSuccess: async (settings) => {
      queryClient.setQueryData(['output-settings'], settings)
      await Promise.all(['recording-name', 'recordings', 'recording-files', 'hsi-files', 'hsi-info'].map((key) =>
        queryClient.invalidateQueries({ queryKey: [key] })))
      setFolderMessage({ severity: 'success', text: 'Папка для новых записей и сборок сохранена.' })
    },
    onError: (error: Error) => setFolderMessage({ severity: 'error', text: error.message }),
  })
  const folderBusy = saveFolder.isPending || choosingFolder
  const chooseFolder = async () => {
    setChoosingFolder(true); setFolderMessage(null)
    try {
      const selected = await chooseOutputDirectory(folderPath)
      if (selected) setFolderPath(selected)
    } catch { setFolderMessage({ severity: 'error', text: 'Не удалось открыть выбор папки. Введите путь вручную.' }) }
    finally { setChoosingFolder(false) }
  }
  const sidebarBg = mode === 'dark' ? '#0e0f11' : '#f0f1f4'
  const sidebar = (
    <Box
      component="nav"
      aria-label="Разделы программы"
      sx={{ width: SIDEBAR_WIDTH, height: '100%', display: 'flex', flexDirection: 'column', gap: 2, px: 1.25, pb: 1.25,
        bgcolor: sidebarBg, borderRight: 1, borderColor: 'divider', overflowY: 'auto',
        pt: desktop ? 0 : 'env(safe-area-inset-top)' }}
    >
      {/* The top bar's inner height (48 px less its border); the button 4 px from the edge as there. */}
      <Stack direction="row" spacing={1.25} sx={{ alignItems: 'center', mx: '-6px', minHeight: 47, flex: 'none' }}>
        {menuButton(sidebarMenuButton)}
        <Box aria-hidden sx={{ width: 18, height: 18, borderRadius: 1, flex: 'none',
          background: 'linear-gradient(90deg, #6d4cff, #2f8cff, #2fc67a, #f2d23a, #f07a2a, #d9363e)' }} />
        <Typography sx={{ fontWeight: 600, fontSize: 14 }}>Monitor Capture</Typography>
      </Stack>
      <Stack spacing={0.25}>
        {MAIN_SECTIONS.map((section) => (
          <Box key={section.path}>
            <NavItem section={section} active={current?.path === section.path} />
            {/* The open page puts its list here (ShellSlot "sidebar"): scan steps, cubes. */}
            {current?.path === section.path && <Box ref={setSidebarSlot} onClick={() => setDrawerOpen(false)} sx={{ '&:empty': { display: 'none' }, pt: 0.5, pb: 1 }} />}
          </Box>
        ))}
      </Stack>
      <Stack spacing={0.25}>
        <Typography variant="caption" color="text.secondary" sx={{ px: 1, pb: 0.5, fontWeight: 600 }}>Установка</Typography>
        {RIG_SECTIONS.map((section) => <NavItem key={section.path} section={section} active={current?.path === section.path} />)}
        <Box component="button" type="button" onClick={() => setZifonOpen(true)} aria-haspopup="dialog"
          sx={{ display: 'flex', alignItems: 'center', gap: 1.25, minHeight: 32, px: 1, borderRadius: 1.5, border: 0,
            bgcolor: 'transparent', color: 'text.secondary', font: 'inherit', fontSize: 14, cursor: 'pointer', textAlign: 'left',
            '&:hover': { bgcolor: 'action.hover', color: 'text.primary' }, '& svg': { opacity: 0.8 } }}>
          <ThreeSixtyIcon fontSize="small" />Zyfon
        </Box>
      </Stack>
      <Box sx={{ flex: 1 }} />
      <Stack spacing={1.5} sx={{ px: 1 }}>
        <Button size="small" color="inherit" startIcon={<SettingsOutlinedIcon />} onClick={() => setSettingsOpen(true)}
          sx={{ justifyContent: 'flex-start', color: 'text.secondary' }}>Настройки</Button>
        <Box component="img" src={mode === 'dark' ? universityDarkLogo : universityLightLogo}
          alt="Самарский университет" width={293} height={40} sx={{ width: 150, height: 'auto', opacity: 0.8 }} />
      </Stack>
    </Box>
  )

  const fullBleed = FULL_BLEED.some((path) => location.pathname.startsWith(path))
  const wide = WIDE.some((path) => location.pathname.startsWith(path))
  return (
    <ShellSlotsContext.Provider value={slots}>
      <Box sx={{ height: '100dvh', display: 'flex', bgcolor: 'background.default', color: 'text.primary' }}>
        {desktop
          ? <Box sx={{ flex: 'none', display: collapsed ? 'none' : 'block' }}>{sidebar}</Box>
          : <Drawer open={drawerOpen} onClose={() => setDrawerOpen(false)} keepMounted>{sidebar}</Drawer>}
        <Box sx={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column' }}>
          <Box component="header" sx={{ display: 'flex', alignItems: 'center', gap: 1.5, px: 2, minHeight: 48,
            borderBottom: 1, borderColor: 'divider', bgcolor: sidebarBg, pt: desktop ? 0 : 'env(safe-area-inset-top)' }}>
            {(!desktop || collapsed) && <Box sx={{ ml: '-12px', display: 'flex' }}>{menuButton(headerMenuButton)}</Box>}
            {/* Breadcrumbs: the section links back to its start from a page inside it. */}
            <Typography component="h1" sx={{ fontSize: 14, fontWeight: 600, display: { xs: fullBleed ? 'none' : 'block', sm: 'block' }, color: fullBleed ? 'text.secondary' : 'text.primary', flex: 'none' }}>
              {current && location.pathname !== current.path
                ? <MuiLink component={Link} to={current.path} color="inherit" underline="hover">{current.label}</MuiLink>
                : current?.label ?? 'Monitor Capture'}
            </Typography>
            {/* Pages add their title, state and main action here (ShellSlot "header"). */}
            <Box ref={setHeaderSlot} sx={{ flex: 1, minWidth: 0, display: 'flex', alignItems: 'center', gap: 1.5 }} />
          </Box>
          <Box component="main" sx={{ flex: 1, minHeight: 0, overflow: 'auto' }}>
            {fullBleed ? <Outlet /> : (
              <Container maxWidth={wide ? 'xl' : 'lg'} sx={{ pt: { xs: 2, sm: 3 },
                pb: location.pathname.startsWith('/capture') ? { xs: 'calc(160px + env(safe-area-inset-bottom))', lg: 3 } : 3, minWidth: 0 }}>
                <Outlet />
              </Container>
            )}
          </Box>
          <StatusBar />
        </Box>
      </Box>
      <Dialog open={zifonOpen} onClose={() => setZifonOpen(false)}
        aria-labelledby="zifon-window-title" fullScreen={mobile} fullWidth maxWidth="md">
        <DialogTitle id="zifon-window-title">Zyfon</DialogTitle>
        <ZifonControl onClose={() => setZifonOpen(false)} />
      </Dialog>
      <Dialog open={settingsOpen} onClose={() => { if (!folderBusy) setSettingsOpen(false) }}
        aria-labelledby="appearance-settings-title" fullScreen={mobile} maxWidth="sm" fullWidth>
        <DialogTitle id="appearance-settings-title">Настройки</DialogTitle>
        <DialogContent>
          <FormControl sx={{ mt: 1 }}>
            <FormLabel id="theme-mode-label">Тема программы</FormLabel>
            <RadioGroup aria-labelledby="theme-mode-label" value={mode} row
              onChange={(_, value) => { if (value === 'dark' || value === 'light') setMode(value) }}>
              <FormControlLabel value="dark" control={<Radio />} label="Тёмная" />
              <FormControlLabel value="light" control={<Radio />} label="Светлая" />
            </RadioGroup>
          </FormControl>
          <Stack spacing={1.5} sx={{ mt: 3 }}>
            <Typography variant="subtitle1">Установить папку для сохранения</Typography>
            {output.isPending && <LinearProgress aria-label="Загрузка папки сохранения" />}
            {output.error && <Alert severity="error">{(output.error as Error).message}</Alert>}
            <TextField label="Папка для сохранения" value={folderPath} fullWidth
              disabled={folderBusy || output.isPending || !!output.error}
              onChange={(event) => { setFolderPath(event.target.value); setFolderMessage(null) }} />
            <Typography variant="body2" color="text.secondary">Записи сохраняются в recordings, результаты сборки — в hsi. Существующие файлы остаются на своих местах.</Typography>
            <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1}>
              {folderPicker && <Button variant="outlined" disabled={folderBusy || output.isPending} onClick={chooseFolder}>Выбрать папку…</Button>}
              <Button variant="contained" disabled={folderBusy || !folderPath.trim() || !output.data || folderPath.trim() === output.data.directory}
                onClick={() => saveFolder.mutate()}>{saveFolder.isPending ? 'Сохраняем…' : 'Сохранить папку'}</Button>
            </Stack>
            {folderMessage && <Alert severity={folderMessage.severity}>{folderMessage.text}</Alert>}
          </Stack>
          <NetworkSettings />
        </DialogContent>
        <DialogActions><Button disabled={folderBusy} onClick={() => setSettingsOpen(false)}>Закрыть</Button></DialogActions>
      </Dialog>
    </ShellSlotsContext.Provider>
  )
}
