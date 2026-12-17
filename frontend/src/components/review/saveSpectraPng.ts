import type { SpectrumSeries } from './SpectraChart'

/** Render the same axes, curves and clipping as the viewer, with a permanent legend. */
export async function saveSpectraPng(
  svg: SVGSVGElement, title: string, hsiId: string, series: SpectrumSeries[], background: string, foreground: string,
) {
  const copy = svg.cloneNode(true) as SVGSVGElement
  copy.querySelector('[data-cursor]')?.remove()
  copy.removeAttribute('style')
  copy.setAttribute('font-family', 'system-ui, sans-serif')
  const image = new Image()
  image.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(new XMLSerializer().serializeToString(copy))
  await image.decode()

  const canvas = document.createElement('canvas')
  const ctx = canvas.getContext('2d')
  if (!ctx) throw new Error('Не удалось подготовить изображение графика.')
  const pad = 18
  const width = image.naturalWidth + pad * 2
  const height = image.naturalHeight + 72 + series.length * 21 + pad
  const scale = Math.max(2, 1440 / width)
  canvas.width = Math.ceil(width * scale)
  canvas.height = Math.ceil(height * scale)
  ctx.scale(scale, scale)
  ctx.fillStyle = background
  ctx.fillRect(0, 0, width + 1, height + 1)
  ctx.fillStyle = foreground
  ctx.font = '600 15px system-ui, sans-serif'
  ctx.fillText(title, pad, 25, image.naturalWidth)
  ctx.font = '12px system-ui, sans-serif'
  ctx.fillText(hsiId, pad, 44, image.naturalWidth)
  ctx.drawImage(image, pad, 54)

  series.forEach((item, index) => {
    const y = image.naturalHeight + 78 + index * 21
    ctx.strokeStyle = item.color
    ctx.lineWidth = 2.5
    ctx.setLineDash(item.dashed ? [5, 4] : [])
    ctx.beginPath()
    ctx.moveTo(pad, y)
    ctx.lineTo(pad + 26, y)
    ctx.stroke()
    ctx.fillText(item.legend ?? item.label, pad + 34, y + 4, image.naturalWidth - 34)
  })

  const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, 'image/png'))
  if (!blob) throw new Error('Не удалось сохранить график в PNG.')
  const link = document.createElement('a')
  link.href = URL.createObjectURL(blob)
  link.download = `${hsiId}-spectra.png`
  document.body.append(link)
  link.click()
  link.remove()
  // Allow WebKit time to start the download.
  window.setTimeout(() => URL.revokeObjectURL(link.href), 30_000)
}
