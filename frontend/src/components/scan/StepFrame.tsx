import ArrowForwardIcon from '@mui/icons-material/ArrowForward'
import { Box, Button, Stack, Typography } from '@mui/material'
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
  onNext?: (id: StepId) => void
}

/** Title, purpose and a «Далее» link around one scan step. */
export function StepFrame({ index, title, purpose, children, next, onNext }: StepFrameProps) {
  return (
    <Stack spacing={2.5} sx={{ minWidth: 0 }}>
      <Box>
        <Typography component="h2" variant="h6">
          <Box component="span" sx={{ color: 'text.secondary', mr: 1 }}>{index}</Box>
          {title}
        </Typography>
        <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5, maxWidth: 760 }}>{purpose}</Typography>
      </Box>
      {children}
      {next && onNext && (
        <Box>
          <Button endIcon={<ArrowForwardIcon />} onClick={() => onNext(next)}>Далее: {STEP_TITLES[next]}</Button>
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
