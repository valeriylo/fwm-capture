import { Alert, Box, Button, LinearProgress, Stack, Typography } from '@mui/material'
import type { ScanWorkflow } from '../../hooks/useScanWorkflow'
import { MONO_FONT } from '../../theme'
import type { ScanState } from '../../types/api'
import { describeFingerprint } from '../../utils/sessionDark'
import { AutoSetupPanel } from '../AutoSetupPanel'
import type { RigHardware } from '../../hooks/useRigHardware'
import { Panel } from './StepFrame'

const SCAN_STATE_LABELS: Record<ScanState, string> = {
  pending: 'Подготовка',
  stage_unavailable: 'Нужно решение по слайдеру',
  moving_to_start: 'Перемещение в A',
  arming_camera: 'Подготовка камеры',
  pre_roll: 'Предзапись',
  acquiring: 'Скан A → B',
  post_roll: 'Завершение прохода',
  processing: 'Обработка записи',
  completed: 'Готово',
  failed: 'Ошибка',
  cancelled: 'Отменено',
}

/** A row of labelled numbers (scan progress, scan results). */
export function StatGrid({ items }: { items: { label: string; value: string; tone?: 'ok' | 'warn' }[] }) {
  return (
    <Box sx={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(130px, 1fr))', gap: '1px', bgcolor: 'divider',
      border: 1, borderColor: 'divider', borderRadius: 2, overflow: 'hidden' }}>
      {items.map((item) => (
        <Box key={item.label} sx={{ bgcolor: 'background.paper', px: 1.5, py: 1.25 }}>
          <Typography variant="caption" color="text.secondary">{item.label}</Typography>
          <Typography sx={{ fontFamily: MONO_FONT, fontSize: 16, whiteSpace: 'nowrap',
            color: item.tone === 'warn' ? 'warning.main' : 'text.primary' }}>{item.value}</Typography>
        </Box>
      ))}
    </Box>
  )
}

