import { useId, useLayoutEffect, useRef, type ReactNode } from 'react'

export function Modal({ title, children, close, busy = false, wide = false, toolbar }: {
  title: string; children: ReactNode; close: () => void; busy?: boolean; wide?: boolean; toolbar?: ReactNode
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const heading = useId()
  useLayoutEffect(() => {
    const element = dialog.current!
    const previous = document.activeElement
    element.showModal()
    return () => {
      element.close()
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus()
    }
  }, [])
  return <dialog ref={dialog} className={'platform-modal' + (wide ? ' wide' : '') + (toolbar ? ' with-toolbar' : '')} aria-labelledby={heading}
    onCancel={event => { event.preventDefault(); if (!busy) close() }}>
    <div className="modal-heading"><h2 id={heading}>{title}</h2>
      {toolbar}
      <button type="button" className="button quiet modal-close" aria-label="关闭窗口" disabled={busy} onClick={close}>×</button>
    </div>
    <div className="modal-body">{children}</div>
  </dialog>
}
