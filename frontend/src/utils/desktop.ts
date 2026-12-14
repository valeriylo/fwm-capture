interface DesktopBridge {
  api?: { choose_output_directory: (current: string) => Promise<string | null> }
}

function bridge(): DesktopBridge | undefined {
  return (window as Window & { pywebview?: DesktopBridge }).pywebview
}

export function hasFolderPicker(): boolean {
  return typeof bridge()?.api?.choose_output_directory === 'function'
}

export async function chooseOutputDirectory(current: string): Promise<string | null> {
  const api = bridge()?.api
  if (!api) throw new Error('Desktop folder picker unavailable')
  return api.choose_output_directory(current)
}