const formatTime = (seconds: number) => {
  const total = Math.max(0, Math.ceil(seconds))
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`
}

/**
 * Step 5: exposure, gain, fps and slider speed from a light probe
 * (services/acquisition: auto-setup). The resulting plan lands in the session
 * and the page applies it to the capture settings by itself.
 */
export function AutoSetupStep({ flow, hw }: { flow: ScanWorkflow; hw: RigHardware }) {
  if (!flow.session) return <Alert severity="info">Нет сессии: подключите камеру.</Alert>
  return (
    <AutoSetupPanel
      sessionId={flow.session.session_id}
      automated={flow.automated}
      pointsReady={!!hw.sliderStatus?.points_ready}
      distanceUnits={flow.rangeUnits}
      disabled={flow.scanOpen || !flow.cameraConnected || flow.darkRunning}
      baseSettings={flow.cameraSettings}
      onApply={flow.restorePlan}
      onScanStarted={(scanId) => void flow.showScan(scanId)}
      onRunningChange={flow.setAutoSetupRunning}
      autoApplied
    />
  )
}

/**
 * Step 6: one dark frame per session, lens cap on (POST sessions/{id}/dark).
 * The backend subtracts it from every scan of the session with the same
 * exposure, gain, binning and ROI.
 */
export function DarkStep({ flow }: { flow: ScanWorkflow }) {
  const { dark, darkFits, darkRunning } = flow
  const blocked = !flow.session || !flow.cameraConnected || flow.scanOpen || flow.autoSetupRunning || darkRunning || flow.recordDark.isPending || flow.busyElsewhere
  return (
    <Stack spacing={2}>
      {!flow.plan && (
        <Alert severity="info">Сначала автонастройка: тёмный кадр снимается с её экспозицией и усилением.</Alert>
      )}
      <Panel>
        <Stack spacing={1.5}>
          <Typography>
            Наденьте крышку на объектив и запишите тёмный кадр: 35 кадров с параметрами из панели «Съёмка». После записи
            снимите крышку.
          </Typography>
          <Box>
            <Button variant={darkFits ? 'outlined' : 'contained'} onClick={() => flow.recordDark.mutate()} disabled={blocked}>
              {darkRunning ? `Запись… ${dark?.frame_count ?? 0} кадров` : darkFits ? 'Переснять тёмный кадр' : 'Записать тёмный кадр'}
            </Button>
          </Box>
          {darkRunning && <LinearProgress />}
        </Stack>
      </Panel>
      {dark?.state === 'failed' && (
        <Alert severity="error">
          Тёмный кадр: {dark.error}.{flow.validDark ? ` Прежний тёмный кадр (${flow.validDark.frame_count} кадров) остаётся в силе.` : ''}
        </Alert>
      )}
      {dark?.state === 'completed' && darkFits && (
        <Alert severity="success">Тёмный кадр сессии записан: {dark.frame_count} кадров. Снимите крышку: он вычитается из сканов автоматически.</Alert>
      )}
      {dark?.state === 'completed' && !darkFits && (
        <Alert severity="warning">
          Тёмный кадр снят с другими настройками ({describeFingerprint(dark.settings)}). Наденьте крышку и запишите заново.
        </Alert>
      )}
    </Stack>
  )
}

/** Step 7: the A → B pass, with progress and the remaining time. */
export function ScanRunStep({ flow, hw }: { flow: ScanWorkflow; hw: RigHardware }) {
  const { scan, scanOpen, cameraBusy } = flow
  const recording = scan?.recording
  const progress = scan?.progress
  const frames = recording?.frame_count ?? 0
  const elapsed = recording?.elapsed_s ?? 0
  const fps = recording?.measured_fps ?? (elapsed > 0 ? frames / elapsed : 0)
  const telemetry = scan?.telemetry
  const canStart = !!flow.session && flow.cameraConnected && !scanOpen && !flow.startScan.isPending && flow.pointsReady
    && !flow.autoSetupRunning && !flow.darkRunning && !flow.busyElsewhere

  return (
    <Stack spacing={2}>
      {!flow.cameraConnected && <Alert severity="info">Подключите камеру (шаг «Оборудование»).</Alert>}
      {flow.session && flow.automated && !flow.pointsReady && <Alert severity="warning">Задайте точки A и B.</Alert>}
      {flow.session && !flow.automated && !cameraBusy && (
        <Alert severity="warning">
          Слайдер без автоуправления: поставьте каретку в A, запустите её к B вручную и нажмите «Начать скан». Точной
          синхронизации движения и камеры в этом режиме нет.
        </Alert>
      )}
      {flow.session && !flow.darkFits && !scanOpen && (
        <Alert severity="warning">Нет тёмного кадра с этими настройками: скан запишется, но отражение не собрать.</Alert>
      )}
      {flow.busyElsewhere && <Alert severity="info">Камера занята: {hw.cameraStatus?.busy_with}.</Alert>}

      {scan?.state === 'stage_unavailable' && (
        <Alert severity="warning">
          <Stack spacing={1.5}>
            <Typography>{scan.error}</Typography>
            <Typography>Съёмка ещё не началась. Выберите дальнейшее действие.</Typography>
            <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1}>
              <Button variant="contained" onClick={() => flow.stageDecision.mutate('retry')} disabled={flow.stageDecision.isPending}>Повторить подключение</Button>
              <Button variant="outlined" onClick={() => flow.stageDecision.mutate('manual')} disabled={flow.stageDecision.isPending}>Продолжить вручную</Button>
              <Button color="inherit" onClick={() => flow.stageDecision.mutate('cancel')} disabled={flow.stageDecision.isPending}>Отмена</Button>
            </Stack>
          </Stack>
        </Alert>
      )}

      <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center', flexWrap: 'wrap', rowGap: 1 }}>
        <Button variant="contained" size="large" onClick={() => flow.startScan.mutate()} disabled={!canStart}>Начать скан</Button>
        <Button variant="contained" color="error" onClick={() => flow.stopScan.mutate()} disabled={!cameraBusy || flow.stopScan.isPending}>Стоп</Button>
        {scan && <Typography color="text.secondary">{SCAN_STATE_LABELS[scan.state]}</Typography>}
      </Stack>

      {scanOpen && (
        <Stack spacing={1.5}>
          {progress?.fraction != null ? <LinearProgress variant="determinate" value={progress.fraction * 100} /> : <LinearProgress />}
          <StatGrid items={[
            { label: 'Строки', value: `${frames}${progress?.expected_frames ? ` / ${progress.expected_frames}` : ''}` },
            { label: 'Прошло', value: formatTime(elapsed) },
            { label: 'Осталось', value: progress?.remaining_s != null ? formatTime(progress.remaining_s) : '—' },
            { label: 'Кадров в секунду', value: fps > 0 ? fps.toFixed(1) : '—' },
          ]} />
        </Stack>
      )}

      {scan && !scanOpen && scan.state === 'completed' && (
        <Stack spacing={1.5}>
          <StatGrid items={[
            { label: 'Строк', value: String(frames) },
            ...(telemetry?.motion_lines != null ? [{ label: 'Строк в движении', value: String(telemetry.motion_lines) }] : []),
            ...(telemetry?.measured_duration_s != null ? [{ label: 'Проход', value: `${telemetry.measured_duration_s.toFixed(1)} с` }] : []),
            ...(telemetry?.velocity_cv != null ? [{ label: 'Разброс скорости', value: `${(telemetry.velocity_cv * 100).toFixed(1)} %`, tone: telemetry.velocity_cv > 0.1 ? 'warn' as const : 'ok' as const }] : []),
            ...(telemetry?.frame_number_gaps != null ? [{ label: 'Пропущено кадров', value: String(telemetry.frame_number_gaps), tone: telemetry.frame_number_gaps > 0 ? 'warn' as const : 'ok' as const }] : []),
          ]} />
          {!!telemetry?.qc_flags.length && <Alert severity="warning">Проверка записи: {telemetry.qc_flags.join(', ')}</Alert>}
          {recording?.file_path && (
            <Typography variant="caption" color="text.secondary" sx={{ wordBreak: 'break-all' }}>Файл: {recording.file_path}</Typography>
          )}
        </Stack>
      )}
      {scan?.error && scan.state !== 'stage_unavailable' && <Alert severity="error">{scan.error}</Alert>}
    </Stack>
  )
}
