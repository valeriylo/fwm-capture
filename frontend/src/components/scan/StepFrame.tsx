import ArrowForwardIcon from '@mui/icons-material/ArrowForward'
import ExpandMoreIcon from '@mui/icons-material/ExpandMore'
import { Box, Button, Collapse, Stack, Typography } from '@mui/material'
import { useId, useState } from 'react'
import type { ReactNode } from 'react'
import { STEP_TITLES } from '../../utils/scanSteps'
import type { StepId } from '../../utils/scanSteps'

interface StepFrameProps {
  index: number
  title: string
  /** What the step is for, one or two sentences. */
  purpose: ReactNode
  children: ReactNode
  next?: StepId
  /** The step's own work is done: offer the next step as the main action. */
  nextReady?: boolean
  onNext?: (id: StepId) => void
}

/**
 * Title, purpose and the way on around one scan step. The next step is
 * offered only once this one is done; until then the step's own button is
 * the one thing to do (the rail still opens any step).
 */
export function StepFrame({ index, title, purpose, children, next, nextReady, onNext }: StepFrameProps) {
  return (
    <Stack spacing={2.5} sx={{ minWidth: 0, maxWidth: index >= 8 ? 'none' : 940 }}>
      <Box>
        <Typography component="h2" variant="h6" tabIndex={-1} sx={{ outline: 'none' }}>
          <Box component="span" sx={{ color: 'text.secondary', mr: 1, fontVariantNumeric: 'tabular-nums' }}>{index}</Box>
          {title}
        </Typography>
        <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5, maxWidth: 720 }}>{purpose}</Typography>
      </Box>
      {children}
      {next && onNext && nextReady && (
        <Box>
          <Button variant="contained" endIcon={<ArrowForwardIcon />} onClick={() => onNext(next)}>Дальше: {STEP_TITLES[next]}</Button>
        </Box>
      )}
    </Stack>
  )
}

/** A bordered block inside a step. */
export function Panel({ title, children, action }: { title?: ReactNode; children: ReactNode; action?: ReactNode }) {
  return (
    <Box sx={{ border: 1, borderColor: 'divider', borderRadius: 2, bgcolor: 'background.paper', p: 2, minWidth: 0 }}>
      {(title || action) && (
        <Stack direction="row" spacing={1} sx={{ alignItems: 'center', mb: 1.5 }}>
          <Typography variant="subtitle2" sx={{ flex: 1 }}>{title}</Typography>
          {action}
        </Stack>
      )}
      {children}
    </Box>
  )
}

/** Details hidden until asked for (advanced settings, measurement tables). */
export function Disclosure({ title, children, defaultOpen = false }: { title: ReactNode; children: ReactNode; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(defaultOpen)
  const id = useId()
  return (
    <Box>
      <Button size="small" color="inherit" onClick={() => setOpen(!open)} aria-expanded={open} aria-controls={id}
        endIcon={<ExpandMoreIcon sx={{ transform: open ? 'rotate(180deg)' : 'none', transition: 'transform .15s' }} />}
        sx={{ color: 'text.secondary', px: 1, ml: -1 }}>
        {title}
      </Button>
      <Collapse in={open} id={id} unmountOnExit={false}>
        <Box sx={{ pt: 1.5 }}>{children}</Box>
      </Collapse>
    </Box>
  )
}
