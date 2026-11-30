import { useEffect } from 'react'

const edits = new Set<symbol>()
export const hasUnsavedChanges = () => edits.size > 0

export function useUnsavedChanges(dirty: boolean) {
  useEffect(() => {
    if (!dirty) return
    const token = Symbol()
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    edits.add(token)
    window.addEventListener('beforeunload', warn)
    return () => { edits.delete(token); window.removeEventListener('beforeunload', warn) }
  }, [dirty])
}
