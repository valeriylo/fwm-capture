import { Alert, Box, Button, Chip, Dialog, DialogActions, DialogContent, DialogTitle, LinearProgress, Tooltip, Typography } from '@mui/material'
import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { AcquisitionInspector } from '../components/scan/AcquisitionInspector'
import { AutoSetupStep, DarkStep, ScanRunStep } from '../components/scan/CaptureSteps'
import { BuildStep, ViewStep } from '../components/scan/ResultSteps'
import { FocusStep, HardwareStep, RangeStep, SceneStep } from '../components/scan/SetupSteps'
import { StepFrame } from '../components/scan/StepFrame'
import { StepList } from '../components/scan/StepList'
import { ShellSlot } from '../components/shell/ShellSlots'
import { useRigHardware } from '../hooks/useRigHardware'
import { useScanWorkflow } from '../hooks/useScanWorkflow'
import { useSessionState } from '../hooks/useSessionState'
import { suggestedStep } from '../utils/scanSteps'
import type { StepId } from '../utils/scanSteps'

const ORDER: StepId[] = ['hardware', 'scene', 'range', 'focus', 'autosetup', 'dark', 'scan', 'build', 'view']

/** What each step is for (StepFrame "purpose"). */
const PURPOSE: Record<StepId, string> = {
  hardware: 'Камера по USB, слайдер по Bluetooth. Устройства с прошлого раза подключаются одной кнопкой.',
  scene: 'Объекты и полоса PTFE под щелью.',
  range: 'Начало и конец прохода. Слайдер ездит только между A и B.',
  focus: 'Резкость и диафрагма по живому превью.',
  autosetup: 'Замер света на проходе A ↔ B. Экспозиция, усиление, частота кадров и скорость слайдера подбираются сами.',
  dark: 'Сигнал сенсора без света. Один на сессию, вычитается из каждого скана с теми же настройками.',
  scan: 'Проход A → B с записью.',
  build: 'Быстрый просмотр, строки PTFE и куб отражения.',
  view: 'Цвет, спектры в точках и проверка каждого этапа.',
}

/** Steps whose work depends on the capture settings: the inspector is shown beside them. */
const WITH_SETTINGS = new Set<StepId>(['focus', 'autosetup', 'dark', 'scan'])

function sessionTitle(createdAt: string): string {
  const date = new Date(createdAt)
  return Number.isNaN(date.getTime())
    ? 'Сессия'
    : `Сессия ${date.toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })}`
}

/**
 * Slider scan as nine steps (milestone 4, docs/SCANNER_PIPELINE_RU.md).
 *
 * Layout: the steps in the app sidebar (ShellSlot "sidebar"), the session and
 * the Stop button in the top bar (ShellSlot "header"), the open step in the
 * middle, and the capture settings on the right for the steps that use them.
 * All state lives in useScanWorkflow; the step components only show it.
 */
