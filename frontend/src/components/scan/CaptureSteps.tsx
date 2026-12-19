import { Alert, Box, Button, LinearProgress, Link, Stack, Typography } from '@mui/material'
import type { ScanWorkflow } from '../../hooks/useScanWorkflow'
import { MONO_FONT } from '../../theme'
import type { ScanState } from '../../types/api'
import type { StepId } from '../../utils/scanSteps'
import { describeFingerprint } from '../../utils/sessionDark'
import { AutoSetupPanel } from '../AutoSetupPanel'
import type { RigHardware } from '../../hooks/useRigHardware'
import { Panel } from './StepFrame'
import { ScanScenePreview } from './ScanScenePreview'

const SCAN_STATE_LABELS: Record<ScanState, string> = {
  pending: 'Подготовка',
  stage_unavailable: 'Нужно решение по слайдеру',
  moving_to_start: 'Перемещение к началу',
  arming_camera: 'Подготовка камеры',
  pre_roll: 'Предзапись',
  acquiring: 'Скан: от начала к концу',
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
export function AutoSetupStep({ flow }: { flow: ScanWorkflow }) {
  if (!flow.session) return <Alert severity="info">Нет сессии: подключите камеру.</Alert>
  return <AutoSetupPanel flow={flow} />
}

/**
 * Step 6: one dark frame per session, lens cap on (POST sessions/{id}/dark).
 * The backend subtracts it from every scan of the session with the same
 * exposure, gain, binning and ROI.
 *
 * One state, one message: recording / valid for these settings / taken with
 * other settings / none yet; a failed retake says the previous dark still
 * holds.
 */
export function DarkStep({ flow, onOpen }: { flow: ScanWorkflow; onOpen: (id: StepId) => void }) {
  const { dark, validDark, darkFits, darkRunning } = flow
  const blocked = !flow.session || flow.setupDirty || !flow.cameraConnected || flow.scanOpen || flow.autoSetupRunning || darkRunning || flow.recordDark.isPending || flow.busyElsewhere
  const record = () => flow.recordDark.mutate()
  const failed = dark?.state === 'failed' ? dark : null

  if (darkRunning) {
    return (
      <Panel>
        <Stack spacing={1.5}>
          <Typography>Крышка на объективе. Идёт запись: {dark?.frame_count ?? 0} из 35 кадров.</Typography>
          <LinearProgress variant="determinate" value={Math.min(100, ((dark?.frame_count ?? 0) / 35) * 100)} />
        </Stack>
      </Panel>
    )
  }

  return (
    <Stack spacing={2}>
      {flow.setupDirty && <Alert severity="warning" action={
        <Button size="small" onClick={() => onOpen('autosetup')}>Автонастройка</Button>
      }>Сначала примените изменения автонастройки.</Alert>}
      {failed && (
        <Alert severity="error">
          Не записан: {failed.error}.{validDark ? ` Прежний тёмный кадр (${validDark.frame_count} кадров) остаётся в силе.` : ''}
        </Alert>
      )}
      {darkFits && validDark ? (
        <Panel>
          <Stack spacing={1.5}>
            <Typography>
              Тёмный кадр сессии: {validDark.frame_count} кадров, {describeFingerprint(validDark.settings)}. Подходит к
              текущим параметрам и вычитается из сканов сам.
            </Typography>
            <Typography color="text.secondary" variant="body2">Снимите крышку с объектива перед сканом.</Typography>
            <Box>
              <Button size="small" color="inherit" onClick={record} disabled={blocked} sx={{ color: 'text.secondary' }}>
                Переснять
              </Button>
            </Box>
          </Stack>
        </Panel>
      ) : (
        <Panel>
          <Stack spacing={1.5}>
            {validDark && (
              <Typography color="warning.main">
                Есть тёмный кадр с другими параметрами ({describeFingerprint(validDark.settings)}): к текущим он не подходит.
              </Typography>
            )}
            {!flow.plan && !validDark && (
              <Typography color="text.secondary" variant="body2">
                Обычно его пишут после автонастройки, с её экспозицией и усилением.{' '}
                <Link component="button" type="button" onClick={() => onOpen('autosetup')} sx={{ verticalAlign: 'baseline' }}>
                  Открыть автонастройку
                </Link>
              </Typography>
            )}
            <Typography>Наденьте крышку на объектив и запишите 35 кадров с параметрами из панели «Съёмка».</Typography>
            <Box>
              <Button variant="contained" onClick={record} disabled={blocked}>Записать тёмный кадр</Button>
            </Box>
          </Stack>
        </Panel>
      )}
    </Stack>
  )
}

/** Step 7: the start → end pass, with progress and the remaining time. */
export function ScanRunStep({ flow, hw, onOpen }: { flow: ScanWorkflow; hw: RigHardware; onOpen: (id: StepId) => void }) {
  const { scan, scanOpen, cameraBusy } = flow
  const recording = scan?.recording
  const progress = scan?.progress
  const inMotion = scan?.state === 'acquiring' && scan.plan.stage_mode === 'automated'
  const waitingForB = inMotion && progress && progress.remaining_s == null
  const frames = recording?.frame_count ?? 0
  const elapsed = recording?.elapsed_s ?? 0
  const fps = recording?.measured_fps ?? (elapsed > 0 ? frames / elapsed : 0)
  const telemetry = scan?.telemetry
  const canStart = !!flow.session && flow.cameraConnected && !scanOpen && !flow.startScan.isPending && flow.pointsReady && !flow.staleRange && !flow.setupDirty
    && !flow.autoSetupRunning && !flow.darkRunning && !flow.busyElsewhere
  const canStop = scanOpen && scan?.state !== 'stage_unavailable' && scan?.state !== 'pending'
  // Without a matching dark the scan records, but reflectance cannot be built:
  // the main action is then the dark; recording anyway stays one click away.
  const rawOnly = !!flow.session && !flow.darkFits

  return (
    <Stack spacing={2}>
      {!flow.cameraConnected && <Alert severity="info">Подключите камеру (шаг «Оборудование»).</Alert>}
      {!scanOpen && flow.automated && !flow.pointsReady && <Alert severity="warning">Проверьте управление слайдером, начало и конец съёмки.</Alert>}
      {!scanOpen && (flow.staleRange || flow.setupDirty) && <Alert severity="warning"
        action={<Button color="inherit" size="small" onClick={() => onOpen('autosetup')}>Автонастройка</Button>}>
        {flow.staleRange ? 'После замера изменились слайдер или точки. Восстановите их или повторите замер.' : 'Примените изменения автонастройки перед сканом.'}
      </Alert>}
      {flow.session && !flow.automated && !cameraBusy && !flow.staleRange && (
        <Alert severity="warning">
          Слайдер без автоуправления: включите запись перед началом ручного прохода. Точной
          синхронизации движения и камеры в этом режиме нет.
        </Alert>
      )}
      {rawOnly && !scanOpen && (
        <Alert severity="warning" action={
          <Button color="inherit" size="small" onClick={() => onOpen('dark')} sx={{ whiteSpace: 'nowrap' }}>Записать тёмный кадр</Button>
        }>
          Без тёмного кадра с этими параметрами нельзя рассчитать КСЯ.
        </Alert>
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
        {!scanOpen && (
          <Button variant={rawOnly ? 'outlined' : 'contained'} size="large" onClick={() => flow.startScan.mutate()} disabled={!canStart}>
            {rawOnly ? 'Скан без КСЯ' : flow.automated ? 'Начать скан' : 'Начать запись'}
          </Button>
        )}
        {canStop && (
          <Button variant="contained" color="error" size="large" onClick={() => flow.stopScan.mutate()} disabled={flow.stopScan.isPending}>
            {flow.stopScan.isPending ? 'Останавливаю…' : 'Стоп'}
          </Button>
        )}
        {scan && <Typography color="text.secondary">{SCAN_STATE_LABELS[scan.state]}</Typography>}
      </Stack>

      {scanOpen && (
        <Stack spacing={1.5}>
          {scan && <ScanScenePreview scan={scan} />}
          {waitingForB && <Alert severity="info">
            {progress.from_position == null
              ? 'Сервер передаёт только число кадров. Положение каретки неизвестно.'
              : 'Ожидаем подтверждения остановки каретки в конце прохода.'}
          </Alert>}
          <StatGrid items={[
            { label: 'Кадров записано', value: String(frames) },
            { label: 'Прошло', value: formatTime(elapsed) },
            { label: 'Осталось', value: progress?.remaining_s != null ? formatTime(progress.remaining_s) : waitingForB ? 'До конца прохода' : '—' },
            { label: 'Кадров в секунду', value: fps > 0 ? fps.toFixed(1) : '—' },
          ]} />
        </Stack>
      )}

      {scan && !scanOpen && scan.state === 'completed' && (
        <Stack spacing={1.5}>
          <StatGrid items={[
            { label: 'Кадров записано', value: String(frames) },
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
