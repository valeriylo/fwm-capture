import LinearScaleIcon from '@mui/icons-material/LinearScale'
import { useEffect, useState } from 'react'
import MenuIcon from '@mui/icons-material/Menu'
import CameraAltIcon from '@mui/icons-material/CameraAlt'
import BuildIcon from '@mui/icons-material/Build'
import VisibilityIcon from '@mui/icons-material/Visibility'
import TuneIcon from '@mui/icons-material/Tune'
import Brightness3Icon from '@mui/icons-material/Brightness3'
import LinkIcon from '@mui/icons-material/Link'
import SettingsOutlinedIcon from '@mui/icons-material/SettingsOutlined'
import {
  AppBar, Box, Button, Chip, Container, Dialog, DialogActions, DialogContent,
  DialogTitle, FormControl, FormControlLabel, FormLabel, IconButton,
  Alert, LinearProgress, Menu, MenuItem, Radio, RadioGroup, Stack, Tab, Tabs, TextField, Toolbar, Tooltip, Typography, useMediaQuery,
} from '@mui/material'
import { useTheme } from '@mui/material/styles'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { api } from '../api/client'
import { chooseOutputDirectory, hasFolderPicker } from '../utils/desktop'
import { useAppearance } from '../hooks/useAppearance'
import { NetworkSettings } from './NetworkSettings'
import { ZifonControl } from './ZifonControl'
import universityDarkLogo from '../assets/samara-university-dark.svg'
import universityLightLogo from '../assets/samara-university-light.svg'

const tabs = [
  { path: '/connection', label: 'Подключение', icon: <LinkIcon fontSize="small" /> },
  { path: '/calibration', label: 'Калибровка', icon: <TuneIcon fontSize="small" /> },
  { path: '/scan', label: 'Скан слайдером', icon: <LinearScaleIcon fontSize="small" /> },
  { path: '/capture', label: 'Съёмка', icon: <CameraAltIcon fontSize="small" /> },
  { path: '/dark-current', label: 'Темновые токи', icon: <Brightness3Icon fontSize="small" /> },
  { path: '/build', label: 'Сборка HSI', icon: <BuildIcon fontSize="small" /> },
  { path: '/viewer', label: 'Просмотр', icon: <VisibilityIcon fontSize="small" /> },
]

