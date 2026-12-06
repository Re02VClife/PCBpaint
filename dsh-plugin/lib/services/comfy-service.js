/** ComfyService：ComfyUI 探活（只读）。 */
export class ComfyService {
  constructor(config) {
    this.baseUrl = String(config.comfyUrl).replace(/\/+$/, '')
  }

  async health(timeoutMs = 2500) {
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), timeoutMs)
    try {
      const res = await fetch(`${this.baseUrl}/system_stats`, { signal: controller.signal })
      if (!res.ok) return { online: false, status: res.status }
      const data = await res.json()
      const device = data?.devices?.[0]
      return {
        online: true,
        version: data?.system?.comfyui_version ?? '',
        device: device?.name ?? '',
        vramFree: device?.vram_free ?? null,
        vramTotal: device?.vram_total ?? null,
      }
    } catch (error) {
      return { online: false, error: error?.name === 'AbortError' ? '超时' : String(error?.message ?? error) }
    } finally {
      clearTimeout(timer)
    }
  }
}