export function ScanPage() {
  const hw = useRigHardware()
  const flow = useScanWorkflow(hw)
  const [chosen, setChosen] = useSessionState<StepId | null>('scan', 'step', null)
  const current = chosen ?? suggestedStep(flow.steps, { cameraConnected: flow.cameraConnected })
  const [confirmNew, setConfirmNew] = useState(false)
  /** Open a step and move keyboard focus to its heading. */
  const goTo = (id: StepId) => {
    setChosen(id)
    requestAnimationFrame(() => document.querySelector<HTMLElement>('main h2')?.focus())
  }

  // A scan that starts (also from auto-setup's «Сразу запустить скан») opens its step.
  const shownScan = useRef<string | null>(null)
  useEffect(() => {
    const id = flow.scanOpen ? flow.scan?.scan_id ?? null : null
    if (id && id !== shownScan.current) {
      shownScan.current = id
      setChosen('scan')
    }
  }, [flow.scanOpen, flow.scan?.scan_id, setChosen])

  const index = ORDER.indexOf(current)
  const next = ORDER[index + 1]
  const stepInfo = flow.steps[index]
  // Restored A/B are «past» but must be checked first: no «Дальше» until they are set again.
  const nextReady = stepInfo.state === 'done' || (stepInfo.state === 'past' && current !== 'range')
  // Stop is available for the whole scan, moving to A included; a pending
  // slider decision has its own buttons in step 7.
  const canStop = flow.scanOpen && flow.scan?.state !== 'stage_unavailable' && flow.scan?.state !== 'pending'
  const fraction = flow.scan?.progress?.fraction
  const activity = flow.scanOpen
    ? `Скан${fraction != null ? ` ${Math.round(fraction * 100)} %` : ''}`
    : flow.autoSetupRunning ? 'Автонастройка' : flow.darkRunning ? 'Тёмный кадр' : null

  const content: Record<Exclude<StepId, 'autosetup'>, ReactNode> = {
    hardware: <HardwareStep hw={hw} />,
    scene: <SceneStep flow={flow} />,
    range: <RangeStep hw={hw} />,
    focus: <FocusStep flow={flow} />,
    dark: <DarkStep flow={flow} onOpen={goTo} />,
    scan: <ScanRunStep flow={flow} hw={hw} onOpen={goTo} />,
    build: <BuildStep flow={flow} />,
    view: <ViewStep flow={flow} />,
  }

  return (
    <>
      <ShellSlot slot="sidebar">
        <StepList steps={flow.steps} selected={current} onSelect={goTo} />
      </ShellSlot>
      <ShellSlot slot="header">
        <Typography color="text.secondary">/</Typography>
        <Typography noWrap sx={{ fontSize: 14, fontWeight: 600, minWidth: 0, flexShrink: 0 }}>
          {flow.session ? sessionTitle(flow.session.created_at) : 'Нет сессии'}
        </Typography>
        {!flow.cameraConnected && flow.session && (
          <Tooltip title="Камера не подключена: открыта последняя сессия, её сканы можно собрать и посмотреть">
            <Chip size="small" variant="outlined" label="без камеры" />
          </Tooltip>
        )}
        {activity && <Chip size="small" color="primary" label={activity} />}
        <Box sx={{ flex: 1 }} />
        <Button size="small" color="inherit" onClick={() => setConfirmNew(true)}
          disabled={!flow.cameraConnected || flow.scanOpen || flow.darkRunning || flow.autoSetupRunning || flow.newSession.isPending}
          sx={{ color: 'text.secondary', display: { xs: 'none', sm: 'inline-flex' } }}>
          Новая сессия
        </Button>
        {canStop && (
          <Button size="small" variant="contained" color="error" onClick={() => flow.stopScan.mutate()} disabled={flow.stopScan.isPending}>
            {flow.stopScan.isPending ? 'Останавливаю…' : 'Стоп скана'}
          </Button>
        )}
      </ShellSlot>

      <Box sx={{ display: 'flex', flexWrap: 'wrap', minHeight: '100%' }}>
        <Box sx={{ flex: '999 1 560px', minWidth: 0, p: { xs: 2, md: 3 } }}>
          {flow.sessionLoading && !flow.session && <LinearProgress sx={{ mb: 2 }} />}
          {flow.sessionError && <Alert severity="error" sx={{ mb: 2 }}>Сессия: {flow.sessionError.message}</Alert>}
          {flow.error && <Alert severity="error" onClose={() => flow.setError(null)} sx={{ mb: 2 }}>{flow.error}</Alert>}

          {/* Auto-setup stays mounted: a probe keeps running while another step is open. */}
          <Box sx={{ display: current === 'autosetup' ? 'block' : 'none' }}>
            <StepFrame index={ORDER.indexOf('autosetup') + 1} title={flow.steps[4].title} purpose={PURPOSE.autosetup} next="dark"
              nextReady={flow.steps[4].state === 'done'} onNext={goTo}>
              <AutoSetupStep flow={flow} hw={hw} />
            </StepFrame>
          </Box>
          {current !== 'autosetup' && (
            <StepFrame index={index + 1} title={stepInfo.title} purpose={PURPOSE[current]} next={next} nextReady={nextReady} onNext={goTo}>
              {content[current]}
            </StepFrame>
          )}
        </Box>
        {WITH_SETTINGS.has(current) && (
          <Box sx={(theme) => ({ flex: '1 1 280px', maxWidth: { xs: '100%', lg: 340 }, p: 2.5,
            // Full shorthands: a responsive «borderLeft: 1» resets the colour to the text colour.
            borderLeft: { lg: `1px solid ${theme.palette.divider}` }, borderTop: { xs: `1px solid ${theme.palette.divider}`, lg: 'none' },
            bgcolor: theme.palette.mode === 'dark' ? '#0e0f11' : '#f7f8fa' })}>
            <AcquisitionInspector flow={flow} />
          </Box>
        )}
      </Box>

      <Dialog open={confirmNew} onClose={() => setConfirmNew(false)} aria-labelledby="new-session-title">
        <DialogTitle id="new-session-title">Новая сессия?</DialogTitle>
        <DialogContent>
          <Typography>
            Тёмный кадр и автонастройка этой сессии в новую не переносятся. Сканы и кубы остаются на диске. Нужна
            при смене света, объектива или сцены.
          </Typography>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setConfirmNew(false)}>Отмена</Button>
          <Button variant="contained" onClick={() => { flow.newSession.mutate(); setChosen(null); setConfirmNew(false) }}>
            Начать новую
          </Button>
        </DialogActions>
      </Dialog>
    </>
  )
}
