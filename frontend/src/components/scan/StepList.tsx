import { Box, Typography } from '@mui/material'
import { keyframes } from '@mui/material/styles'
import { MONO_FONT } from '../../theme'
import type { StepId, StepInfo, StepState } from '../../utils/scanSteps'

const spin = keyframes`to { transform: rotate(360deg); }`

function StepIcon({ state }: { state: StepState }) {
  if (state === 'done') {
    return (
      <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden style={{ flex: 'none' }}>
        <circle cx="8" cy="8" r="7" fill="#1d4d38" />
        <path d="M5 8.2l2 2 4-4.4" fill="none" stroke="#3fcf8e" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    )
  }
  if (state === 'active') {
    return (
      <Box component="svg" width={16} height={16} viewBox="0 0 16 16" aria-hidden sx={{ flex: 'none', animation: `${spin} 1.2s linear infinite` }}>
        <circle cx="8" cy="8" r="6.5" fill="none" stroke="#3a3f86" strokeWidth="2" />
        <path d="M8 1.5a6.5 6.5 0 0 1 5.6 9.8" fill="none" stroke="#8189ff" strokeWidth="2" strokeLinecap="round" />
      </Box>
    )
  }
  if (state === 'warn') {
    return (
      <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden style={{ flex: 'none' }}>
        <circle cx="8" cy="8" r="7" fill="#4a3a14" />
        <path d="M8 4.5v4.2M8 11.2v.1" stroke="#f5b94a" strokeWidth="1.8" strokeLinecap="round" />
      </svg>
    )
  }
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden style={{ flex: 'none' }}>
      <circle cx="8" cy="8" r="6.5" fill="none" stroke="#3a3d44" strokeWidth="1.5" strokeDasharray="2 2" />
    </svg>
  )
}

const STATE_NAMES: Record<StepState, string> = { done: 'готово', active: 'выполняется', warn: 'требует внимания', todo: 'не начато' }

/** The scan steps in the sidebar (placed there through ShellSlot "sidebar"). */
export function StepList({ steps, selected, onSelect }: { steps: StepInfo[]; selected: StepId; onSelect: (id: StepId) => void }) {
  return (
    <Box component="ol" aria-label="Шаги сканирования" sx={{ listStyle: 'none', m: 0, p: 0, display: 'flex', flexDirection: 'column', gap: '2px' }}>
      {steps.map((step, index) => {
        const current = step.id === selected
        return (
          <li key={step.id}>
            <Box
              component="button"
              type="button"
              onClick={() => onSelect(step.id)}
              aria-current={current ? 'step' : undefined}
              aria-label={`${index + 1}. ${step.title}: ${STATE_NAMES[step.state]}${step.detail ? `, ${step.detail}` : ''}`}
              sx={{
                width: '100%', display: 'flex', alignItems: 'center', gap: 1, minHeight: 30, pl: 1.75, pr: 1,
                border: 0, borderRadius: 1.5, font: 'inherit', fontSize: 13, textAlign: 'left', cursor: 'pointer',
                bgcolor: current ? 'action.selected' : 'transparent',
                color: step.state === 'todo' && !current ? 'text.secondary' : 'text.primary',
                fontWeight: current ? 600 : 400,
                '&:hover': { bgcolor: 'action.hover' },
                '&:focus-visible': { outline: '2px solid', outlineColor: 'primary.main', outlineOffset: -2 },
              }}
            >
              <StepIcon state={step.state} />
              <Box component="span" sx={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{step.title}</Box>
              {step.detail && (
                <Typography component="span" sx={{ fontFamily: MONO_FONT, fontSize: 11, flex: 'none', color: step.state === 'warn' ? 'warning.main' : 'text.secondary', whiteSpace: 'nowrap' }}>
                  {step.detail}
                </Typography>
              )}
            </Box>
          </li>
        )
      })}
    </Box>
  )
}
