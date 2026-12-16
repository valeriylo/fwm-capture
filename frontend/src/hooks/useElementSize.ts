import { useLayoutEffect, useRef, useState } from 'react'

/**
 * Width and height of an element, kept current with ResizeObserver. Layout
 * decisions use the space the element really has (after the sidebar, native
 * window chrome and zoom), not the window size.
 */
export function useElementSize<T extends HTMLElement>() {
  const ref = useRef<T>(null)
  const [size, setSize] = useState({ width: 0, height: 0 })
  useLayoutEffect(() => {
    const element = ref.current
    if (!element) return undefined
    const update = () => {
      const box = element.getBoundingClientRect()
      setSize((previous) => (previous.width === Math.round(box.width) && previous.height === Math.round(box.height)
        ? previous
        : { width: Math.round(box.width), height: Math.round(box.height) }))
    }
    update()
    const observer = new ResizeObserver(update)
    observer.observe(element)
    return () => observer.disconnect()
  }, [])
  return [ref, size] as const
}