export function Layout() {
  const theme = useTheme()
  const mobile = useMediaQuery(theme.breakpoints.down('sm'))
  const [menuAnchor, setMenuAnchor] = useState<HTMLElement | null>(null)
  const location = useLocation()
  const navigate = useNavigate()
  const current = tabs.findIndex((t) => location.pathname.startsWith(t.path))
  const { mode, setMode } = useAppearance()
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
  const { data: status } = useQuery({
    queryKey: ['camera-status'], queryFn: api.getCameraStatus, refetchInterval: 2000,
  })
  const hasStatus = status?.connected || status?.preview_active || status?.dark_current_active || status?.recording_active

  return (
    <Box sx={{ minHeight: '100dvh', bgcolor: 'background.default' }}>
      <AppBar position="sticky" color="transparent" elevation={0}
        sx={{ bgcolor: 'background.paper', backgroundImage: 'none', color: 'text.primary', pt: 'env(safe-area-inset-top)' }}>
        <Toolbar sx={{ gap: 1, flexWrap: 'wrap', py: { xs: 1, sm: 1.5 }, minHeight: { xs: 64, sm: 80 } }}>
          <Box sx={{ display: 'flex', flex: 1, minWidth: 0, gap: { xs: 1, sm: 2 },
            flexDirection: { xs: 'column', sm: 'row' }, alignItems: { xs: 'flex-start', sm: 'center' } }}>
            <Box component="img" src={mode === 'dark' ? universityDarkLogo : universityLightLogo}
              alt="Самарский университет" width={293} height={40}
              sx={{ width: { xs: 140, sm: 220 }, height: 'auto', flexShrink: 0 }} />
            <Typography component="h1" variant="h6" sx={{ minWidth: 0, fontWeight: 700, lineHeight: 1.25,
              fontSize: { xs: 16, sm: 22 }, borderLeft: { xs: 0, sm: 1 }, borderColor: 'divider', pl: { xs: 0, sm: 2 } }}>
              Monitor Capture{' '}
              <Box component="span" sx={{ display: { xs: 'none', sm: 'block' }, fontSize: { xs: 12, sm: 14 }, fontWeight: 400,
                color: 'text.secondary', mt: 0.5 }}>by Samara University</Box>
            </Typography>
          </Box>
          {hasStatus && <Box sx={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 0.75,
            order: { xs: 3, md: 2 }, width: { xs: '100%', md: 'auto' }, '& .MuiChip-root': { maxWidth: '100%' } }}>
            {status?.connected && <Chip size="small" label="Камера подключена" color="success" />}
            {status?.preview_active && <Chip size="small" label="Preview" color="info" />}
            {status?.dark_current_active && <Chip size="small" label="Съёмка тёмного тока" color="warning" />}
            {status?.recording_active && <Chip size="small" label="Запись" color="warning" />}
          </Box>}
          <Tooltip title="Настройки">
            <IconButton aria-label="Настройки" onClick={() => setSettingsOpen(true)}
              sx={{ order: { xs: 2, md: 3 }, alignSelf: 'center', border: 1, borderColor: 'divider', borderRadius: 2 }}>
              <SettingsOutlinedIcon />
            </IconButton>
          </Tooltip>
        </Toolbar>
        <Box component="nav" aria-label="Разделы программы"
          sx={{ bgcolor: mode === 'dark' ? '#111b29' : '#e9eff6', borderTop: 1, borderBottom: 1, borderColor: 'divider' }}>
          <Container maxWidth="lg" sx={{ display: 'flex', alignItems: 'center', gap: 1, minWidth: 0 }}>
            <Button color="inherit" startIcon={<MenuIcon />} aria-label="Выбрать раздел"
              aria-haspopup="menu" aria-controls={menuAnchor ? 'mobile-sections' : undefined}
              aria-expanded={!!menuAnchor} onClick={event => setMenuAnchor(event.currentTarget)}
              sx={{ display: { xs: 'inline-flex', sm: 'none' }, minWidth: 0, flex: 1, justifyContent: 'flex-start' }}>
              {tabs[current === -1 ? 0 : current].label}
            </Button>
            <Menu id="mobile-sections" anchorEl={menuAnchor} open={!!menuAnchor} onClose={() => setMenuAnchor(null)}>
              {tabs.map((tab, index) => <MenuItem key={tab.path} selected={index === current}
                component={Link} to={tab.path} onClick={() => setMenuAnchor(null)} sx={{ gap: 1.5 }}>
                {tab.icon}{tab.label}
              </MenuItem>)}
            </Menu>
            <Tabs value={current === -1 ? 0 : current}
              onChange={(_, v) => navigate(tabs[v].path)} aria-label="Разделы программы"
              variant="scrollable" scrollButtons="auto" allowScrollButtonsMobile
              sx={{ display: { xs: 'none', sm: 'flex' }, minWidth: 0, flex: 1, '& .MuiTabs-indicator': { height: 3, borderRadius: '3px 3px 0 0' } }}>
              {tabs.map((tab) => <Tab key={tab.path} label={tab.label} icon={tab.icon} iconPosition="start"
                component={Link} to={tab.path} sx={{ textTransform: 'none', minHeight: 56,
                  fontWeight: 500, '&.Mui-selected': { fontWeight: 700 } }} />)}
            </Tabs>
            <Button variant="outlined" onClick={() => setZifonOpen(true)} aria-haspopup="dialog"
              sx={{ flexShrink: 0 }}>Zyfon</Button>
          </Container>
        </Box>
      </AppBar>
      <Container component="main" maxWidth={['/capture', '/scan', '/dark-current', '/calibration'].some(path => location.pathname.startsWith(path)) ? 'xl' : 'lg'} sx={{ pt: { xs: 2, sm: 3 }, pb: location.pathname.startsWith('/capture') ? { xs: 'calc(160px + env(safe-area-inset-bottom))', lg: 3 } : 3, minWidth: 0 }}><Outlet /></Container>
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
    </Box>
  )
}
