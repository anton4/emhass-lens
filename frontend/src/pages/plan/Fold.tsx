import { useState, type ReactNode } from 'react'

const KEY = 'emhass-lens.plan.fold.'

function load(id: string, fallback: boolean): boolean {
  try {
    const saved = localStorage.getItem(KEY + id)
    return saved === null ? fallback : saved === '1'
  } catch {
    return fallback
  }
}

/** A section of the Plan page that stays folded until asked for: its title, a line that says what is in it, and the
 *  content rendered only while it is open. Open or closed is remembered in this browser. */
export function Fold({
  id,
  title,
  hint,
  open: initial = false,
  children,
}: {
  id: string
  title: string
  hint?: ReactNode
  open?: boolean
  children: () => ReactNode
}) {
  const [open, setOpen] = useState(() => load(id, initial))
  return (
    <details
      className="fold"
      open={open}
      onToggle={(event) => {
        const next = event.currentTarget.open
        if (next === open) return
        setOpen(next)
        try {
          localStorage.setItem(KEY + id, next ? '1' : '0')
        } catch {
          // not remembered, still works for this visit
        }
      }}
    >
      <summary>
        <h2>{title}</h2>
        {hint && <span className="fold-hint">{hint}</span>}
      </summary>
      {open && <div className="fold-body">{children()}</div>}
    </details>
  )
}
