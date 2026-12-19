import ExpandMoreIcon from '@mui/icons-material/ExpandMore'
import { Box, Button, Menu } from '@mui/material'
import { useState } from 'react'
import type { ReactNode } from 'react'

/**
 * The last crumb of the top bar: the open item (a cube, a scan step). A click
 * lists the others, so they stay one click away with the sidebar closed.
 */
export function CrumbMenu({ label, name, children }: {
  label: string
  /** Accessible name; must contain the visible label. */
  name: string
  children: (close: () => void) => ReactNode
}) {
  const [anchor, setAnchor] = useState<HTMLElement | null>(null)
  const close = () => setAnchor(null)
  return (
    <>
      <Button color="inherit" endIcon={<ExpandMoreIcon />} aria-label={name} title={name}
        aria-haspopup="menu" aria-expanded={!!anchor} onClick={(event) => setAnchor(event.currentTarget)}
        sx={{ minWidth: 0, flexShrink: 1, px: 1, mx: -1, fontSize: 14, fontWeight: 600, textTransform: 'none',
          '& .MuiButton-endIcon': { ml: 0.25, color: 'text.secondary' } }}>
        <Box component="span" sx={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{label}</Box>
      </Button>
      <Menu anchorEl={anchor} open={!!anchor} onClose={close} slotProps={{ paper: { sx: { maxHeight: 480, minWidth: 260 } } }}>
        {children(close)}
      </Menu>
    </>
  )
}
