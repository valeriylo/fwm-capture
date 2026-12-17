import { Box, Stack, Typography, useTheme } from '@mui/material'
import type { ReviewSection, ReviewState } from '../../types/api'
import { MONO_FONT } from '../../theme'

const STATE_LABEL: Record<ReviewState, string> = {
  ok: 'в порядке',
  warn: 'требует внимания',
  bad: 'ошибка',
  unknown: 'нет данных',
}

/** Check result icon; the state is also given in words for screen readers. */
export function StateIcon({ state }: { state: ReviewState }) {
  const theme = useTheme()
  const color = { ok: theme.palette.success.main, warn: theme.palette.warning.main, bad: theme.palette.error.main,
    unknown: theme.palette.text.disabled }[state]
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" role="img" aria-label={STATE_LABEL[state]} style={{ flex: 'none' }}>
      {state === 'unknown' ? (
        <circle cx="8" cy="8" r="6.5" fill="none" stroke={color} strokeWidth="1.5" strokeDasharray="2 2" />
      ) : (
        <circle cx="8" cy="8" r="7" fill={color} opacity={0.2} />
      )}
      {state === 'ok' && <path d="M5 8.2l2 2 4-4.4" fill="none" stroke={color} strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />}
      {state === 'warn' && <path d="M8 4.5v4.2M8 11.2v.1" stroke={color} strokeWidth="1.8" strokeLinecap="round" />}
      {state === 'bad' && <path d="M5.5 5.5l5 5M10.5 5.5l-5 5" stroke={color} strokeWidth="1.8" strokeLinecap="round" />}
    </svg>
  )
}

/**
 * Where a cube came from (services/hsi/review.py): one block per part, its
 * check next to its facts. Values are shown once; the order is the order of
 * the pipeline.
 */
export function ReviewSections({ sections, width }: { sections: ReviewSection[]; width: number }) {
  const columns = width >= 1620 ? 6 : width >= 810 ? 3 : width >= 540 ? 2 : 1
  return (
    <Box sx={{ display: 'grid', gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`, gap: 1 }}>
      {sections.map((section) => (
        <Box key={section.id} component="section" aria-label={section.title}
          sx={{ px: 1.5, py: 1.25, border: 1, borderRadius: 1.5, borderColor: 'divider', bgcolor: 'background.paper', minWidth: 0 }}>
          <Stack direction="row" spacing={1} sx={{ alignItems: 'center', mb: 0.5 }}>
            {section.state && <StateIcon state={section.state} />}
            <Typography variant="subtitle2" sx={{ fontSize: 13 }}>{section.title}</Typography>
          </Stack>
          {section.value && <Typography sx={{ fontSize: 13, mb: section.detail ? 0.5 : 0 }}>{section.value}</Typography>}
          {section.detail && (
            <Typography sx={{ fontSize: 12, color: section.state === 'bad' ? 'error.main' : 'text.secondary' }}>
              {section.detail}
            </Typography>
          )}
          {section.facts.length > 0 && (
            <Box component="dl" sx={{ display: 'grid', gridTemplateColumns: 'auto minmax(0, 1fr)', columnGap: 1, rowGap: 0.25, m: 0, mt: 0.5 }}>
              {section.facts.map((fact) => (
                <Box key={fact.label} sx={{ display: 'contents' }}>
                  <Typography component="dt" sx={{ fontSize: 12, color: 'text.secondary' }}>{fact.label}</Typography>
                  <Typography component="dd" sx={{ fontSize: 12, fontFamily: MONO_FONT, m: 0, textAlign: 'right', overflowWrap: 'anywhere' }}>
                    {fact.value}
                  </Typography>
                </Box>
              ))}
            </Box>
          )}
        </Box>
      ))}
    </Box>
  )
}
