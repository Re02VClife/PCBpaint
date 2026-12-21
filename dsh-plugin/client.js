/**
 * dsh-pcb-paint · 浏览器端
 *
 * 视觉与信息层级参考 UI.txt：品牌头 + 常驻任务条 + 四分区（色号库 / 生成参数 / 作品图库 / 运行记录）
 * + 全局反馈横幅；配色使用 DSH 主题 token，跟随明暗主题。
 *
 * 只通过 /pcb/* 与 Host 通信；写请求带 /pcb/health 下发的 CSRF token。
 */
window.__ModuleLoader__.load({
  id: 'dsh-pcb-paint',
  factory(require) {
    const React = require('react')
    const h = React.createElement
    const { useState, useEffect, useCallback, useMemo, useRef } = React

    const ID = 'dsh-pcb-paint'
    const KIND = 'pcb-paint'
    const TITLE = 'PCB 工坊'

    // ------------------------------------------------------------------
    // 常量
    // ------------------------------------------------------------------
    const LAYER_META = [
      { key: 'substrate', label: '基材', desc: 'FR-4 环氧玻璃纤维基板底色' },
      { key: 'copper', label: '裸铜', desc: '沉金/喷锡露铜焊盘与金属区域' },
      { key: 'copper_mask', label: '铺铜阻焊', desc: '大面积覆铜区域覆盖阻焊油墨后的呈色' },
      { key: 'mask', label: '阻焊', desc: '无铜基材区域覆盖阻焊油墨后的呈色' },
      { key: 'silk', label: '丝印', desc: '阻焊层表面字符与矢量图形油墨' },
    ]

    // 可选的「让模型标出过渡区」提示词附加段：只在本次生成时拼到提示词末尾。
    // 后续仍要在「图像编辑」里用沿边界建议 / 矩形框选把过渡区变成可调波点区。
    const TRANSITION_PROMPT_APPEND = '\n\n【过渡区标记】如果画面中两种相邻色块之间需要网点渐变，请只用这两种相邻颜色，在交界处画一条约画面短边 4% 宽的交替小圆点带（点由小变大，不引入第六种颜色）；其余地方保持硬边平涂。'

    const STATUS = {
      queued: { label: '排队中', tone: 'brand' },
      running: { label: '运行中', tone: 'brand' },
      cancel_requested: { label: '取消中', tone: 'warn' },
      done: { label: '已完成', tone: 'success' },
      failed: { label: '失败', tone: 'error' },
      canceled: { label: '已取消', tone: 'warn' },
      interrupted: { label: '已中断', tone: 'warn' },
    }

    const TONE = {
      brand: 'var(--dsw-alias-brand-primary)',
      success: 'var(--dsw-alias-state-success-primary)',
      error: 'var(--dsw-alias-state-error-primary)',
      warn: 'var(--dsw-alias-state-warn-primary)',
      muted: 'var(--dsw-alias-label-tertiary)',
    }

    const NAV = [
      { id: 'palettes', label: '色号库', icon: 'palette' },
      { id: 'params', label: '生成参数', icon: 'sliders' },
      { id: 'gallery', label: '作品图库', icon: 'images' },
      { id: 'runs', label: '运行记录', icon: 'history' },
    ]

    // ------------------------------------------------------------------
    // 图标（内联 SVG，不依赖 primitives）
    // ------------------------------------------------------------------
    const ICON_PATHS = {
      cpu: ['M9 3v2M15 3v2M9 19v2M15 19v2M3 9h2M3 15h2M19 9h2M19 15h2', 'M6 6h12v12H6z', 'M9 9h6v6H9z'],
      palette: ['M12 3a9 9 0 1 0 0 18h1.5a2 2 0 0 0 0-4H12a2 2 0 0 1 0-4h3a6 6 0 0 0 0-12Z', 'M7.5 10.5h.01M10.5 7.5h.01M15 8.5h.01M7 15h.01'],
      sliders: ['M4 7h9M17 7h3M4 17h3M11 17h9', 'M13 4v6M7 14v6'],
      images: ['M3 5h14v14H3z', 'M7 9h6v6H7z', 'M17 8h4v12h-4'],
      history: ['M3 12a9 9 0 1 0 3-6.7', 'M3 4v5h5', 'M12 8v5l3 2'],
      play: ['M8 5l11 7-11 7z'],
      square: ['M6 6h12v12H6z'],
      plus: ['M12 5v14M5 12h14'],
      trash: ['M4 7h16', 'M9 7V4h6v3', 'M6 7l1 13h10l1-13'],
      rotate: ['M3 12a9 9 0 1 0 3-6.7', 'M3 4v5h5'],
      external: ['M14 4h6v6', 'M20 4l-9 9', 'M19 14v6H4V5h6'],
      check: ['M4 12l5 5L20 6'],
      alert: ['M12 4l9 16H3z', 'M12 10v5', 'M12 18h.01'],
      x: ['M6 6l12 12M18 6L6 18'],
      loader: ['M12 3a9 9 0 1 0 9 9'],
      info: ['M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z', 'M12 11v5', 'M12 8h.01'],
      dice: ['M5 5h14v14H5z', 'M9 9h.01M15 9h.01M9 15h.01M15 15h.01M12 12h.01'],
      folder: ['M3 6h6l2 3h10v10H3z'],
      file: ['M6 3h8l4 4v14H6z', 'M14 3v4h4'],
      copy: ['M9 9h11v11H9z', 'M5 15V4h11'],
      shield: ['M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z', 'M12 8v4', 'M12 15h.01'],
      refresh: ['M20 12a8 8 0 1 1-2.3-5.7', 'M20 4v5h-5'],
      layers: ['M12 3l9 5-9 5-9-5z', 'M3 13l9 5 9-5', 'M3 17l9 5 9-5'],
      chevron: ['M9 6l6 6-6 6'],
      sparkles: ['M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z', 'M18 15l.9 2.1L21 18l-2.1.9L18 21l-.9-2.1L15 18l2.1-.9z'],
      eye: ['M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6S2 12 2 12z', 'M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z'],
      save: ['M5 3h11l3 3v15H5z', 'M8 3v5h7V3', 'M8 13h8v8H8z'],
      // 提示词库入口（「管理」按钮）
      book: ['M4 4h6a3 3 0 0 1 3 3v13a3 3 0 0 0-3-3H4z', 'M20 4h-6a3 3 0 0 0-3 3v13a3 3 0 0 1 3-3h6z'],
      // 排序：下箭头 + 上箭头
      sort: ['M7 4v16', 'M4 17l3 3 3-3', 'M17 20V4', 'M14 7l3-3 3 3'],
    }

    function Icon({ name, size = 16, style, className }) {
      const paths = ICON_PATHS[name] ?? ICON_PATHS.info
      return h('svg', {
        width: size, height: size, viewBox: '0 0 24 24', fill: 'none',
        stroke: 'currentColor', strokeWidth: 1.8, strokeLinecap: 'round', strokeLinejoin: 'round',
        style: { flex: 'none', ...style }, className, 'aria-hidden': true,
      }, paths.map((d, i) => h('path', { key: i, d })))
    }

    // ------------------------------------------------------------------
    // 品牌色对比色（运行时决定品牌色块上的文字用黑还是白）
    //
    // 深色主题下 --dsw-alias-brand-primary 解析成近白 #F9FAFB，写死 color:'#fff'
    // 就是白底白字；这里读实际品牌色算亮度，再决定前景色。
    // 同一组件内只调一次 useBrandOnColor()（Hooks 规则），Panel 算好后往下传。
    // ------------------------------------------------------------------
    const ON_LIGHT = '#111111'
    const ON_DARK = '#ffffff'

    /**
     * 读主题变量。DSH 把 --dsw-* 挂在 <body> 上（不是 :root），只读 documentElement 会永远拿到空串、
     * 于是「自动对比色」静默退回白字 —— 实测 2026-12-09：documentElement = ''，body = '#f9fafb'。
     * 所以默认按 body → documentElement 依次取第一个非空值；也可以显式传元素（继承自祖先的自定义属性）。
     */
    function readVar(name, el) {
      const candidates = el
        ? [el]
        : (typeof document !== 'undefined' ? [document.body, document.documentElement].filter(Boolean) : [])
      for (const node of candidates) {
        if (!node || typeof window === 'undefined' || typeof window.getComputedStyle !== 'function') continue
        try {
          const value = String(window.getComputedStyle(node).getPropertyValue(name) || '').trim()
          if (value) return value
        } catch {
          /* 下一个候选 */
        }
      }
      return ''
    }

    /** 解析 #RGB / #RRGGBB / rgb() / rgba()；解析失败返回 null。 */
    function parseRgb(value) {
      const raw = String(value ?? '').trim().toLowerCase()
      if (!raw) return null
      const hex = raw.match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/)
      if (hex) {
        const body = hex[1].length === 3 ? hex[1].split('').map((c) => c + c).join('') : hex[1]
        return {
          r: parseInt(body.slice(0, 2), 16),
          g: parseInt(body.slice(2, 4), 16),
          b: parseInt(body.slice(4, 6), 16),
        }
      }
      const fn = raw.match(/^rgba?\(([^)]+)\)$/)
      if (!fn) return null
      const parts = fn[1].split(/[\s,/]+/).filter(Boolean)
      if (parts.length < 3) return null
      const channel = (part) => {
        const num = part.endsWith('%') ? Number.parseFloat(part) * 2.55 : Number.parseFloat(part)
        return Number.isFinite(num) ? Math.min(255, Math.max(0, Math.round(num))) : null
      }
      const r = channel(parts[0])
      const g = channel(parts[1])
      const b = channel(parts[2])
      return r === null || g === null || b === null ? null : { r, g, b }
    }

    /** WCAG 相对亮度：sRGB 线性化后 0.2126R + 0.7152G + 0.0722B（0~1）。 */
    function luminance(rgb) {
      const lin = (channel) => {
        const c = channel / 255
        return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
      }
      return 0.2126 * lin(rgb.r) + 0.7152 * lin(rgb.g) + 0.0722 * lin(rgb.b)
    }

    /**
     * 该底色上应该用哪种前景色：黑/白各算一次 WCAG 对比度，取更高的那个。
     * 不用经验阈值——两者的分界点就是对比度相等处（相对亮度 ≈ 0.179），
     * 任何底色都能拿到自己可读性更好的前景色，也不会因为阈值调参在边缘色上翻车。
     */
    function onColor(value) {
      const rgb = parseRgb(value)
      if (!rgb) return ON_DARK
      const lum = luminance(rgb)
      const contrastOnWhite = 1.05 / (lum + 0.05)
      const contrastOnBlack = (lum + 0.05) / 0.05
      return contrastOnWhite >= contrastOnBlack ? ON_DARK : ON_LIGHT
    }

    /** 品牌色之上的前景色；跟随主题 class / style / data-theme 与系统配色变化重算。 */
    function useBrandOnColor() {
      const [on, setOn] = useState(() => onColor(readVar('--dsw-alias-brand-primary')))
      useEffect(() => {
        const compute = () => setOn(onColor(readVar('--dsw-alias-brand-primary')))
        compute()
        // 变量挂在 <body> 上，所以 body 与 html 都要观察（切主题往往是给它们加 class / 改 style）
        const targets = typeof document !== 'undefined'
          ? [document.body, document.documentElement].filter(Boolean)
          : []
        const observer = targets.length && typeof MutationObserver !== 'undefined'
          ? new MutationObserver(compute)
          : null
        for (const node of targets) {
          observer?.observe(node, { attributes: true, attributeFilter: ['class', 'style', 'data-theme'] })
        }
        const mq = typeof window !== 'undefined' && typeof window.matchMedia === 'function'
          ? window.matchMedia('(prefers-color-scheme: dark)')
          : null
        if (mq) {
          if (typeof mq.addEventListener === 'function') mq.addEventListener('change', compute)
          else if (typeof mq.addListener === 'function') mq.addListener(compute)
        }
        return () => {
          observer?.disconnect()
          if (!mq) return
          if (typeof mq.removeEventListener === 'function') mq.removeEventListener('change', compute)
          else if (typeof mq.removeListener === 'function') mq.removeListener(compute)
        }
      }, [])
      return on
    }

    // ------------------------------------------------------------------
    // 样式
    // ------------------------------------------------------------------
    const surface = 'var(--dsw-alias-bg-layer-2)'
    const base = 'var(--dsw-alias-bg-base)'
    const border = 'var(--dsw-alias-border-l2)'
    const text = 'var(--dsw-alias-label-primary)'
    const muted = 'var(--dsw-alias-label-secondary)'
    const faint = 'var(--dsw-alias-label-tertiary)'

    const C = {
      page: {
        display: 'flex', flexDirection: 'column', height: '100%', overflow: 'hidden',
        background: base, color: text, fontFamily: 'inherit', fontSize: 12,
      },
      header: { padding: '10px 12px 8px', borderBottom: `1px solid ${border}`, background: surface, display: 'flex', flexDirection: 'column', gap: 8 },
      brandRow: { display: 'flex', alignItems: 'center', gap: 8 },
      brandIcon: {
        width: 30, height: 30, borderRadius: 8, display: 'flex', alignItems: 'center', justifyContent: 'center',
        background: 'color-mix(in srgb, var(--dsw-alias-brand-primary) 16%, transparent)',
        color: 'var(--dsw-alias-brand-primary)', border: '1px solid color-mix(in srgb, var(--dsw-alias-brand-primary) 35%, transparent)',
      },
      brandTitle: { fontSize: 14, fontWeight: 700, letterSpacing: 0.2 },
      badge: {
        fontSize: 10, padding: '2px 6px', borderRadius: 5, whiteSpace: 'nowrap',
        color: muted, background: base, border: `1px solid ${border}`, fontFamily: 'monospace',
      },
      badgeTone: (tone) => ({
        fontSize: 10, padding: '2px 7px', borderRadius: 999, whiteSpace: 'nowrap', fontWeight: 600,
        color: TONE[tone], background: `color-mix(in srgb, ${TONE[tone]} 14%, transparent)`,
        border: `1px solid color-mix(in srgb, ${TONE[tone]} 38%, transparent)`,
      }),
      iconBtn: {
        border: `1px solid ${border}`, background: surface, color: muted, borderRadius: 7,
        width: 26, height: 26, display: 'flex', alignItems: 'center', justifyContent: 'center', cursor: 'pointer',
      },
      taskbar: {
        border: `1px solid ${border}`, borderRadius: 9, padding: '7px 9px', background: base,
        display: 'flex', flexDirection: 'column', gap: 5,
      },
      taskbarRow: { display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 },
      taskId: { fontFamily: 'monospace', fontSize: 10.5, color: muted, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', flex: 1 },
      progress: { height: 5, borderRadius: 3, background: 'var(--dsw-alias-interactive-bg-hover)', overflow: 'hidden', display: 'flex' },
      tabs: { display: 'flex', gap: 2, padding: '6px 6px 0', borderBottom: `1px solid ${border}`, background: surface },
      tab: {
        flex: 1, border: 'none', background: 'transparent', color: muted, cursor: 'pointer',
        display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 4,
        padding: '6px 2px', fontSize: 11, borderBottom: '2px solid transparent',
      },
      tabActive: { color: 'var(--dsw-alias-brand-primary)', borderBottomColor: 'var(--dsw-alias-brand-primary)', fontWeight: 600 },
      // position:'relative' 让图库筛选栏的 position:'sticky' 有稳定的包含块
      body: { flex: 1, overflow: 'auto', padding: 10, display: 'flex', flexDirection: 'column', gap: 10, position: 'relative' },
      card: { border: `1px solid ${border}`, background: surface, borderRadius: 10, padding: 10, display: 'flex', flexDirection: 'column', gap: 8 },
      sectionTitle: { display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, fontWeight: 700 },
      label: { fontSize: 10.5, color: muted, marginBottom: 3, display: 'block' },
      input: {
        width: '100%', boxSizing: 'border-box', background: base, border: `1px solid ${border}`,
        borderRadius: 7, color: text, padding: '5px 7px', fontSize: 11, outline: 'none', fontFamily: 'monospace',
      },
      select: {
        width: '100%', boxSizing: 'border-box', background: base, border: `1px solid ${border}`,
        borderRadius: 7, color: text, padding: '5px 7px', fontSize: 11, outline: 'none',
      },
      button: {
        border: `1px solid ${border}`, background: surface, color: text, borderRadius: 7,
        padding: '5px 9px', fontSize: 11, cursor: 'pointer', display: 'inline-flex', alignItems: 'center', gap: 4,
      },
      // 品牌色实心块：文字颜色运行时按品牌色亮度给（深色主题品牌色是近白 → 黑字）
      primary: (on = ON_DARK) => ({
        border: 'none', background: 'var(--dsw-alias-brand-primary)', color: on, borderRadius: 8,
        padding: '8px 10px', fontSize: 12, fontWeight: 600, cursor: 'pointer',
        display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 6,
      }),
      primaryDisabled: { background: 'var(--dsw-alias-interactive-bg-hover)', color: faint, cursor: 'not-allowed' },
      dangerBtn: {
        border: `1px solid color-mix(in srgb, ${TONE.error} 40%, transparent)`,
        background: `color-mix(in srgb, ${TONE.error} 12%, transparent)`, color: TONE.error,
        borderRadius: 7, padding: '4px 8px', fontSize: 10.5, cursor: 'pointer', display: 'inline-flex', alignItems: 'center', gap: 3,
      },
      muted: { color: muted, fontSize: 10.5, lineHeight: 1.5 },
      mono: { fontFamily: 'monospace', fontSize: 10, color: faint, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
      row: { display: 'flex', alignItems: 'center', gap: 6 },
      col: { display: 'flex', flexDirection: 'column', gap: 6 },
      grid2: { display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 6 },
      // 色号库卡片网格：auto-fill 让窄侧栏 1 列、宽窗口自动多列；
      // min(230px, 100%) 兜住「栏比卡片最小宽还窄」的情况，避免横向溢出
      cardGrid: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(min(230px, 100%), 1fr))', gap: 10, alignItems: 'start' },
      warnBox: {
        border: `1px solid color-mix(in srgb, ${TONE.warn} 35%, transparent)`,
        background: `color-mix(in srgb, ${TONE.warn} 10%, transparent)`, color: TONE.warn,
        borderRadius: 8, padding: '6px 8px', fontSize: 10.5, lineHeight: 1.5, display: 'flex', gap: 6,
      },
      errorBox: {
        border: `1px solid color-mix(in srgb, ${TONE.error} 40%, transparent)`,
        background: `color-mix(in srgb, ${TONE.error} 10%, transparent)`, color: TONE.error,
        borderRadius: 8, padding: '6px 8px', fontSize: 10.5, lineHeight: 1.5, display: 'flex', gap: 6,
      },
      okBox: {
        border: `1px solid color-mix(in srgb, ${TONE.success} 35%, transparent)`,
        background: `color-mix(in srgb, ${TONE.success} 10%, transparent)`, color: TONE.success,
        borderRadius: 8, padding: '6px 8px', fontSize: 10.5, lineHeight: 1.5, display: 'flex', gap: 6,
      },
      footer: {
        borderTop: `1px solid ${border}`, background: surface, padding: '5px 10px',
        display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', fontSize: 10, color: faint,
      },
      dot: (tone) => ({ width: 6, height: 6, borderRadius: 3, background: TONE[tone], display: 'inline-block' }),
      layerRow: {
        display: 'flex', alignItems: 'center', gap: 7, padding: '4px 6px', borderRadius: 7,
        background: base, border: `1px solid ${border}`,
      },
      swatch: { position: 'relative', width: 22, height: 22, borderRadius: 5, overflow: 'hidden', border: '1px solid rgba(0,0,0,.25)', flex: 'none', cursor: 'pointer' },
      hexInput: { width: 68, textAlign: 'center', fontSize: 10, fontFamily: 'monospace', padding: '3px 4px', borderRadius: 5, border: `1px solid ${border}`, background: surface, color: text, outline: 'none' },
      thumbCard: { border: `1px solid ${border}`, background: surface, borderRadius: 9, overflow: 'hidden', cursor: 'pointer', display: 'flex', flexDirection: 'column' },
      // 预览图跟随原图纵横比完整展示（不裁切）；maxHeight 防止超长竖图把一屏顶满
      thumb: { width: '100%', height: 'auto', maxHeight: '62vh', objectFit: 'contain', display: 'block', background: base },
      // 图库网格：原图/生成图每格 ≥180px（auto-fill，数量多时自动加列）
      thumbGrid: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(min(180px, 100%), 1fr))', gap: 8, alignItems: 'start' },
      // 成品 4 件套用 auto-fit（不是 auto-fill）：一组固定只有 4 张，auto-fill 会铺出十几列空轨道、
      // 图片挤在左边一坨，窗口拉宽后右边大片空缺。auto-fit 折叠空列，4 张正好铺满整行、图随宽度变大。
      // maxWidth 兜住极端宽屏（>1600px）不让单张变巨无霸，超出后内容居中。
      groupGrid: {
        display: 'grid',
        gridTemplateColumns: 'repeat(auto-fit, minmax(min(150px, 100%), 1fr))',
        gap: 8, alignItems: 'start', width: '100%', maxWidth: 1600, margin: '0 auto',
      },
      thumbFoot: { padding: '5px 6px', display: 'flex', flexDirection: 'column', gap: 2 },
      lightbox: { position: 'fixed', inset: 0, zIndex: 1000, background: 'rgba(0,0,0,.78)', display: 'flex', alignItems: 'center', justifyContent: 'center', flexDirection: 'column', gap: 10, padding: 20 },
      lightboxImg: { maxWidth: '92vw', maxHeight: '78vh', objectFit: 'contain', borderRadius: 8, background: '#000' },
      logBox: {
        fontFamily: 'monospace', fontSize: 10, lineHeight: 1.45, whiteSpace: 'pre-wrap', wordBreak: 'break-all',
        background: base, border: `1px solid ${border}`, borderRadius: 7, padding: 7, maxHeight: 150, overflow: 'auto', color: muted,
      },
      // ---- 功能面新增样式（提示词库弹层 / 预设 chip / 卡片角标按钮 / 行内确认条）----
      // 刻意不复用 C.lightbox：那个是图片灯箱（rgba(0,0,0,.78)），普通对话框用这么重的遮罩会瞎眼
      modal: {
        position: 'fixed', inset: 0, zIndex: 1200, background: 'rgba(0,0,0,.45)',
        display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 16,
      },
      modalCard: {
        width: 'min(720px, 92vw)', maxHeight: '78vh', background: surface, color: text,
        border: `1px solid ${border}`, borderRadius: 12, display: 'flex', flexDirection: 'column',
        overflow: 'hidden', boxShadow: '0 18px 50px rgba(0,0,0,.35)',
      },
      modalHead: {
        display: 'flex', alignItems: 'center', gap: 6, padding: '10px 12px',
        borderBottom: `1px solid ${border}`, background: base, flex: 'none',
      },
      modalBody: { padding: 10, display: 'flex', flexDirection: 'column', gap: 6, overflow: 'auto', flex: 1 },
      modalFoot: {
        display: 'flex', alignItems: 'center', gap: 6, padding: '8px 12px',
        borderTop: `1px solid ${border}`, background: base, flexWrap: 'wrap', flex: 'none',
      },
      promptRow: {
        border: `1px solid ${border}`, background: base, borderRadius: 8, padding: '6px 7px',
        display: 'flex', alignItems: 'flex-start', gap: 6,
      },
      // 预设 chip：整条可点（套用目录），右侧 ▶ 立即开跑、× 删除
      chip: {
        display: 'inline-flex', alignItems: 'center', gap: 3, maxWidth: '100%', minWidth: 0,
        border: `1px solid ${border}`, background: base, color: text, borderRadius: 999,
        padding: '2px 4px 2px 8px', fontSize: 10, cursor: 'pointer', lineHeight: 1.7,
      },
      chipOn: {
        borderColor: 'var(--dsw-alias-brand-primary)',
        background: 'color-mix(in srgb, var(--dsw-alias-brand-primary) 14%, transparent)',
        color: 'var(--dsw-alias-brand-primary)', fontWeight: 600,
      },
      chipGhost: { borderStyle: 'dashed', color: muted, background: 'transparent', padding: '2px 8px' },
      chipAction: {
        display: 'inline-flex', alignItems: 'center', justifyContent: 'center', width: 15, height: 15,
        borderRadius: 8, border: 'none', background: 'transparent', color: 'inherit',
        cursor: 'pointer', padding: 0, flex: 'none', opacity: 0.75,
      },
      // 缩略图卡片容器：相对定位，好让右下角的「在资源管理器中显示」角标压在上面
      thumbCardRel: { position: 'relative', minWidth: 0, display: 'flex', flexDirection: 'column' },
      // 图片可能很亮，角标必须有半透明底才看得清
      cardAction: {
        position: 'absolute', right: 4, bottom: 4, zIndex: 2,
        width: 22, height: 22, borderRadius: 6, padding: 0, cursor: 'pointer',
        display: 'flex', alignItems: 'center', justifyContent: 'center',
        border: '1px solid rgba(255,255,255,.45)', background: 'rgba(0,0,0,.55)', color: '#fff',
      },
      confirmBar: {
        display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'wrap', marginTop: 2,
        border: `1px dashed color-mix(in srgb, ${TONE.error} 45%, transparent)`,
        background: `color-mix(in srgb, ${TONE.error} 8%, transparent)`,
        borderRadius: 7, padding: '5px 7px',
      },
      // ---- 图片取得方式（拖入 / 粘贴 / 选文件 / 从图库选）----
      // 拖拽中的整面板遮罩：告诉用户「松手就导入」，同时挡住误落到输入框
      dropOverlay: {
        position: 'absolute', inset: 0, zIndex: 30, pointerEvents: 'none',
        display: 'flex', alignItems: 'center', justifyContent: 'center', flexDirection: 'column', gap: 8,
        background: 'color-mix(in srgb, var(--dsw-alias-brand-primary) 12%, rgba(0,0,0,.35))',
        border: '2px dashed var(--dsw-alias-brand-primary)', borderRadius: 10, margin: 6,
        color: text, fontSize: 12, fontWeight: 600,
      },
      // 单张模式的已选图片预览：缩略图 + 文件名，图裂了自动隐藏（路径可能在 allowRoots 外）
      pickedBox: {
        display: 'flex', alignItems: 'center', gap: 8, border: `1px solid ${border}`,
        background: base, borderRadius: 8, padding: 6, maxWidth: '100%', minWidth: 0,
      },
      pickedImg: {
        width: 42, height: 42, flex: 'none', borderRadius: 6, objectFit: 'cover',
        background: surface, border: `1px solid ${border}`,
      },
      pickerGrid: {
        display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(104px, 1fr))', gap: 6,
      },
      pickerItem: {
        border: `1px solid ${border}`, background: base, borderRadius: 7, padding: 0,
        cursor: 'pointer', overflow: 'hidden', display: 'flex', flexDirection: 'column', minWidth: 0,
      },
      pickerThumb: {
        width: '100%', height: 78, objectFit: 'contain', display: 'block', background: surface,
      },
      pickerName: {
        fontSize: 8.5, color: muted, padding: '2px 4px', fontFamily: 'monospace',
        overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap',
      },
      banner: (tone) => ({
        border: `1px solid color-mix(in srgb, ${TONE[tone]} 45%, transparent)`,
        background: `color-mix(in srgb, ${TONE[tone]} 12%, transparent)`, color: TONE[tone],
        borderRadius: 8, padding: '6px 8px', display: 'flex', alignItems: 'flex-start', gap: 6, fontSize: 10.5, lineHeight: 1.5,
      }),
    }

    // 布局面派生样式（要复用 C.card / C.body 的既有键，所以放在 C 定义之后）
    // 图库筛选栏吸顶：父容器 C.body 已 overflow:auto + position:relative，sticky 直接生效；
    // 背景必须用不透明 surface，否则滚动内容会从卡片底下透出来
    C.galleryBar = {
      ...C.card, position: 'sticky', top: 0, zIndex: 5, background: surface, flexShrink: 0,
      boxShadow: `0 1px 0 ${border}`,
    }
    // 表单分栏：三张卡按宽度 1→2→3 列；min(320px,100%) 让 320px 窄侧栏仍是单列且不横向溢出
    C.bodyGrid = {
      ...C.body, display: 'grid',
      gridTemplateColumns: 'repeat(auto-fit, minmax(min(320px, 100%), 1fr))',
      alignItems: 'start', gap: 10,
    }

    // ------------------------------------------------------------------
    // 工具
    // ------------------------------------------------------------------
    function resolve(path) {
      try { return new URL(path, document.baseURI).toString() } catch { return path }
    }
    const fileUrl = (path) => resolve(`pcb/file?path=${encodeURIComponent(path)}`)

    function createApi() {
      let token = ''
      async function parse(res) {
        let data = null
        try { data = await res.json() } catch { /* 非 JSON */ }
        if (!res.ok || (data && data.ok === false)) {
          const error = new Error(data?.error?.message ?? `HTTP ${res.status}`)
          error.code = data?.error?.code
          throw error
        }
        return data?.value
      }
      async function call(path, options = {}) {
        const headers = { 'content-type': 'application/json' }
        if (token) headers['x-pcb-token'] = token
        return parse(await fetch(resolve(path), { ...options, headers }))
      }
      return {
        setToken: (value) => { token = value || '' },
        get: (path) => call(path),
        post: (path, body) => call(path, { method: 'POST', body: JSON.stringify(body ?? {}) }),
        put: (path, body) => call(path, { method: 'PUT', body: JSON.stringify(body ?? {}) }),
        del: (path) => call(path, { method: 'DELETE' }),
        /** 直接把 File/Blob 的字节 POST 过去（图片导入兜底）。 */
        async upload(path, file) {
          const headers = { 'content-type': file.type || 'application/octet-stream' }
          if (token) headers['x-pcb-token'] = token
          if (file.name) headers['x-pcb-filename'] = encodeURIComponent(file.name)
          return parse(await fetch(resolve(path), { method: 'POST', headers, body: file }))
        },
      }
    }
    const api = createApi()

    const statusOf = (status) => STATUS[status] ?? { label: status === 'idle' ? '空闲' : (status || '空闲'), tone: 'muted' }

    /** 取路径的目录部分（保留末尾分隔符，盘符根目录 `C:\` 才不会退化成 `C:`）。取不到返回空串。 */
    function dirOf(path) {
      const raw = String(path ?? '')
      const cut = Math.max(raw.lastIndexOf('\\'), raw.lastIndexOf('/'))
      return cut > 0 ? raw.slice(0, cut + 1) : ''
    }

    /** 取文件名（不含目录）。 */
    function nameOf(path) {
      const raw = String(path ?? '')
      const cut = Math.max(raw.lastIndexOf('\\'), raw.lastIndexOf('/'))
      return cut >= 0 ? raw.slice(cut + 1) : raw
    }

    /** 任务终态：只有这些状态允许删除记录（queued / running / cancel_requested 先取消）。 */
    const TERMINAL_JOB_STATES = ['done', 'failed', 'canceled', 'interrupted']
    const isTerminalJob = (status) => TERMINAL_JOB_STATES.includes(status)

    // ------------------------------------------------------------------
    // 本地图片取得方式：拖入 / 粘贴 / 选文件 / 从图库选
    // ------------------------------------------------------------------
    const IMAGE_EXT_RE = /\.(png|jpe?g|webp|bmp|heic|heif)$/i
    const isImageFile = (file) => Boolean(file) && (/^image\//i.test(file.type || '') || IMAGE_EXT_RE.test(file.name || ''))

    /**
     * DSH Desktop 的 preload 暴露了 __DSH_HOST_PATHS__.pathFor(file)（Electron webUtils.getPathForFile），
     * 拖入 / 文件对话框选中的 File 能直接换回真实本地路径 —— 于是零副本、Python 读的就是用户那张原图。
     * 浏览器形态（没有 preload）和剪贴板截图（没有源文件）拿不到路径，只能走 /pcb/import 上传一份。
     */
    function hostPathFor(file) {
      try {
        const bridge = typeof window !== 'undefined' ? window.__DSH_HOST_PATHS__ : null
        if (!bridge || typeof bridge.pathFor !== 'function') return ''
        return String(bridge.pathFor(file) || '')
      } catch {
        return ''
      }
    }

    /** 当前环境能否拿到本地路径（决定提示文案：零副本 / 会复制一份）。 */
    function hasHostPathBridge() {
      try {
        return typeof window !== 'undefined' && typeof window.__DSH_HOST_PATHS__?.pathFor === 'function'
      } catch {
        return false
      }
    }

    /** 从 DataTransfer / ClipboardEvent 里捞出第一个图片 File。 */
    function imageFileFrom(container) {
      if (!container) return null
      const files = container.files ? Array.from(container.files) : []
      for (const file of files) if (isImageFile(file)) return file
      const items = container.items ? Array.from(container.items) : []
      for (const item of items) {
        if (item.kind !== 'file') continue
        const file = item.getAsFile?.()
        if (isImageFile(file)) return file
      }
      return null
    }

    function StatusBadge({ status, pulse = false }) {
      const meta = statusOf(status)
      return h('span', { style: { ...C.badgeTone(meta.tone), display: 'inline-flex', alignItems: 'center', gap: 4 } }, [
        h('span', { key: 'd', style: { ...C.dot(meta.tone), animation: pulse && meta.tone === 'brand' ? 'pulse 1.4s infinite' : 'none' } }),
        h('span', { key: 't' }, meta.label),
      ])
    }

    function SectionTitle({ icon, children, extra }) {
      return h('div', { style: C.sectionTitle }, [
        icon ? h(Icon, { key: 'i', name: icon, size: 14, style: { color: 'var(--dsw-alias-brand-primary)' } }) : null,
        h('span', { key: 't', style: { flex: 1 } }, children),
        extra ?? null,
      ])
    }

    /** 5 层工艺叠层微缩预览（移植参考 UI 的 PcbStackupSwatchPreview）。 */
    function StackupPreview({ colors }) {
      const c = colors || {}
      return h('div', {
        style: {
          position: 'relative', width: '100%', height: 86, borderRadius: 8, overflow: 'hidden',
          border: '1px solid rgba(0,0,0,.2)', background: c.substrate || '#C9B98B',
        },
      }, [
        h('svg', { key: 'svg', viewBox: '0 0 320 96', preserveAspectRatio: 'xMidYMid slice', style: { width: '100%', height: '100%', display: 'block' } }, [
          h('defs', { key: 'defs' }, [
            h('pattern', { key: 'p', id: `weave-${String(c.mask || '').replace('#', '')}`, width: 8, height: 8, patternUnits: 'userSpaceOnUse' }, [
              h('path', { key: 'd', d: 'M0 4h8M4 0v8', stroke: 'rgba(0,0,0,0.08)', strokeWidth: 1 }),
            ]),
          ]),
          h('rect', { key: 'base', width: 320, height: 96, fill: c.substrate || '#C9B98B' }),
          h('rect', { key: 'weave', width: 320, height: 96, fill: `url(#weave-${String(c.mask || '').replace('#', '')})` }),
          h('path', { key: 'mask', d: 'M48 0H320V96H48Q60 48 48 0Z', fill: c.mask || '#0B2D5B' }),
          h('path', { key: 'poly', d: 'M110 10H245L265 30V86H110L96 72V24Z', fill: c.copper_mask || '#164B8A' }),
          h('path', { key: 'traces', d: 'M62 26H96M62 48H96M62 70H96', stroke: c.copper_mask || '#164B8A', strokeWidth: 5, strokeLinecap: 'round' }),
          h('g', { key: 'pads', fill: c.copper || '#E3B962' }, [
            h('rect', { key: 'f1', x: 14, y: 14, width: 24, height: 10, rx: 2 }),
            h('rect', { key: 'f2', x: 14, y: 32, width: 24, height: 10, rx: 2 }),
            h('rect', { key: 'f3', x: 14, y: 50, width: 24, height: 10, rx: 2 }),
            h('rect', { key: 'f4', x: 14, y: 68, width: 24, height: 10, rx: 2 }),
            h('circle', { key: 'c1', cx: 135, cy: 30, r: 9 }),
            h('circle', { key: 'c2', cx: 135, cy: 66, r: 9 }),
            h('rect', { key: 'r1', x: 162, y: 22, width: 28, height: 14, rx: 3 }),
            h('circle', { key: 'c3', cx: 290, cy: 28, r: 7 }),
            h('circle', { key: 'c4', cx: 290, cy: 68, r: 7 }),
          ]),
          h('g', { key: 'holes', fill: c.substrate || '#C9B98B' }, [
            h('circle', { key: 'h1', cx: 135, cy: 30, r: 3.5 }),
            h('circle', { key: 'h2', cx: 135, cy: 66, r: 3.5 }),
            h('circle', { key: 'h3', cx: 290, cy: 28, r: 2.8 }),
            h('circle', { key: 'h4', cx: 290, cy: 68, r: 2.8 }),
          ]),
          h('g', { key: 'silk', stroke: c.silk || '#F4F7FA', fill: 'none', strokeWidth: 1.6 }, [
            h('rect', { key: 's1', x: 156, y: 17, width: 40, height: 24, rx: 2, strokeDasharray: '3 2' }),
            h('path', { key: 's2', d: 'M122 48h123l8 8v20h-58' }),
            h('circle', { key: 's3', cx: 215, cy: 29, r: 6 }),
          ]),
          h('text', { key: 'txt', x: 160, y: 69, fill: c.silk || '#F4F7FA', fontSize: 11, fontFamily: 'monospace', fontWeight: 'bold', letterSpacing: 1 }, 'U1·PCB-REV4'),
        ]),
        h('div', {
          key: 'tag',
          style: {
            position: 'absolute', right: 5, bottom: 5, padding: '1px 5px', borderRadius: 4,
            fontSize: 9, fontFamily: 'monospace', background: 'rgba(0,0,0,.55)', color: 'rgba(255,255,255,.9)',
          },
        }, '5 层工艺预览'),
      ])
    }

    function HexInput({ value, onCommit }) {
      const [draft, setDraft] = useState(value)
      useEffect(() => { setDraft(value) }, [value])
      return h('input', {
        style: C.hexInput,
        value: draft,
        maxLength: 7,
        onChange: (e) => setDraft(e.target.value.toUpperCase()),
        onBlur: () => {
          if (/^#[0-9A-F]{6}$/.test(draft)) {
            if (draft.toUpperCase() !== String(value).toUpperCase()) onCommit(draft)
          } else {
            setDraft(value)
          }
        },
        onKeyDown: (e) => { if (e.key === 'Enter') e.currentTarget.blur() },
      })
    }

    function PaletteCard({ palette, onColorChange, onEnabledChange, onDelete, onCopy, copied }) {
      const sampled = palette.source === 'card'
      return h('div', {
        style: {
          ...C.card,
          // grid 子项：不要被拉高对齐、也不要撑破列宽
          minWidth: 0, alignSelf: 'start',
          borderColor: sampled ? border : `color-mix(in srgb, #8B5CF6 35%, ${border})`,
        },
      }, [
        h('div', { key: 'head', style: C.row }, [
          h('span', { key: 'n', style: { fontSize: 12, fontWeight: 700, flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, palette.name),
          h('span', {
            key: 'b',
            style: sampled
              ? { ...C.badgeTone('success'), fontSize: 9 }
              : { ...C.badgeTone('brand'), fontSize: 9, color: '#8B5CF6', borderColor: '#8B5CF655', background: '#8B5CF622' },
          }, sampled ? '实物取样' : '自拟色系'),
          sampled ? null : h('button', {
            key: 'del', type: 'button', style: { ...C.iconBtn, width: 22, height: 22, color: TONE.error },
            title: '删除此自拟色系', onClick: () => onDelete(palette.slug),
          }, h(Icon, { name: 'trash', size: 12 })),
        ]),
        h(StackupPreview, { key: 'prev', colors: palette.colors }),
        h('div', { key: 'rows', style: C.col }, LAYER_META.map((layer) => {
          const hex = String(palette.colors[layer.key] || '#000000').toUpperCase()
          const copyKey = `${palette.slug}-${layer.key}`
          const enabled = palette.enabled ? palette.enabled[layer.key] !== false : true
          return h('div', { key: layer.key, style: { ...C.layerRow, opacity: enabled ? 1 : 0.55 } }, [
            h('input', {
              key: 'chk', type: 'checkbox', checked: enabled,
              'data-pcb-color-enabled': `${palette.slug}:${layer.key}`,
              'aria-label': `${palette.name} ${layer.label} ${enabled ? '已启用' : '已取消'}`,
              title: enabled ? `取消勾选后，成品图不再显示「${layer.label}」色` : `重新勾选让成品图使用「${layer.label}」色`,
              style: { width: 13, height: 13, margin: 0, flex: 'none', accentColor: 'var(--dsw-alias-brand-primary)', cursor: 'pointer' },
              onChange: (e) => onEnabledChange(palette.slug, layer.key, e.target.checked),
            }),
            h('label', { key: 'sw', style: { ...C.swatch, background: hex }, title: `点击调整「${layer.label}」（立即生效）` }, [
              h('input', {
                key: 'i', type: 'color', value: hex,
                style: { opacity: 0, width: '100%', height: '100%', cursor: 'pointer' },
                onChange: (e) => onColorChange(palette.slug, layer.key, e.target.value.toUpperCase()),
              }),
            ]),
            h('div', { key: 't', style: { flex: 1, minWidth: 0 } }, [
              h('div', { key: 'l', style: { fontSize: 10.5, fontWeight: 600 } }, layer.label),
              h('div', { key: 'd', style: { fontSize: 9, color: faint, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, layer.desc),
            ]),
            h(HexInput, { key: 'hex', value: hex, onCommit: (v) => onColorChange(palette.slug, layer.key, v) }),
            h('button', {
              key: 'copy', type: 'button', style: { ...C.iconBtn, width: 20, height: 20, border: 'none', background: 'transparent' },
              title: '复制色值', onClick: () => onCopy(hex, copyKey),
            }, h(Icon, { name: copied === copyKey ? 'check' : 'copy', size: 11, style: { color: copied === copyKey ? TONE.success : faint } })),
          ])
        })),
      ])
    }

    // ------------------------------------------------------------------
    // 顶部
    // ------------------------------------------------------------------
    function TopTask({ job, counts, onCancel, onGoto }) {
      if (!job) {
        return h('div', { style: C.taskbar }, [
          h('div', { key: 'r', style: C.taskbarRow }, [
            h(StatusBadge, { key: 'b', status: 'idle' }),
            h('span', { key: 't', style: { ...C.muted, flex: 1 } }, '暂无任务，去「生成参数」开始。'),
          ]),
        ])
      }
      const stats = job.stats ?? { succeeded: 0, failed: 0, total: job.items?.length ?? 0 }
      const total = Math.max(1, stats.total || job.items?.length || 1)
      const done = stats.succeeded ?? 0
      const failed = stats.failed ?? 0
      const processed = done + failed
      const running = job.status === 'running' || job.status === 'queued' || job.status === 'cancel_requested'
      return h('div', { style: C.taskbar }, [
        h('div', { key: 'r1', style: C.taskbarRow }, [
          h(StatusBadge, { key: 'b', status: job.status, pulse: true }),
          h('button', {
            key: 'id', type: 'button', style: { ...C.taskId, background: 'none', border: 'none', textAlign: 'left', cursor: 'pointer' },
            title: '查看任务详情', onClick: onGoto,
          }, `#${job.id}`),
          running
            ? h('button', { key: 'c', type: 'button', style: C.dangerBtn, onClick: onCancel }, [h(Icon, { key: 'i', name: 'square', size: 10 }), '取消'])
            : h('button', { key: 'n', type: 'button', style: { ...C.button, padding: '3px 7px', fontSize: 10 }, onClick: onGoto }, [h(Icon, { key: 'i', name: 'play', size: 10 }), '新建']),
        ]),
        h('div', { key: 'r2', style: C.taskbarRow }, [
          h('div', { key: 'p', style: { ...C.progress, flex: 1 } }, [
            h('div', { key: 's', style: { width: `${Math.round((done / total) * 100)}%`, background: TONE.success, transition: 'width .3s' } }),
            h('div', { key: 'f', style: { width: `${Math.round((failed / total) * 100)}%`, background: TONE.error, transition: 'width .3s' } }),
          ]),
          h('span', { key: 't', style: { ...C.mono, flex: 'none' } }, `${processed}/${total}`),
        ]),
        counts ? h('div', { key: 'r3', style: { ...C.mono, display: 'flex', gap: 8 } }, [
          h('span', { key: 's', style: { color: TONE.success } }, `成功 ${done}`),
          h('span', { key: 'f', style: { color: TONE.error } }, `失败 ${failed}`),
        ]) : null,
      ])
    }

    function Banner({ alert, onClose }) {
      if (!alert) return null
      const tone = alert.type === 'success' ? 'success' : alert.type === 'error' ? 'error' : alert.type === 'warning' ? 'warn' : 'brand'
      return h('div', { style: C.banner(tone) }, [
        h(Icon, { key: 'i', name: alert.type === 'success' ? 'check' : alert.type === 'error' ? 'x' : alert.type === 'warning' ? 'alert' : 'info', size: 13, style: { marginTop: 1 } }),
        h('div', { key: 'b', style: { flex: 1 } }, [
          h('div', { key: 't', style: { fontWeight: 700 } }, alert.title),
          alert.detail ? h('div', { key: 'd', style: { marginTop: 2, opacity: 0.9, fontFamily: 'inherit' } }, alert.detail) : null,
        ]),
        h('button', { key: 'x', type: 'button', style: { ...C.iconBtn, width: 18, height: 18, border: 'none', background: 'transparent', color: 'inherit' }, onClick: onClose }, h(Icon, { name: 'x', size: 11 })),
      ])
    }

    // ------------------------------------------------------------------
    // 色号库
    // ------------------------------------------------------------------
    function PalettePane({ snapshot, onColorChange, onEnabledChange, onDelete, onCopy, copied, onAdd, versionText, busy }) {
      // Hooks 必须在条件返回之前无条件调用
      const [adding, setAdding] = useState(false)
      const [draftName, setDraftName] = useState('')
      const submitAdd = async () => {
        const name = String(draftName ?? '').trim()
        if (name === '') return
        const done = await onAdd(name)
        if (done) {
          setAdding(false)
          setDraftName('')
        }
      }
      if (!snapshot) return h('div', { style: C.body }, h('div', { style: C.muted }, '色号库加载中…'))
      const sampled = snapshot.palettes.filter((p) => p.source === 'card')
      const custom = snapshot.palettes.filter((p) => p.source !== 'card')
      return h('div', { style: C.body }, [
        h('div', { key: 'head', style: C.card }, [
          h(SectionTitle, { key: 't', icon: 'palette' }, 'PCB 工艺色号库'),
          h('div', { key: 'meta', style: C.row }, [
            h('span', { key: 'v', style: C.badge }, `revision ${snapshot.revision}`),
            versionText ? h('span', { key: 's', style: { ...C.muted, color: TONE.success, display: 'inline-flex', alignItems: 'center', gap: 3 } }, [h(Icon, { key: 'c', name: 'check', size: 10 }), versionText]) : null,
            h('span', { key: 'f', style: { flex: 1 } }),
            h('button', {
              key: 'a', type: 'button', style: C.button, disabled: busy,
              onClick: () => { setAdding((prev) => !prev); setDraftName('') },
            }, [h(Icon, { key: 'i', name: 'plus', size: 11 }), '新增']),
          ]),
          // 新增色系的内联输入（不用 window.prompt：Electron 里 prompt() 不弹窗、直接返回 null）
          adding ? h('div', { key: 'add-row', style: { ...C.row, flexWrap: 'wrap', gap: 5 } }, [
            h('input', {
              key: 'n',
              style: { ...C.input, flex: 1, minWidth: 130 },
              value: draftName,
              placeholder: '新色系名称（会复制第一套色卡的颜色）',
              autoFocus: true,
              onChange: (e) => setDraftName(e.target.value),
              onKeyDown: (e) => {
                if (e.key === 'Escape') { setAdding(false); setDraftName('') }
                if (e.key === 'Enter') void submitAdd()
              },
            }),
            h('button', {
              key: 'ok', type: 'button', style: C.button,
              disabled: busy || String(draftName).trim() === '',
              onClick: () => { void submitAdd() },
            }, [h(Icon, { key: 'i', name: 'check', size: 11 }), '创建']),
            h('button', {
              key: 'cancel', type: 'button', style: C.button,
              onClick: () => { setAdding(false); setDraftName('') },
            }, '取消'),
          ]) : null,
          h('div', { key: 'warn', style: C.warnBox }, [
            h(Icon, { key: 'i', name: 'alert', size: 12, style: { marginTop: 1 } }),
            h('span', { key: 't' }, '基准色号为实物样板分光取样，受阻焊批次、覆铜厚度与屏幕校准影响存在色差；改色后立即生效并保存。'),
          ]),
          h('div', { key: 'enable-hint', style: { ...C.muted, fontSize: 9.5, lineHeight: 1.55 } },
            '每个色号前的勾选框控制该颜色是否出现在成品图里：默认全选；取消后该颜色不再绘制，原区域会露出下层颜色（例如取消「基材」→ 5 色成品变 4 色）；至少要保留一种颜色。'),
        ]),
        h('div', { key: 'sec1', style: { ...C.muted, display: 'flex', alignItems: 'center', gap: 5 } }, [
          h('span', { key: 'bar', style: { width: 3, height: 12, borderRadius: 2, background: TONE.success } }),
          h('span', { key: 't', style: { fontWeight: 700, color: text } }, '实物取样色卡'),
          h('span', { key: 'c', style: C.badge }, `${sampled.length} 套`),
        ]),
        h('div', { key: 'grid-sampled', style: C.cardGrid }, sampled.map((p) => h(PaletteCard, { key: p.slug, palette: p, onColorChange, onEnabledChange, onDelete, onCopy, copied }))),
        h('div', { key: 'sec2', style: { ...C.muted, display: 'flex', alignItems: 'center', gap: 5, marginTop: 2 } }, [
          h('span', { key: 'bar', style: { width: 3, height: 12, borderRadius: 2, background: '#8B5CF6' } }),
          h('span', { key: 't', style: { fontWeight: 700, color: text } }, '自拟色系'),
          h('span', { key: 'c', style: C.badge }, `${custom.length} 套`),
        ]),
        custom.length === 0
          ? h('div', { key: 'empty', style: { ...C.card, alignItems: 'center', padding: 14, borderStyle: 'dashed' } }, [
              h(Icon, { key: 'i', name: 'sparkles', size: 20, style: { color: '#8B5CF6' } }),
              h('div', { key: 't', style: { ...C.muted, textAlign: 'center' } }, '暂无自拟色系。点「新增」基于现有色卡创建。'),
            ])
          : h('div', { key: 'grid-custom', style: C.cardGrid }, custom.map((p) => h(PaletteCard, { key: p.slug, palette: p, onColorChange, onEnabledChange, onDelete, onCopy, copied }))),
      ])
    }

    // ------------------------------------------------------------------
    // 生成参数
    // ------------------------------------------------------------------
    /**
     * 预设图库 chip：单击 = 把该目录设为当前原图目录；▶ = 用该目录立即开跑；× = 删除。
     * 外层用 span + role="button"（里面还要放 ▶ / × 两个动作，button 不能嵌套 button）。
     * exists === false（目录被删 / 移动盘不在）时整体降透明度，但仍可点。
     */
    function PresetChip({ preset, active, onUse, onRun, onDelete }) {
      const missing = preset.exists === false
      const activate = (event) => {
        if (event.type === 'keydown' && event.key !== 'Enter' && event.key !== ' ') return
        event.preventDefault()
        onUse()
      }
      const action = (handler) => ({
        onClick: (e) => { e.stopPropagation(); handler() },
        onKeyDown: (e) => {
          if (e.key !== 'Enter' && e.key !== ' ') return
          e.stopPropagation()
          e.preventDefault()
          handler()
        },
      })
      return h('span', {
        role: 'button',
        tabIndex: 0,
        'aria-pressed': active,
        title: missing ? `目录不存在：${preset.path}` : preset.path,
        style: { ...C.chip, ...(active ? C.chipOn : {}), ...(missing ? { opacity: 0.5 } : {}) },
        onClick: activate,
        onKeyDown: activate,
      }, [
        h('span', {
          key: 'n',
          style: { overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: 150 },
        }, preset.name),
        h('span', { key: 'run', role: 'button', tabIndex: 0, title: '用这个目录立即开跑', style: C.chipAction, ...action(onRun) },
          h(Icon, { name: 'play', size: 9 })),
        h('span', { key: 'del', role: 'button', tabIndex: 0, title: '删除这个预设（不删目录）', style: C.chipAction, ...action(onDelete) },
          h(Icon, { name: 'x', size: 9 })),
      ])
    }

    /**
     * 「从图库选一张图」弹层：列出原图目录里的图片，点一张即填入图片路径。
     * 这条路径不依赖 Electron preload，浏览器形态同样可用。
     */
    function ImagePickerModal({ open, items, loading, onPick, onClose, onRefresh }) {
      if (!open) return null
      return h('div', { style: C.modal, onClick: onClose }, [
        h('div', { key: 'card', style: C.modalCard, onClick: (e) => e.stopPropagation() }, [
          h('div', { key: 'h', style: C.modalHead }, [
            h(SectionTitle, { key: 't', icon: 'images' }, '从图库选一张图'),
            h('span', { key: 'c', style: C.badge }, `${items.length} 张`),
            h('span', { key: 'f', style: { flex: 1 } }),
            h('button', { key: 'r', type: 'button', style: { ...C.iconBtn, width: 22, height: 22 }, title: '刷新', onClick: onRefresh }, h(Icon, { name: 'refresh', size: 12 })),
            h('button', { key: 'x', type: 'button', style: { ...C.button, padding: '3px 8px', fontSize: 10 }, onClick: onClose }, '关闭'),
          ]),
          h('div', { key: 'b', style: C.modalBody }, [
            loading ? h('div', { key: 'l', style: C.muted }, '加载中…') : null,
            !loading && items.length === 0
              ? h('div', { key: 'e', style: { ...C.muted, textAlign: 'center', padding: 14 } }, '原图目录里没有图片。可先用「选择图片…」从别的目录导入。')
              : null,
            h('div', { key: 'g', style: C.pickerGrid }, items.map((file) => h('button', {
              key: file.path,
              type: 'button',
              style: C.pickerItem,
              title: file.path,
              onClick: () => onPick(file.path),
            }, [
              h('img', {
                key: 'i', src: fileUrl(file.path), loading: 'lazy', alt: file.name, style: C.pickerThumb,
                onError: (e) => { e.currentTarget.style.visibility = 'hidden' },
              }),
              h('div', { key: 'n', style: C.pickerName }, file.name),
            ]))),
          ]),
          h('div', { key: 'f', style: C.modalFoot }, [
            h('span', { key: 't', style: { ...C.muted, fontSize: 9.5 } },
              hasHostPathBridge()
                ? '桌面版：拖入 / 选择 / 复制粘贴都用原文件，不复制。'
                : '浏览器形态：拖入或粘贴的图片会复制一份到插件目录，再按路径生成。'),
          ]),
        ]),
      ])
    }

    function ParamsPane({
      form, setForm, palettes, prompt, promptBusy, promptState,
      onResetPrompt, onRun, runBusy, runError, activeJob,
      workflows, workflowId, setWorkflowId, onOpenComfy, brandOn = ON_DARK,
      promptLib, promptLibBusy, promptLibOpen, setPromptLibOpen,
      onPromptLibSave, onPromptLibDelete, onPromptLibApply,
      presets, onOpenDir, onSavePreset, onDeletePreset, onRunWith,
      onChooseImage, onOpenImagePicker,
    }) {
      // 提示词「存为新条目」的内联名称输入（Hooks 要在条件返回之前）
      const [draftPromptName, setDraftPromptName] = useState('')
      const list = palettes?.palettes ?? []
      const presetList = presets?.presets ?? []
      const promptList = promptLib?.prompts ?? []
      const paletteOptions = list.map((p) => ({
        value: p.slug,
        label: `${p.name}（${p.source === 'card' ? '实物取样' : '自拟'} · ${String(p.colors.mask).toUpperCase()}）`,
      }))
      const selected = list.find((p) => p.slug === form.palette) ?? list[0]
      const wf = (workflows?.workflows ?? []).find((w) => w.id === workflowId) ?? workflows?.workflows?.[0]
      const running = activeJob && ['running', 'queued', 'cancel_requested'].includes(activeJob.status)
      const canRun = !running && !runBusy && wf?.valid !== false
      const runLabel = runBusy ? '启动中…' : running ? '当前已有任务运行中…' : wf?.valid === false ? '工作流映射无效（无法启动）' : form.mode === 'batch' ? `启动批量生成（共 ${form.count} 张）` : '启动单张生成'
      const displayPrompt = form.prompt && form.prompt !== '' ? form.prompt : prompt
      // 「＋ 存为新提示词」存的是文本框此刻显示的内容（未编辑时就是色系默认值，收藏所见即所得）
      const promptText = displayPrompt
      // 「覆盖」用文本框此刻显示的内容（所见即所写）。内容没变时 Panel 会提示「内容没有变化」，
      // 不做静默写盘；空内容也会被拦住。
      const overwriteText = promptText
      const saveNewPrompt = async () => {
        const name = [...String(draftPromptName ?? '').trim()].slice(0, 80).join('')
        if (name === '') return
        const done = await onPromptLibSave({ name, palette: form.palette, text: promptText })
        if (done !== false) setDraftPromptName('')
      }
      return h('div', { style: C.bodyGrid }, [
        h('div', { key: 'run', style: { ...C.card, alignSelf: 'start', minWidth: 0 } }, [
          h('div', { key: 'h', style: C.row }, [
            h(SectionTitle, { key: 't', icon: 'sliders' }, '运行参数'),
            h('div', { key: 'm', style: { display: 'flex', padding: 2, borderRadius: 7, border: `1px solid ${border}`, background: base } }, [
              h('button', {
                key: 'b', type: 'button',
                style: { ...C.tab, flex: 'none', padding: '3px 8px', borderBottom: 'none', borderRadius: 5, ...(form.mode === 'batch' ? { background: 'var(--dsw-alias-brand-primary)', color: brandOn } : {}) },
                onClick: () => setForm({ ...form, mode: 'batch' }),
              }, '批量'),
              h('button', {
                key: 's', type: 'button',
                style: { ...C.tab, flex: 'none', padding: '3px 8px', borderBottom: 'none', borderRadius: 5, ...(form.mode === 'one' ? { background: 'var(--dsw-alias-brand-primary)', color: brandOn } : {}) },
                onClick: () => setForm({ ...form, mode: 'one' }),
              }, '单张'),
            ]),
          ]),
          form.mode === 'batch'
            ? h('div', { key: 'batch', style: C.col }, [
                h('div', { key: 'dir' }, [
                  h('label', { key: 'l', style: C.label }, '原图目录'),
                  h('div', { key: 'row', style: C.row }, [
                    h('input', {
                      key: 'i', style: { ...C.input, flex: 1, minWidth: 0 }, value: form.input,
                      onChange: (e) => setForm({ ...form, input: e.target.value }),
                    }),
                    h('button', {
                      key: 'open', type: 'button', style: { ...C.iconBtn, flex: 'none' },
                      title: '在资源管理器中打开原图目录', onClick: () => onOpenDir(form.input),
                    }, h(Icon, { name: 'folder', size: 13 })),
                    h('button', {
                      key: 'save', type: 'button', style: { ...C.iconBtn, flex: 'none' },
                      title: '把当前目录存为预设', onClick: () => onSavePreset(form.input),
                    }, h(Icon, { name: 'plus', size: 13 })),
                  ]),
                  h('div', {
                    key: 'presets',
                    style: { display: 'flex', flexWrap: 'wrap', gap: 4, alignItems: 'center', marginTop: 5 },
                  }, [
                    presetList.length === 0
                      ? h('span', { key: 'empty', style: { ...C.muted, fontSize: 9.5 } }, '暂无预设，点右侧 ＋ 把当前目录存为预设')
                      : presetList.map((preset) => h(PresetChip, {
                          key: preset.id,
                          preset,
                          active: form.input === preset.path,
                          onUse: () => setForm((prev) => ({ ...prev, input: preset.path })),
                          onRun: () => onRunWith({ input: preset.path }),
                          onDelete: () => onDeletePreset(preset.id),
                        })),
                    h('span', {
                      key: 'add',
                      role: 'button',
                      tabIndex: 0,
                      title: '把当前原图目录存为预设',
                      style: { ...C.chip, ...C.chipGhost },
                      onClick: () => onSavePreset(form.input),
                      onKeyDown: (e) => {
                        if (e.key !== 'Enter' && e.key !== ' ') return
                        e.preventDefault()
                        onSavePreset(form.input)
                      },
                    }, [h(Icon, { key: 'i', name: 'plus', size: 9 }), h('span', { key: 't' }, '存为预设')]),
                  ]),
                ]),
                h('div', { key: 'sc', style: C.grid2 }, [
                  h('div', { key: 's' }, [
                    h('label', { key: 'l', style: C.label }, '起始序号'),
                    h('input', { key: 'i', style: C.input, type: 'number', min: 1, value: form.start, onChange: (e) => setForm({ ...form, start: Number(e.target.value) || 1 }) }),
                  ]),
                  h('div', { key: 'c' }, [
                    h('label', { key: 'l', style: C.label }, '生成数量'),
                    h('input', { key: 'i', style: C.input, type: 'number', min: 1, max: 50, value: form.count, onChange: (e) => setForm({ ...form, count: Number(e.target.value) || 1 }) }),
                  ]),
                ]),
              ])
            : h('div', { key: 'one' }, [
                h('label', { key: 'l', style: C.label }, '图片'),
                h('div', { key: 'row', style: C.row }, [
                  h('input', {
                    key: 'i', style: { ...C.input, flex: 1, minWidth: 0 }, value: form.image,
                    placeholder: '拖入图片、Ctrl+V 粘贴，或点下方「选择图片…」',
                    onChange: (e) => setForm({ ...form, image: e.target.value }),
                  }),
                  h('button', {
                    key: 'open', type: 'button',
                    style: { ...C.iconBtn, flex: 'none', ...(form.image ? {} : { opacity: 0.45, cursor: 'not-allowed' }) },
                    title: form.image ? '在资源管理器中打开这张图所在的文件夹' : '先填写图片路径',
                    disabled: !form.image,
                    onClick: () => onOpenDir(dirOf(form.image)),
                  }, h(Icon, { name: 'folder', size: 13 })),
                ]),
                h('div', { key: 'pick', style: { display: 'flex', gap: 5, flexWrap: 'wrap', alignItems: 'center', marginTop: 5 } }, [
                  h('button', { key: 'file', type: 'button', style: { ...C.button, padding: '3px 8px', fontSize: 10 }, onClick: onChooseImage },
                    [h(Icon, { key: 'i', name: 'file', size: 11 }), '选择图片…']),
                  h('button', { key: 'lib', type: 'button', style: { ...C.button, padding: '3px 8px', fontSize: 10 }, onClick: onOpenImagePicker },
                    [h(Icon, { key: 'i', name: 'images', size: 11 }), '从图库选']),
                  h('span', { key: 'hint', style: { ...C.muted, fontSize: 9, flex: 1, minWidth: 120 } },
                    hasHostPathBridge() ? '也可直接拖入 / Ctrl+V 粘贴（用原文件，不复制）' : '拖入 / 粘贴会复制一份再生成'),
                ]),
                form.image
                  ? h('div', { key: 'picked', style: { ...C.pickedBox, marginTop: 5 } }, [
                      h('img', {
                        key: 'i', src: fileUrl(form.image), alt: '', style: C.pickedImg,
                        onError: (e) => { e.currentTarget.style.visibility = 'hidden' },
                      }),
                      h('div', { key: 't', style: { flex: 1, minWidth: 0 } }, [
                        h('div', { key: 'n', style: { fontSize: 10.5, fontWeight: 600, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, nameOf(form.image)),
                        h('div', { key: 'p', style: { ...C.muted, fontSize: 8.5, wordBreak: 'break-all' } }, form.image),
                      ]),
                      h('button', {
                        key: 'x', type: 'button',
                        style: { ...C.iconBtn, width: 20, height: 20, border: 'none', background: 'transparent', flex: 'none' },
                        title: '清除已选图片', onClick: () => setForm((prev) => ({ ...prev, image: '' })),
                      }, h(Icon, { name: 'x', size: 10 })),
                    ])
                  : null,
              ]),
          h('div', { key: 'pal' }, [
            h('label', { key: 'l', style: C.label }, '成品色号库（只决定成品颜色）'),
            h('select', { key: 's', style: C.select, value: form.palette, onChange: (e) => setForm({ ...form, palette: e.target.value }) },
              paletteOptions.map((o) => h('option', { key: o.value, value: o.value }, o.label))),
            h('div', {
              key: 'freehint',
              style: { ...C.muted, fontSize: 9.5, lineHeight: 1.55, border: `1px solid ${border}`, background: base, borderRadius: 8, padding: '6px 8px', marginTop: 5 },
            }, '默认提示词是「平涂风格 · 自由五色」：硬边色块、强剪影、不限色号。生成后自动识别 5 个色区，再匹配到所选色号库的 5 个板层。可在「运行记录」→ 作品 →「五色 → 板层」里手动调整。'),
          ]),
          h('div', { key: 'seed', style: C.row }, [
            h('div', { key: 'w', style: { flex: 1 } }, [
              h('label', { key: 'l', style: C.label }, '随机种子 (Seed)'),
              h('input', { key: 'i', style: C.input, type: 'number', value: form.seed, onChange: (e) => setForm({ ...form, seed: Number(e.target.value) || 0 }) }),
            ]),
            h('button', {
              key: 'd', type: 'button', style: { ...C.button, alignSelf: 'flex-end' }, title: '随机种子',
              onClick: () => setForm({ ...form, seed: Math.floor(1e7 + Math.random() * 9e7) }),
            }, h(Icon, { name: 'dice', size: 13 })),
          ]),
          h('div', { key: 'reuse', style: { ...C.layerRow, padding: '6px 7px' } }, [
            h('div', { key: 't', style: { flex: 1 } }, [
              h('div', { key: 'a', style: { fontSize: 10.5, fontWeight: 600 } }, '复用生成稿'),
              h('div', { key: 'b', style: { fontSize: 9, color: faint } }, '目录内已有中间底稿时跳过重绘'),
            ]),
            h('button', {
              key: 'sw', type: 'button', role: 'switch', 'aria-checked': form.reuse,
              style: { width: 34, height: 18, borderRadius: 9, border: 'none', cursor: 'pointer', padding: 2, background: form.reuse ? 'var(--dsw-alias-brand-primary)' : 'var(--dsw-alias-interactive-bg-hover)' },
              onClick: () => setForm({ ...form, reuse: !form.reuse }),
            }, h('div', {
              key: 'k', style: { width: 14, height: 14, borderRadius: 7, background: brandOn, transition: 'transform .2s', transform: form.reuse ? 'translateX(16px)' : 'translateX(0)' },
            })),
          ]),
          runError ? h('div', { key: 'err', style: C.errorBox }, [h(Icon, { key: 'i', name: 'alert', size: 12 }), h('span', { key: 't' }, runError)]) : null,
          h('button', {
            key: 'go', type: 'button', style: { ...C.primary(brandOn), ...(canRun ? {} : C.primaryDisabled) },
            disabled: !canRun, onClick: () => onRun(),
          }, [h(Icon, { key: 'i', name: 'play', size: 13 }), runLabel]),
        ]),
        h('div', { key: 'prompt', style: { ...C.card, alignSelf: 'start', minWidth: 0 } }, [
          h('div', { key: 'h', style: C.row }, [
            h(SectionTitle, { key: 't', icon: 'sparkles' }, '提示词配置 · 平涂五色'),
            selected ? h('span', {
              key: 'p', style: {
                display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 9.5, padding: '1px 6px', borderRadius: 5,
                border: `1px solid ${selected.colors.mask}`, background: `${selected.colors.mask}22`, color: text,
              },
            }, [h('span', { key: 'd', style: { width: 7, height: 7, borderRadius: 4, background: selected.colors.mask } }), `成品：${selected.name}`]) : null,
            h('button', {
              key: 'lib', type: 'button',
              style: { ...C.button, padding: '3px 6px', fontSize: 9.5 },
              title: '管理提示词库（多套保存 / 套用 / 覆盖 / 删除）',
              onClick: () => setPromptLibOpen(true),
            }, [h(Icon, { key: 'i', name: 'book', size: 10 }), `管理${promptList.length > 0 ? ` ${promptList.length}` : ''}`]),
            h('button', { key: 'r', type: 'button', style: { ...C.button, padding: '3px 6px', fontSize: 9.5 }, onClick: onResetPrompt }, [h(Icon, { key: 'i', name: 'rotate', size: 10 }), '恢复默认']),
          ]),
          h('textarea', {
            // 提示词通常有几百字，110px 只露出三四行；用户要求放大三倍（2026-12-09）
            key: 'box', style: { ...C.input, minHeight: 330, resize: 'vertical', fontFamily: 'inherit', lineHeight: 1.5 },
            value: displayPrompt, disabled: promptBusy,
            placeholder: '留空则使用「平涂风格 · 自由五色」默认提示词',
            onChange: (e) => setForm((prev) => ({ ...prev, prompt: e.target.value })),
          }),
          h('div', { key: 'm', style: { ...C.muted, display: 'flex', justifyContent: 'space-between', gap: 8 } }, [
            h('span', { key: 'l' }, '留空自动使用「平涂风格 · 自由五色」默认提示词（与色号库无关）'),
            h('span', { key: 's', style: { fontFamily: 'monospace' } }, promptState),
          ]),
          h('label', { key: 'mt', style: { display: 'flex', alignItems: 'flex-start', gap: 6, marginTop: 6, fontSize: 10, cursor: 'pointer', lineHeight: 1.5 } }, [
            h('input', {
              key: 'i', type: 'checkbox', checked: Boolean(form.markTransitions),
              style: { marginTop: 2, flex: 'none' },
              onChange: (e) => setForm((prev) => ({ ...prev, markTransitions: e.target.checked })),
            }),
            h('span', { key: 't' }, '让模型标出过渡区（仅本次生成）：在提示词末尾要求模型用相邻两色的小圆点带标出需要的渐变；生成后进入「运行记录 → 图像编辑」用波点过渡模块调整。'),
          ]),
        ]),
        h('div', { key: 'wf', style: { ...C.card, alignSelf: 'start', minWidth: 0 } }, [
          h('div', { key: 'h', style: C.row }, [
            h(SectionTitle, { key: 't', icon: 'layers' }, 'ComfyUI 工作流'),
            h('button', { key: 'o', type: 'button', style: { ...C.button, padding: '3px 6px', fontSize: 9.5 }, onClick: onOpenComfy }, [h('span', { key: 's' }, '打开'), h(Icon, { key: 'i', name: 'external', size: 10 })]),
          ]),
          h('select', { key: 'sel', style: C.select, value: workflowId, onChange: (e) => setWorkflowId(e.target.value) },
            (workflows?.workflows ?? []).map((w) => h('option', { key: w.id, value: w.id }, `${w.file} ${w.valid ? '✓ 有效' : '✗ 异常'}`))),
          wf ? h('div', { key: 'desc', style: C.muted }, `节点 ${wf.nodes.length} 个 · 映射${wf.valid ? '有效' : '无效'}`) : null,
          wf?.valid === false
            ? h('div', { key: 'bad', style: C.errorBox }, [h(Icon, { key: 'i', name: 'shield', size: 12 }), h('span', { key: 't' }, wf.errors?.join('；') || '节点映射无效')])
            : h('div', { key: 'ok', style: C.okBox }, [h(Icon, { key: 'i', name: 'check', size: 12 }), h('span', { key: 't' }, '节点映射有效')]),
          wf ? h('div', { key: 'nodes', style: { display: 'flex', flexDirection: 'column', gap: 5 } }, wf.nodes.map((n) => h('div', {
            key: n.id,
            style: { ...C.layerRow, alignItems: 'flex-start', flexDirection: 'column', gap: 2, padding: '5px 6px' },
          }, [
            h('div', { key: 'h', style: { display: 'flex', alignItems: 'center', gap: 6, width: '100%' } }, [
              h('span', { key: 'id', style: { fontFamily: 'monospace', fontSize: 9.5, color: 'var(--dsw-alias-brand-primary)', fontWeight: 700 } }, `#${n.id}`),
              h('span', { key: 't', style: { fontFamily: 'monospace', fontSize: 9.5, color: muted, flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, n.class_type),
            ]),
            n.title ? h('div', { key: 'ti', style: { fontSize: 10 } }, n.title) : null,
            Object.keys(n.inputs || {}).length
              ? h('div', { key: 'p', style: { ...C.mono, whiteSpace: 'normal', wordBreak: 'break-all' } },
                  Object.entries(n.inputs).map(([k, v]) => `${k}=${String(v).slice(0, 48)}`).join(', '))
              : null,
          ]))) : null,
        ]),
        promptLibOpen
          ? h('div', { key: 'promptLib', style: C.modal, onClick: () => setPromptLibOpen(false) }, [
              h('div', { key: 'card', style: C.modalCard, onClick: (e) => e.stopPropagation() }, [
                h('div', { key: 'h', style: C.modalHead }, [
                  h(Icon, { key: 'i', name: 'book', size: 15, style: { color: 'var(--dsw-alias-brand-primary)' } }),
                  h('span', { key: 't', style: { fontSize: 12, fontWeight: 700 } }, '提示词库'),
                  h('span', { key: 'c', style: C.badge }, `${promptList.length} 条`),
                  h('span', { key: 'sp', style: { flex: 1 } }),
                  h('button', {
                    key: 'x', type: 'button', style: { ...C.button, padding: '3px 8px', fontSize: 10.5 }, title: '关闭提示词库',
                    onClick: () => setPromptLibOpen(false),
                  }, [h(Icon, { key: 'i', name: 'x', size: 11 }), '关闭']),
                ]),
                h('div', { key: 'b', style: C.modalBody }, [
                  promptLibBusy && promptList.length === 0
                    ? h('div', { key: 'l', style: C.muted }, '提示词库加载中…')
                    : null,
                  !promptLibBusy && promptList.length === 0
                    ? h('div', { key: 'e', style: { ...C.muted, padding: 10, textAlign: 'center' } },
                        promptLib
                          ? '提示词库还是空的。先在文本框里写好提示词，再点下方「把当前文本框存为新提示词」。'
                          : '提示词库还没读到（原因见上方横幅）。关掉弹层重进「生成参数」会重新拉取。')
                    : null,
                  ...promptList.map((item) => {
                    const chars = [...item.text]
                    const summary = chars.length > 80 ? `${chars.slice(0, 80).join('')}…` : item.text
                    return h('div', { key: item.id, style: C.promptRow }, [
                      h('div', { key: 'm', style: { flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', gap: 3 } }, [
                        h('div', { key: 'h', style: { display: 'flex', alignItems: 'center', gap: 5, minWidth: 0 } }, [
                          h('span', {
                            key: 'n',
                            style: { fontSize: 11, fontWeight: 700, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
                          }, item.name),
                          item.palette ? h('span', { key: 'p', style: { ...C.badge, fontSize: 9 } }, item.palette) : null,
                        ]),
                        h('div', { key: 't', style: { ...C.mono, fontSize: 9.5 }, title: item.text }, summary),
                      ]),
                      h('div', { key: 'a', style: { display: 'flex', alignItems: 'center', gap: 4, flex: 'none' } }, [
                        h('button', {
                          key: 'apply', type: 'button', style: { ...C.button, padding: '3px 6px', fontSize: 9.5 },
                          title: '把这一条写进「提示词配置」文本框',
                          onClick: () => { onPromptLibApply(item.text); setPromptLibOpen(false) },
                        }, [h(Icon, { key: 'i', name: 'check', size: 10 }), '套用']),
                        h('button', {
                          key: 'over', type: 'button', style: { ...C.button, padding: '3px 6px', fontSize: 9.5 },
                          title: '用当前文本框的内容覆盖这一条', disabled: promptLibBusy,
                          onClick: () => onPromptLibSave({ id: item.id, name: item.name, palette: item.palette, text: overwriteText }),
                        }, [h(Icon, { key: 'i', name: 'save', size: 10 }), '覆盖']),
                        h('button', {
                          key: 'del', type: 'button',
                          style: { ...C.iconBtn, width: 22, height: 22, color: TONE.error }, disabled: promptLibBusy,
                          title: '删除这一条', onClick: () => onPromptLibDelete(item.id),
                        }, h(Icon, { name: 'trash', size: 12 })),
                      ]),
                    ])
                  }),
                ]),
                h('div', { key: 'f', style: C.modalFoot }, [
                  h('span', { key: 'm', style: { ...C.muted, fontSize: 9.5, width: '100%' } }, `标签取自当前色系：${form.palette}`),
                  // 内联命名输入：不用 window.prompt —— Electron 渲染进程里 prompt() 不弹窗、
                  // 直接返回 null，点了会静默无反应（这正是「提示词管理无法写入」的原因）。
                  h('input', {
                    key: 'name',
                    'data-pcb-prompt-name': 'true',
                    style: { ...C.input, flex: 1, minWidth: 110 },
                    value: draftPromptName,
                    placeholder: '给这套提示词起个名字',
                    onChange: (e) => setDraftPromptName(e.target.value),
                    onKeyDown: (e) => {
                      if (e.key !== 'Enter') return
                      e.preventDefault()
                      void saveNewPrompt()
                    },
                  }),
                  h('button', {
                    key: 'add', type: 'button',
                    style: { ...C.button, flex: 'none' },
                    disabled: promptLibBusy || String(draftPromptName).trim() === '',
                    title: '把当前提示词文本框的内容存成一条新提示词',
                    onClick: () => { void saveNewPrompt() },
                  }, [h(Icon, { key: 'i', name: 'plus', size: 11 }), '保存为提示词']),
                ]),
              ]),
            ])
          : null,
      ])
    }

    // ------------------------------------------------------------------
    // 作品图库
    // ------------------------------------------------------------------
    function GalleryPane({ kind, setKind, gallery, palettes, jobs, paletteFilter, setPaletteFilter, onOpen, loading, onOpenLocation, sortOrder = 'newest', setSortOrder }) {
      const items = gallery?.items ?? []
      const groups = gallery?.groups ?? []
      const paletteList = palettes?.palettes ?? []
      const paletteOf = (dir) => {
        const match = String(dir).match(/job_\d+_\d+_[0-9a-f]+/)
        if (!match) return null
        const job = (jobs ?? []).find((j) => j.id === match[0])
        return job?.request?.palette ?? null
      }
      const filteredGroups = groups.filter((g) => paletteFilter === 'all' || paletteOf(g.dir) === paletteFilter)
      // 按这组里最新的文件时间排；服务端返回的是目录遍历顺序，没有时间语义
      const mtimeOf = (g) => (g.files ?? []).reduce((m, f) => Math.max(m, f.mtime || 0), 0)
      const sortedGroups = [...filteredGroups].sort((a, b) => (
        sortOrder === 'oldest' ? mtimeOf(a) - mtimeOf(b) : mtimeOf(b) - mtimeOf(a)
      ))
      const filteredItems = items
      const isEmpty = kind === 'final' ? sortedGroups.length === 0 : filteredItems.length === 0
      return h('div', { style: C.body }, [
        h('div', { key: 'filter', style: C.galleryBar }, [
          h('div', { key: 'cats', style: { display: 'flex', gap: 4 } }, [
            [['source', '原图'], ['generated', '生成图'], ['final', '成品']].map(([value, label]) => h('button', {
              key: value, type: 'button',
              style: {
                ...C.button, flex: 1, justifyContent: 'center', padding: '5px 4px', fontSize: 10.5,
                ...(kind === value ? { borderColor: 'var(--dsw-alias-brand-primary)', color: 'var(--dsw-alias-brand-primary)', background: 'color-mix(in srgb, var(--dsw-alias-brand-primary) 12%, transparent)' } : {}),
              },
              onClick: () => setKind(value),
            }, label)),
          ]),
          h('select', {
            key: 'pal', style: C.select, value: paletteFilter,
            onChange: (e) => setPaletteFilter(e.target.value),
          }, [
            h('option', { key: 'all', value: 'all' }, '全部色系'),
            ...paletteList.map((p) => h('option', { key: p.slug, value: p.slug }, p.name)),
          ]),
          kind === 'final'
            ? h('button', {
              key: 'sort', type: 'button',
              style: { ...C.button, flex: 'none', padding: '5px 8px', fontSize: 10.5, whiteSpace: 'nowrap' },
              title: '切换成品排序：最新在前 / 最旧在前',
              onClick: () => setSortOrder?.(sortOrder === 'newest' ? 'oldest' : 'newest'),
            }, [
              h(Icon, { key: 'i', name: 'sort', size: 11 }),
              sortOrder === 'oldest' ? '最旧在前' : '最新在前',
            ])
            : null,
        ]),
        loading ? h('div', { key: 'l', style: C.muted }, '加载中…') : null,
        !loading && isEmpty
          ? h('div', { key: 'empty', style: { ...C.card, alignItems: 'center', padding: 18, borderStyle: 'dashed' } }, [
              h(Icon, { key: 'i', name: 'images', size: 22, style: { color: faint } }),
              h('div', { key: 't', style: { ...C.muted, textAlign: 'center' } }, '当前分类下暂无作品。去「生成参数」跑一张，结果会自动归档。'),
            ])
          : null,
        kind === 'final'
          ? sortedGroups.map((group) => {
            // 原图放在最左一格：拿到 job.json 里的 source 才插，取不到就照旧
            const files = group.source
              ? [{ path: group.source, name: '原图', isSource: true }, ...group.files]
              : group.files
            return h('div', { key: group.dir, style: C.card }, [
              h('div', { key: 'h', style: C.row }, [
                h('span', { key: 'n', style: { ...C.mono, flex: 1, whiteSpace: 'normal', wordBreak: 'break-all' } }, group.name),
                h('span', { key: 'c', style: C.badge }, `${group.files.length} 件套`),
                h('button', {
                  key: 'o', type: 'button', style: { ...C.iconBtn, width: 22, height: 22, flex: 'none' },
                  title: '在资源管理器中打开这个成品文件夹', onClick: () => onOpenLocation(group.dir, false),
                }, h(Icon, { name: 'folder', size: 12 })),
              ]),
              h('div', { key: 'g', style: C.groupGrid }, files.map((file) => h('div', {
                key: file.path, style: C.thumbCardRel,
              }, [
                h('button', {
                  key: 'b', type: 'button',
                  style: { border: `1px solid ${file.isSource ? 'var(--dsw-alias-brand-primary)' : border}`, borderRadius: 7, overflow: 'hidden', padding: 0, cursor: 'pointer', background: base, width: '100%' },
                  onClick: () => onOpen({ files, index: files.indexOf(file), title: group.name }),
                }, [
                  h('img', { key: 'i', src: fileUrl(file.path), loading: 'lazy', alt: file.name, style: C.thumb }),
                  h('div', { key: 'l', style: { padding: '2px 5px', fontSize: 9, color: file.isSource ? 'var(--dsw-alias-brand-primary)' : muted, textAlign: 'center' } }, file.isSource ? '原图' : file.name.replace(/^\d+_/, '').replace(/\.png$/, '')),
                ]),
                h('button', {
                  key: 'o', type: 'button', style: C.cardAction,
                  title: '在资源管理器中显示这个文件',
                  onClick: (e) => { e.stopPropagation(); onOpenLocation(file.path, true) },
                }, h(Icon, { name: 'folder', size: 11 })),
              ]))),
            ])
          })
          : h('div', { key: 'grid', style: C.thumbGrid }, filteredItems.map((file) => h('div', {
              key: file.path, style: C.thumbCardRel,
            }, [
              h('button', {
                key: 'b', type: 'button', style: C.thumbCard,
                onClick: () => onOpen({ files: [{ path: file.path, name: file.name }], index: 0, title: file.name }),
              }, [
                h('img', { key: 'i', src: fileUrl(file.path), loading: 'lazy', alt: file.name, style: C.thumb }),
                h('div', { key: 'f', style: { ...C.thumbFoot, paddingRight: 26 } }, [
                  h('div', { key: 'n', style: { ...C.mono, whiteSpace: 'normal', wordBreak: 'break-all', fontSize: 9 } }, file.name.length > 30 ? `${file.name.slice(0, 28)}…` : file.name),
                ]),
              ]),
              h('button', {
                key: 'o', type: 'button', style: C.cardAction,
                title: '在资源管理器中显示这个文件',
                onClick: (e) => { e.stopPropagation(); onOpenLocation(file.path, true) },
              }, h(Icon, { name: 'folder', size: 11 })),
            ]))),
      ])
    }

    // ------------------------------------------------------------------
    // 五色识色 → 板层角色（自动匹配 + 手动调整）
    // ------------------------------------------------------------------
    /**
     * 每个成功产物的五色映射编辑条。
     * 自动匹配只是起点：改任意色区的板层角色时，若目标角色已被另一个色区占用，
     * 就把这两个色区对调（始终保持 5 个色区 ↔ 5 个角色的一一对应）；
     * 随后调用 /pcb/remap 让 Python 用新映射重渲，不重新生图。
     */
    function ColorMapEditor({ item, onRemap }) {
      const info = item?.color_regions
      const regions = Array.isArray(info?.regions) ? info.regions : []
      const [open, setOpen] = useState(false)
      const [busy, setBusy] = useState(false)
      const [draft, setDraft] = useState(null)
      if (!info || regions.length !== 5 || info.bindings) return null
      const mapping = draft ?? info.mapping ?? {}
      const disabledRoles = Array.isArray(info.disabled_roles) ? info.disabled_roles : []
      const roleName = (key) => (LAYER_META.find((l) => l.key === key) || {}).label || key
      const change = async (regionId, role) => {
        if (busy || !role) return
        const next = { ...mapping }
        const other = Object.keys(next).find((id) => id !== regionId && next[id] === role)
        if (other) next[other] = next[regionId]
        next[regionId] = role
        setDraft(next)
        setBusy(true)
        try {
          await onRemap(item.outDir, next)
          setDraft(null)
        } finally {
          setBusy(false)
        }
      }
      return h('div', { style: { marginLeft: 18, display: 'flex', flexDirection: 'column', gap: 4, minWidth: 0 } }, [
        h('button', {
          key: 'toggle', type: 'button',
          style: { ...C.button, padding: '2px 6px', fontSize: 9.5, alignSelf: 'flex-start', textAlign: 'left' },
          'data-pcb-colormap-toggle': 'true',
          title: '展开 / 收起五色 → 板层对应关系（可手动调整）',
          onClick: () => setOpen((v) => !v),
        }, [
          h('span', { key: 'a', style: { fontFamily: 'monospace' } }, open ? '▾' : '▸'),
          h('span', { key: 't' }, `五色 → 板层 · ${info.auto ? '自动匹配' : '已手动调整'}`),
        ]),
        open ? h('div', { key: 'body', style: { display: 'flex', flexDirection: 'column', gap: 4 } }, [
          ...regions.map((r) => h('div', {
            key: r.id,
            style: { display: 'flex', alignItems: 'center', gap: 5, minWidth: 0 },
          }, [
            h('span', {
              key: 'sw', title: r.hex,
              style: { width: 14, height: 14, borderRadius: 3, background: r.hex, border: `1px solid ${border}`, flex: 'none' },
            }),
            h('span', { key: 'id', style: { ...C.mono, flex: 'none', color: muted, width: 20 } }, r.id),
            h('span', { key: 'hex', style: { ...C.mono, flex: 'none', width: 58 } }, r.hex),
            h('span', { key: 'share', style: { ...C.mono, flex: 'none', width: 38, textAlign: 'right' } }, `${(Number(r.share || 0) * 100).toFixed(1)}%`),
            h('span', { key: 'ar', style: { ...C.muted, flex: 'none' } }, '→'),
            h('select', {
              key: 'sel',
              'data-pcb-colormap-select': r.id,
              style: { ...C.select, flex: 1, minWidth: 70, padding: '3px 5px', fontSize: 10, opacity: busy ? 0.55 : 1 },
              value: mapping[r.id] ?? '',
              disabled: busy,
              onChange: (e) => { void change(r.id, e.target.value) },
            }, LAYER_META.map((l) => h('option', { key: l.key, value: l.key },
              l.label + (disabledRoles.includes(l.key) ? '（色卡未勾选）' : '')))),
          ])),
          h('div', { key: 'hint', style: { ...C.muted, fontSize: 9, lineHeight: 1.5 } },
            '选到已被占用的板层会自动与那个色区对调；改完立即重渲成品，不重新生图。'),
          disabledRoles.length ? h('div', { key: 'off', style: { fontSize: 9, color: TONE.warn, lineHeight: 1.5 } },
            `色卡里已取消勾选：${disabledRoles.map(roleName).join('、')}。成品不会绘制这些颜色，对应色区会露出下层颜色。`) : null,
        ]) : null,
      ])
    }

    // ------------------------------------------------------------------
    // 运行记录
    // ------------------------------------------------------------------
    function RunsPane({ jobs, selected, onSelect, logTail, onCancel, onRefresh, onNew, onDelete, onRemap, onEdit }) {
      const list = jobs ?? []
      const task = selected
      // 删除确认是「行下方展开的内联确认条」，不用 window.confirm：当前只允许一个任务处于待确认态
      const [confirming, setConfirming] = useState(null)
      return h('div', { style: C.body }, [
        h('div', { key: 'list', style: C.card }, [
          h('div', { key: 'h', style: C.row }, [
            h(SectionTitle, { key: 't', icon: 'history' }, '任务列表'),
            h('button', {
              key: 'n', type: 'button', style: { ...C.button, padding: '3px 7px', fontSize: 10 },
              title: '跳到「生成参数」新建任务', onClick: onNew,
            }, [h(Icon, { key: 'i', name: 'play', size: 10 }), '新建']),
            h('span', { key: 'c', style: C.badge }, `${list.length} 条`),
            h('button', { key: 'r', type: 'button', style: { ...C.iconBtn, width: 22, height: 22 }, title: '刷新', onClick: onRefresh }, h(Icon, { name: 'refresh', size: 12 })),
          ]),
          list.length === 0 ? h('div', { key: 'e', style: { ...C.muted, padding: 8, textAlign: 'center' } }, '暂无任务记录') : null,
          ...list.map((job) => {
            const stats = job.stats ?? { succeeded: 0, failed: 0, total: job.items?.length ?? 0 }
            const total = Math.max(1, stats.total || 1)
            const done = (stats.succeeded ?? 0) + (stats.failed ?? 0)
            const active = task?.id === job.id
            const terminal = isTerminalJob(job.status)
            const editItem = (job.items ?? []).find((it) => it?.state === 'done' && it.outDir && it.color_regions)
            return h('div', {
              key: job.id,
              onClick: () => onSelect(job.id),
              style: {
                ...C.layerRow, flexDirection: 'column', alignItems: 'stretch', gap: 4, cursor: 'pointer', padding: '6px 7px',
                ...(active ? { borderColor: 'var(--dsw-alias-brand-primary)', background: 'color-mix(in srgb, var(--dsw-alias-brand-primary) 8%, transparent)' } : {}),
              },
            }, [
              h('div', { key: 'h', style: C.row }, [
                h('span', { key: 'id', style: { ...C.mono, flex: 1, whiteSpace: 'normal', wordBreak: 'break-all', fontSize: 9.5 } }, `#${job.id}`),
                h(StatusBadge, { key: 's', status: job.status }),
                editItem ? h('button', {
                  key: 'e', type: 'button',
                  style: { ...C.button, padding: '2px 6px', fontSize: 9.5, flex: 'none', fontWeight: 700 },
                  title: '直接打开这个成功作品的图像编辑（色卡绑定 / 柳叶笔 / 波点过渡）',
                  'data-pcb-edit-quick': editItem.outDir,
                  onClick: (e) => { e.stopPropagation(); onSelect(job.id); onEdit?.(editItem.outDir) },
                }, '✎ 编辑') : null,
                h('button', {
                  key: 'd', type: 'button',
                  style: {
                    ...C.iconBtn, width: 22, height: 22, flex: 'none', color: terminal ? TONE.error : faint,
                    ...(terminal ? {} : { opacity: 0.45, cursor: 'not-allowed' }),
                  },
                  disabled: !terminal,
                  title: terminal ? '删除任务记录（可选连产物一起删）' : '任务仍在运行，先取消',
                  onClick: (e) => {
                    e.stopPropagation()
                    setConfirming((prev) => (prev === job.id ? null : job.id))
                  },
                }, h(Icon, { name: 'trash', size: 12 })),
              ]),
              h('div', { key: 'm', style: { ...C.muted, display: 'flex', justifyContent: 'space-between', gap: 6 } }, [
                h('span', { key: 'p' }, `${job.mode === 'batch' ? '批量' : '单张'} · ${job.request?.palette ?? ''}`),
                h('span', { key: 'n', style: { fontFamily: 'monospace' } }, `${done}/${total}`),
              ]),
              h('div', { key: 'b', style: C.progress }, [
                h('div', { key: 's', style: { width: `${Math.round(((stats.succeeded ?? 0) / total) * 100)}%`, background: TONE.success } }),
                h('div', { key: 'f', style: { width: `${Math.round(((stats.failed ?? 0) / total) * 100)}%`, background: TONE.error } }),
              ]),
              job.status === 'running' || job.status === 'queued'
                ? h('div', { key: 'c', style: { display: 'flex', justifyContent: 'flex-end' } }, [
                    h('button', {
                      key: 'x', type: 'button', style: C.dangerBtn,
                      onClick: (e) => { e.stopPropagation(); onCancel(job.id) },
                    }, [h(Icon, { key: 'i', name: 'square', size: 9 }), '取消运行']),
                  ])
                : null,
              confirming === job.id
                ? h('div', {
                    key: 'confirm', style: C.confirmBar,
                    onClick: (e) => e.stopPropagation(),
                  }, [
                    h('span', { key: 't', style: { ...C.muted, fontSize: 9.5, flex: '1 1 100%' } },
                      `确认删除任务 #${job.id}？默认只删记录，产物目录保留。`),
                    h('button', {
                      key: 'r', type: 'button', style: C.dangerBtn,
                      onClick: () => { setConfirming(null); onDelete(job.id, false) },
                    }, [h(Icon, { key: 'i', name: 'trash', size: 9 }), '确认删除记录']),
                    h('button', {
                      key: 'p', type: 'button', style: C.dangerBtn,
                      title: '记录与 outputDir/<任务 ID> 一起删除，不可恢复',
                      onClick: () => { setConfirming(null); onDelete(job.id, true) },
                    }, [h(Icon, { key: 'i', name: 'trash', size: 9 }), '连产物一起删']),
                    h('button', {
                      key: 'c', type: 'button', style: { ...C.button, padding: '3px 7px', fontSize: 10 },
                      onClick: () => setConfirming(null),
                    }, '取消'),
                  ])
                : null,
            ])
          }),
        ]),
        task ? h('div', { key: 'detail', style: C.card }, [
          h('div', { key: 'h', style: C.row }, [
            h('span', { key: 'id', style: { fontFamily: 'monospace', fontSize: 11, fontWeight: 700, flex: 1, overflow: 'hidden', textOverflow: 'ellipsis' } }, `#${task.id}`),
            h(StatusBadge, { key: 's', status: task.status, pulse: true }),
            task.status === 'running' || task.status === 'queued'
              ? h('button', { key: 'c', type: 'button', style: C.dangerBtn, onClick: () => onCancel(task.id) }, [h(Icon, { key: 'i', name: 'square', size: 9 }), '取消'])
              : null,
          ]),
          h('div', { key: 'meta', style: C.col }, [
            h('div', { key: 'd', style: C.row }, [
              h('span', { key: 'l', style: { ...C.muted, width: 40, flex: 'none' } }, '输出'),
              h('span', { key: 'v', style: { ...C.mono, flex: 1, whiteSpace: 'normal', wordBreak: 'break-all' } }, task.outDir ?? ''),
            ]),
            h('div', { key: 's', style: C.row }, [
              h('span', { key: 'l', style: { ...C.muted, width: 40, flex: 'none' } }, '统计'),
              h('span', { key: 'v', style: { ...C.mono, flex: 1 } }, `成功 ${task.stats?.succeeded ?? 0} · 失败 ${task.stats?.failed ?? 0} · 共 ${task.stats?.total ?? 0}`),
            ]),
          ]),
          h('div', { key: 'items', style: C.col }, (task.items ?? []).map((item) => h('div', {
            key: item.index,
            style: { ...C.layerRow, alignItems: 'stretch', flexDirection: 'column', gap: 4, padding: '4px 6px' },
          }, [
            h('div', { key: 'row', style: { display: 'flex', alignItems: 'flex-start', gap: 5 } }, [
              h('span', { key: 'i', style: { ...C.mono, width: 18, flex: 'none' } }, `#${item.index}`),
              h('div', { key: 'm', style: { flex: 1, minWidth: 0 } }, [
                h('div', { key: 's', style: { ...C.mono, whiteSpace: 'normal', wordBreak: 'break-all', fontSize: 9.5 } }, String(item.source ?? '').split(/[\\/]/).pop() || ''),
                item.error ? h('div', { key: 'e', style: { fontSize: 9, color: TONE.error, lineHeight: 1.4 } }, item.error) : null,
              ]),
              h('span', {
                key: 'st',
                style: { fontSize: 9, color: item.state === 'done' ? TONE.success : item.state === 'failed' ? TONE.error : TONE.warn, flex: 'none' },
              }, item.state === 'done' ? '成功' : item.state === 'failed' ? '失败' : item.state === 'running' ? '处理中' : '等待'),
            ]),
            item.state === 'done' ? h(ColorMapEditor, { key: 'map', item, onRemap }) : null,
            item.state === 'done' && item.outDir ? h('button', {
              key: 'edit', type: 'button',
              style: {
                alignSelf: 'flex-start', marginLeft: 18, ...C.button, padding: '2px 6px', fontSize: 9.5,
                fontWeight: 700, borderColor: 'var(--dsw-alias-brand-primary)',
              },
              title: '打开图像编辑：色卡一对多绑定 / 柳叶笔改色块 / 波点过渡（不重新生图）',
              'data-pcb-edit-open': item.outDir,
              onClick: (e) => { e.stopPropagation(); onEdit?.(item.outDir) },
            }, '✎ 图像编辑') : null,
          ]))),
          h('div', { key: 'log', style: C.logBox }, (logTail ?? []).join('\n') || '（暂无日志）'),
        ]) : null,
      ])
    }

    // ------------------------------------------------------------------
    // 图像编辑模块（生成后）
    // ------------------------------------------------------------------
    /**
     * 弹出式编辑器：色区色卡 ↔ PCB 色卡一对多勾选绑定 / 柳叶笔等手绘改色块 /
     * 波点过渡区。每次提交都走 /pcb/edit，Python 从基线色区图重放笔画再重渲成品；
     * 不重新调用模型，generated.png 保持不变。坐标都是归一化生成稿像素坐标。
     */
    function ImageEditor({ outDir, onClose, onSaved }) {
      const [snap, setSnap] = useState(null)
      const [bindings, setBindings] = useState(null)
      const [transitions, setTransitions] = useState([])
      const [strokes, setStrokes] = useState([])
      const [loading, setLoading] = useState(true)
      const [busy, setBusy] = useState(false)
      const [error, setError] = useState('')
      const [status, setStatus] = useState('')
      const [tool, setTool] = useState('leaf')
      const [paintRegion, setPaintRegion] = useState('c1')
      const [brush, setBrush] = useState(24)
      const [mode, setMode] = useState('paint')
      const [selected, setSelected] = useState(null)
      const [dirty, setDirty] = useState(false)
      const [view, setView] = useState('labels')
      const [paletteList, setPaletteList] = useState([])
      const [wireGeometry, setWireGeometry] = useState({})
      const [linking, setLinking] = useState(null)
      const busyRef = useRef(false)
      const canvasRef = useRef(null)
      const baseImageRef = useRef(null)
      const dragRef = useRef(null)
      const graphRef = useRef(null)
      const linkingRef = useRef(null)

      const regionHex = useMemo(() => {
        const m = {}
        for (const r of snap?.regions ?? []) m[r.id] = r.hex
        return m
      }, [snap?.regions])

      const regionByHex = useMemo(() => {
        const m = {}
        for (const r of snap?.regions ?? []) m[String(r.hex).toUpperCase()] = r.id
        return m
      }, [snap?.regions])

      const roleLabel = useCallback((key) => {
        const hit = LAYER_META.find((l) => l.key === key)
        return hit ? hit.label : key
      }, [])

      const loadLabelsIntoCanvas = useCallback(async (s) => {
        const img = await new Promise((resolve, reject) => {
          const im = new Image()
          im.onload = () => resolve(im)
          im.onerror = () => reject(new Error('色块图加载失败'))
          im.src = fileUrl(s.labels) + `&v=${encodeURIComponent(s.revision)}&t=${Date.now()}`
        })
        const c = canvasRef.current
        if (!c) return
        c.width = s.width
        c.height = s.height
        const ctx = c.getContext('2d', { willReadFrequently: true })
        ctx.imageSmoothingEnabled = false
        ctx.clearRect(0, 0, c.width, c.height)
        ctx.drawImage(img, 0, 0, c.width, c.height)
        baseImageRef.current = ctx.getImageData(0, 0, c.width, c.height)
      }, [])

      const acceptSnapshot = useCallback((s) => {
        setSnap(s)
        setBindings(s.bindings ?? {})
        setStrokes(s.strokes ?? [])
        setTransitions(s.transitions ?? [])
        setDirty(false)
        setSelected((prev) => ((s.transitions ?? []).some((t) => t.id === prev) ? prev : ((s.transitions ?? [])[0]?.id ?? null)))
        if (onSaved) onSaved(s)
      }, [onSaved])

      useEffect(() => {
        let alive = true
        setLoading(true); setError('')
        Promise.all([
          api.get(`pcb/edit?outDir=${encodeURIComponent(outDir)}`),
          api.get('pcb/palettes').catch(() => null),
        ]).then(([s, paletteSnapshot]) => {
          if (!alive) return
          setSnap(s); setBindings(s.bindings); setTransitions(s.transitions ?? []); setStrokes(s.strokes ?? [])
          setPaletteList(paletteSnapshot?.palettes ?? [])
          setPaintRegion(s.regions?.[0]?.id ?? 'c1')
          setBrush(Math.max(6, Math.round(Math.min(s.width, s.height) * 0.025)))
          setSelected(s.transitions?.[0]?.id ?? null)
          setLoading(false)
        }).catch((e) => { if (alive) { setError(e.message); setLoading(false) } })
        return () => { alive = false }
      }, [outDir])

      useEffect(() => {
        if (!snap) return undefined
        let alive = true
        loadLabelsIntoCanvas(snap).catch((e) => { if (alive) setError(e.message) })
        return () => { alive = false }
      }, [snap?.revision, snap?.labels, loadLabelsIntoCanvas])

      const measureWires = useCallback(() => {
        const root = graphRef.current
        if (!root || !bindings) { setWireGeometry({}); return }
        const box = root.getBoundingClientRect()
        const next = {}
        for (const [rid, roles] of Object.entries(bindings)) {
          const sp = root.querySelector(`[data-pcb-port="from:${rid}"]`)
          if (!sp) continue
          const sr = sp.getBoundingClientRect()
          for (const role of roles ?? []) {
            const tp = root.querySelector(`[data-pcb-port="to:${role}"]`)
            if (!tp) continue
            const tr = tp.getBoundingClientRect()
            next[`${rid}:${role}`] = {
              x1: sr.left + sr.width / 2 - box.left, y1: sr.top + sr.height / 2 - box.top,
              x2: tr.left + tr.width / 2 - box.left, y2: tr.top + tr.height / 2 - box.top,
            }
          }
        }
        setWireGeometry(next)
      }, [bindings])

      useEffect(() => {
        if (!snap) return undefined
        const raf = requestAnimationFrame(measureWires)
        return () => cancelAnimationFrame(raf)
      }, [measureWires, snap?.palette?.slug, paletteList, busy])

      useEffect(() => {
        const root = graphRef.current
        if (!root || typeof ResizeObserver === 'undefined') return undefined
        const observer = new ResizeObserver(() => measureWires())
        observer.observe(root)
        window.addEventListener('resize', measureWires)
        return () => { observer.disconnect(); window.removeEventListener('resize', measureWires) }
      }, [measureWires, snap?.revision])

      const commit = useCallback(async (patch) => {
        if (busyRef.current) return false
        busyRef.current = true
        setBusy(true); setError('')
        const body = {
          outDir,
          bindings: patch.bindings !== undefined ? patch.bindings : bindings,
          strokes: patch.strokes !== undefined ? patch.strokes : strokes,
          transitions: patch.transitions !== undefined ? patch.transitions : transitions,
        }
        if (patch.palette !== undefined) body.palette = patch.palette
        try {
          const s = await api.put('pcb/edit', body)
          acceptSnapshot(s)
          setStatus((s.warnings ?? []).length ? (s.warnings ?? []).join('；') : `已保存并重渲 · 第 ${s.revision} 版`)
          return true
        } catch (e) {
          setError(e.message)
          return false
        } finally {
          busyRef.current = false
          setBusy(false)
        }
      }, [outDir, bindings, strokes, transitions, acceptSnapshot])

      const toggleBinding = async (rid, role) => {
        if (busyRef.current || !bindings) return
        const prev = bindings
        const cur = bindings[rid] ?? []
        const next = { ...prev, [rid]: cur.includes(role) ? cur.filter((r) => r !== role) : [...cur, role] }
        if (!Object.values(next).some((list) => list.length)) {
          setError('至少要保留一个色区 → 板层绑定')
          return
        }
        setBindings(next)
        const ok = await commit({ transitions, strokes, bindings: next })
        if (!ok) setBindings(prev)
      }

      const connectBinding = async (rid, role) => {
        if (busyRef.current || !bindings) return
        if ((bindings[rid] ?? []).includes(role)) return
        const prev = bindings
        const next = { ...prev, [rid]: [...(prev[rid] ?? []), role] }
        setBindings(next)
        const ok = await commit({ transitions, strokes, bindings: next })
        if (!ok) setBindings(prev)
        else setStatus(`已连接 ${rid} → ${roleLabel(role)}`)
      }

      const beginLink = (e, rid) => {
        if (busyRef.current || !graphRef.current) return
        e.preventDefault()
        e.stopPropagation()
        try { e.currentTarget.setPointerCapture(e.pointerId) } catch { /* 忽略 */ }
        const root = graphRef.current
        const box = root.getBoundingClientRect()
        const sr = e.currentTarget.getBoundingClientRect()
        const next = {
          from: rid,
          x1: sr.left + sr.width / 2 - box.left, y1: sr.top + sr.height / 2 - box.top,
          x: e.clientX - box.left, y: e.clientY - box.top, hover: null,
        }
        linkingRef.current = next
        setLinking(next)
      }

      const moveLink = (e) => {
        const cur = linkingRef.current
        if (!cur || !graphRef.current) return
        const box = graphRef.current.getBoundingClientRect()
        const el = document.elementFromPoint(e.clientX, e.clientY)
        const target = el?.closest?.('[data-pcb-role-node]')
        const next = { ...cur, x: e.clientX - box.left, y: e.clientY - box.top, hover: target?.getAttribute('data-pcb-role') ?? null }
        linkingRef.current = next
        setLinking(next)
      }

      const endLink = (e) => {
        const cur = linkingRef.current
        if (!cur) return
        linkingRef.current = null
        setLinking(null)
        const el = document.elementFromPoint(e.clientX, e.clientY)
        const role = el?.closest?.('[data-pcb-role-node]')?.getAttribute('data-pcb-role')
        if (role) void connectBinding(cur.from, role)
      }

      const cancelLink = () => {
        linkingRef.current = null
        setLinking(null)
      }

      const resetBindings = async () => {
        if (busyRef.current) return
        const next = snap.defaultBindings ?? bindings
        setBindings(next)
        const ok = await commit({ bindings: next })
        if (!ok && snap?.bindings) setBindings(snap.bindings)
      }

      const switchPalette = async (slug) => {
        if (busyRef.current || !slug || slug === snap?.palette?.slug) return
        const ok = await commit({ palette: slug })
        if (ok) setStatus('已切换 PCB 色系并重渲')
      }

      const undoStroke = async () => {
        if (busyRef.current || strokes.length === 0) return
        const prev = strokes
        const next = strokes.slice(0, -1)
        setStrokes(next)
        const ok = await commit({ strokes: next })
        if (!ok) setStrokes(prev)
      }

      const patchTransition = (id, patch) => {
        const next = transitions.map((t) => (t.id === id ? { ...t, ...patch } : t))
        setTransitions(next)
        setDirty(true)
      }

      const applyTransitionEdits = async () => {
        if (busyRef.current) return
        await commit({ transitions })
      }

      const toggleTransition = async (id) => {
        if (busyRef.current) return
        const next = transitions.map((t) => (t.id === id ? { ...t, enabled: !t.enabled } : t))
        setTransitions(next)
        const ok = await commit({ transitions: next })
        if (!ok) setTransitions(transitions)
      }

      const removeTransition = async (id) => {
        if (busyRef.current) return
        const next = transitions.filter((t) => t.id !== id)
        setTransitions(next)
        const ok = await commit({ transitions: next })
        if (!ok) setTransitions(transitions)
      }

      const suggestTransitions = async () => {
        if (busyRef.current) return
        if (dirty) {
          const ok = await commit({})
          if (!ok) return
        }
        busyRef.current = true
        setBusy(true); setError('')
        try {
          const s = await api.post('pcb/edit/suggest', { outDir, limit: 4 })
          acceptSnapshot(s)
          if (s.suggested?.[0]) setSelected(s.suggested[0])
          setStatus((s.suggested ?? []).length
            ? `已按边界添加 ${s.suggested.length} 组过渡区（可在下方调整参数）`
            : (s.warnings ?? []).join('；') || '没有可添加的边界过渡区')
        } catch (e) {
          setError(e.message)
        } finally {
          busyRef.current = false
          setBusy(false)
        }
      }

      const pointOf = (e) => {
        const c = canvasRef.current
        const r = c.getBoundingClientRect()
        return [
          Math.max(0, Math.min(c.width - 1, Math.round((e.clientX - r.left) * c.width / Math.max(1, r.width)))),
          Math.max(0, Math.min(c.height - 1, Math.round((e.clientY - r.top) * c.height / Math.max(1, r.height)))),
        ]
      }

      const restoreBaseImage = () => {
        const c = canvasRef.current
        if (c && baseImageRef.current) c.getContext('2d').putImageData(baseImageRef.current, 0, 0)
      }

      const drawStrokePreview = (ctx, st) => {
        if (st.tool === 'erase') return
        const color = regionHex[st.region] ?? '#FF00FF'
        ctx.save()
        ctx.fillStyle = color
        ctx.strokeStyle = color
        if (st.tool === 'leaf') {
          const p0 = st.points[0]
          const p1 = st.points[st.points.length - 1]
          const dx = p1[0] - p0[0]
          const dy = p1[1] - p0[1]
          const length = Math.hypot(dx, dy)
          const radius = st.size / 2
          if (length < 0.5) {
            ctx.beginPath(); ctx.arc(p0[0], p0[1], radius, 0, Math.PI * 2); ctx.fill()
          } else {
            const nx = -dy / length
            const ny = dx / length
            const pts = []
            const N = 25
            for (let i = 0; i < N; i++) {
              const t = i / (N - 1)
              const half = radius * Math.pow(Math.sin(Math.PI * t), 0.7)
              pts.push([p0[0] + dx * t + nx * half, p0[1] + dy * t + ny * half])
            }
            for (let i = N - 1; i >= 0; i--) {
              const t = i / (N - 1)
              const half = radius * Math.pow(Math.sin(Math.PI * t), 0.7)
              pts.push([p0[0] + dx * t - nx * half, p0[1] + dy * t - ny * half])
            }
            ctx.beginPath()
            pts.forEach((p, i) => (i ? ctx.lineTo(p[0], p[1]) : ctx.moveTo(p[0], p[1])))
            ctx.closePath(); ctx.fill()
          }
        } else {
          ctx.lineCap = 'round'; ctx.lineJoin = 'round'; ctx.lineWidth = st.size
          if (st.points.length === 1) {
            ctx.beginPath(); ctx.arc(st.points[0][0], st.points[0][1], st.size / 2, 0, Math.PI * 2); ctx.fill()
          } else {
            ctx.beginPath()
            st.points.forEach((p, i) => (i ? ctx.lineTo(p[0], p[1]) : ctx.moveTo(p[0], p[1])))
            ctx.stroke()
          }
        }
        ctx.restore()
      }

      const redrawStrokePreview = (stroke) => {
        restoreBaseImage()
        if (!canvasRef.current) return
        drawStrokePreview(canvasRef.current.getContext('2d'), stroke)
      }

      const onPointerDown = (e) => {
        if (e.button !== 0 || busyRef.current || !snap || view !== 'labels') return
        e.preventDefault()
        try { e.currentTarget.setPointerCapture(e.pointerId) } catch { /* 忽略 */ }
        const pt = pointOf(e)
        if (mode === 'rect') {
          dragRef.current = { kind: 'rect', start: pt, end: pt }
          return
        }
        const stroke = {
          id: `s${Date.now()}`,
          tool,
          points: tool === 'leaf' ? [pt, pt] : [pt],
          size: Math.max(1, Math.round(brush)),
        }
        if (tool !== 'erase') stroke.region = paintRegion
        dragRef.current = { kind: 'paint', stroke }
        redrawStrokePreview(stroke)
      }

      const onPointerMove = (e) => {
        const d = dragRef.current
        if (!d) return
        const pt = pointOf(e)
        if (d.kind === 'rect') {
          d.end = pt
          restoreBaseImage()
          const ctx = canvasRef.current?.getContext('2d')
          if (!ctx) return
          const x = Math.min(d.start[0], pt[0]), y = Math.min(d.start[1], pt[1])
          const w = Math.abs(pt[0] - d.start[0]), h = Math.abs(pt[1] - d.start[1])
          ctx.save()
          ctx.strokeStyle = '#FDE047'; ctx.lineWidth = Math.max(1, canvasRef.current.width / 300)
          ctx.setLineDash([6, 4]); ctx.strokeRect(x, y, w, h); ctx.restore()
          return
        }
        const st = d.stroke
        if (st.tool === 'leaf') {
          st.points[1] = pt
        } else {
          const last = st.points[st.points.length - 1]
          if (!last || Math.hypot(pt[0] - last[0], pt[1] - last[1]) >= 1.5) st.points.push(pt)
        }
        redrawStrokePreview(st)
      }

      const onPointerUp = async (e) => {
        const d = dragRef.current
        if (!d) return
        dragRef.current = null
        try { e.currentTarget.releasePointerCapture(e.pointerId) } catch { /* 忽略 */ }
        if (d.kind === 'rect') {
          const x0 = Math.min(d.start[0], d.end[0]), x1 = Math.max(d.start[0], d.end[0])
          const y0 = Math.min(d.start[1], d.end[1]), y1 = Math.max(d.start[1], d.end[1])
          if (x1 - x0 < 4 || y1 - y0 < 4) { restoreBaseImage(); return }
          const t = {
            id: `t${Date.now()}`, name: `手动过渡 ${transitions.length + 1}`, enabled: true, source: 'manual',
            polygons: [[[x0, y0], [x1, y0], [x1, y1], [x0, y1]]],
            dotSize: 1, pitch: Math.max(4, Math.round(Math.min(snap.width, snap.height) / 96)), angle: 45, gradient: 1,
          }
          const next = [...transitions, t]
          setTransitions(next); setSelected(t.id); setDirty(false); setMode('paint')
          const ok = await commit({ transitions: next })
          if (!ok) setTransitions(transitions)
          return
        }
        const st = d.stroke
        if (st.tool === 'leaf' && st.points[0][0] === st.points[1][0] && st.points[0][1] === st.points[1][1]) {
          // 点一下 = 圆形小笔触；后端逻辑与椭圆一致
        }
        const prev = strokes
        const next = [...strokes, st]
        setStrokes(next)
        const ok = await commit({ strokes: next })
        if (!ok) { setStrokes(prev); restoreBaseImage() }
      }

      if (loading || !snap) {
        return h('div', {
          style: { position: 'fixed', inset: 0, zIndex: 1200, background: 'rgba(0,0,0,.72)', display: 'flex', alignItems: 'center', justifyContent: 'center' },
        }, h('div', { style: { ...C.card, padding: 18, minWidth: 280, textAlign: 'center', display: 'flex', flexDirection: 'column', gap: 10 } }, [
          h('div', { key: 't', style: { fontSize: 12 } }, error ? `无法打开图像编辑：${error}` : '正在加载图像编辑状态…'),
          h('button', { key: 'c', type: 'button', style: C.button, onClick: onClose }, '关闭'),
        ]))
      }

      const compactBtn = { ...C.button, padding: '2px 6px', fontSize: 9.5 }
      const toolBtn = (key, label) => h('button', {
        key, type: 'button', disabled: busy,
        'data-pcb-editor-tool': key,
        style: { ...compactBtn, fontWeight: view === 'labels' && tool === key && mode === 'paint' ? 700 : 400, borderColor: view === 'labels' && tool === key && mode === 'paint' ? 'var(--dsw-alias-brand-primary)' : undefined },
        onClick: () => { setTool(key); setMode('paint'); setView('labels') },
      }, label)
      const selectedTr = transitions.find((t) => t.id === selected) ?? null
      const paletteColors = snap.palette?.colors ?? {}
      const paletteDisabled = snap.palette?.enabled ?? {}
      const paletteChoices = (paletteList.length ? paletteList : (snap.palette?.slug ? [snap.palette] : []))
      const currentPalette = paletteChoices.find((p) => p.slug === snap.palette?.slug) ?? snap.palette ?? null
      const wirePath = (g) => {
        const dx = Math.max(16, Math.abs(g.x2 - g.x1) * 0.5)
        const f = (v) => Number(v).toFixed(1)
        return `M ${f(g.x1)} ${f(g.y1)} C ${f(g.x1 + dx)} ${f(g.y1)}, ${f(g.x2 - dx)} ${f(g.y2)}, ${f(g.x2)} ${f(g.y2)}`
      }
      const wires = []
      for (const r of snap.regions ?? []) {
        for (const role of bindings?.[r.id] ?? []) {
          const g = wireGeometry[`${r.id}:${role}`]
          if (g) wires.push({ key: `${r.id}:${role}`, rid: r.id, role, hex: r.hex, ...g })
        }
      }

      const sliderRow = (tr, field, label, min, max, step, fmt) => h('label', {
        key: field, style: { display: 'grid', gridTemplateColumns: '74px 1fr 46px', alignItems: 'center', gap: 6, fontSize: 10 },
      }, [
        h('span', { key: 'l', style: { color: muted } }, label),
        h('input', {
          key: 'i', type: 'range', min, max, step, value: tr[field], disabled: busy,
          'data-pcb-editor-param': `${tr.id}:${field}`,
          onChange: (e) => patchTransition(tr.id, { [field]: Number(e.target.value) }),
        }),
        h('span', { key: 'v', style: { ...C.mono, textAlign: 'right' } }, fmt ? fmt(Number(tr[field])) : String(tr[field])),
      ])

      return h('div', {
        style: { position: 'fixed', inset: 0, zIndex: 1200, background: 'rgba(0,0,0,.76)', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 12 },
        'data-pcb-editor': 'dialog',
      }, [
        h('div', {
          key: 'win',
          style: { width: 'min(1240px, 98vw)', height: '94vh', background: base, color: text, border: `1px solid ${border}`, borderRadius: 12, overflow: 'hidden', display: 'flex', flexDirection: 'column' },
        }, [
          h('div', { key: 'top', style: { display: 'flex', alignItems: 'center', gap: 8, padding: '8px 12px', borderBottom: `1px solid ${border}`, flexShrink: 0 } }, [
            h('span', { key: 't', style: { fontSize: 13, fontWeight: 700 } }, '图像编辑'),
            h('span', { key: 's', style: { ...C.mono, color: muted, fontSize: 9.5 } }, `revision ${snap.revision} · ${snap.width}×${snap.height}`),
            h('span', { key: 'st', style: { flex: 1, fontSize: 10, color: busy ? TONE.warn : (status.startsWith('已') ? TONE.success : muted), whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } }, busy ? '正在重渲…' : (status || '修改会写入 _work/editor，不改生成稿')),
            h('button', { key: 'apply', type: 'button', style: { ...compactBtn, fontWeight: 700, borderColor: dirty ? 'var(--dsw-alias-brand-primary)' : undefined }, disabled: busy || !dirty, onClick: applyTransitionEdits }, dirty ? '应用并重渲' : '已保存'),
            h('button', { key: 'close', type: 'button', style: compactBtn, disabled: busy, onClick: onClose }, '关闭'),
          ]),
          h('div', { key: 'body', style: { flex: 1, minHeight: 0, display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) 370px', gap: 10, padding: 10 } }, [
            h('div', { key: 'left', style: { minWidth: 0, minHeight: 0, display: 'flex', flexDirection: 'column', gap: 8 } }, [
              h('div', { key: 'hintrow', style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' } }, [
                h('div', { key: 'hint', style: { ...C.muted, fontSize: 10, lineHeight: 1.5, flex: '1 1 240px' } },
                  view === 'preview'
                    ? '成品预览（只读）：这是按当前绑定与波点参数重渲后的 00_转换图。切回「色块编辑」继续手绘或框选过渡区。'
                    : mode === 'rect'
                      ? '过渡区框选：在下面的色块图上拖一个矩形（松开即添加），再到右侧调整交接图层与波点参数。'
                      : '在下面的色块图上按住拖动即可改色块。柳叶笔：从起点拖到终点；圆头笔：自由画；橡皮：恢复基线。松开自动保存并重渲。'),
                h('div', { key: 'views', style: { display: 'flex', gap: 4, flex: 'none' } }, [
                  h('button', {
                    key: 'labels', type: 'button', 'data-pcb-editor-view': 'labels', disabled: busy,
                    style: { ...compactBtn, fontWeight: view === 'labels' ? 700 : 400, borderColor: view === 'labels' ? 'var(--dsw-alias-brand-primary)' : undefined },
                    onClick: () => setView('labels'),
                  }, '色块编辑'),
                  h('button', {
                    key: 'preview', type: 'button', 'data-pcb-editor-view': 'preview', disabled: busy,
                    style: { ...compactBtn, fontWeight: view === 'preview' ? 700 : 400, borderColor: view === 'preview' ? 'var(--dsw-alias-brand-primary)' : undefined },
                    onClick: () => { dragRef.current = null; setMode('paint'); setView('preview') },
                  }, '成品预览'),
                ]),
              ]),
              h('div', {
                key: 'stage',
                style: { flex: 1, minHeight: 0, overflow: 'auto', background: 'rgba(0,0,0,.25)', borderRadius: 8, border: `1px solid ${border}`, padding: 8, display: 'flex', alignItems: 'flex-start', justifyContent: 'center' },
              }, [
                h('canvas', {
                  key: 'canvas', ref: canvasRef, width: snap.width, height: snap.height,
                  'data-pcb-editor-canvas': 'true',
                  onPointerDown, onPointerMove, onPointerUp, onPointerCancel: () => { dragRef.current = null; restoreBaseImage() },
                  style: { display: view === 'labels' ? 'block' : 'none', maxWidth: '100%', maxHeight: '72vh', width: 'auto', height: 'auto', cursor: 'crosshair', touchAction: 'none', outline: busy ? `2px dashed ${TONE.warn}` : 'none' },
                }),
                h('img', {
                  key: 'bigPreview', 'data-pcb-editor-bigpreview': 'true',
                  src: fileUrl(snap.preview) + `&v=${snap.revision}&t=${Date.now()}`,
                  alt: '成品预览（大图）',
                  style: { display: view === 'preview' ? 'block' : 'none', maxWidth: '100%', maxHeight: '72vh', width: 'auto', height: 'auto', borderRadius: 6 },
                }),
              ]),
              h('div', { key: 'tools', style: { display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', fontSize: 10 } }, [
                h('span', { key: 'lt', style: { color: muted } }, '工具'),
                toolBtn('leaf', '柳叶笔'), toolBtn('round', '圆头笔'), toolBtn('erase', '橡皮'),
                h('button', { key: 'mode', type: 'button', style: { ...compactBtn, fontWeight: view === 'labels' && mode === 'rect' ? 700 : 400 }, disabled: busy, onClick: () => { setView('labels'); setMode(mode === 'rect' ? 'paint' : 'rect') } }, mode === 'rect' ? '退出框选' : '▭ 矩形过渡区'),
                h('span', { key: 'bl', style: { color: muted } }, '笔宽'),
                h('input', { key: 'br', type: 'range', min: 2, max: Math.max(20, Math.round(Math.min(snap.width, snap.height) * 0.25)), value: brush, onChange: (e) => setBrush(Number(e.target.value)), style: { width: 90 } }),
                h('span', { key: 'bv', style: { ...C.mono } }, `${brush}px`),
                h('button', { key: 'undo', type: 'button', style: compactBtn, disabled: busy || strokes.length === 0, onClick: undoStroke }, '↶ 撤销上一笔'),
              ]),
              h('div', { key: 'mini', style: { display: 'flex', gap: 10, alignItems: 'flex-start' } }, [
                h('div', { key: 'gen', style: { textAlign: 'center' } }, [
                  h('img', { key: 'i', src: fileUrl(snap.fitted) + `&v=${snap.revision}`, alt: '模型生成稿', style: { maxWidth: 160, maxHeight: 84, borderRadius: 5, border: `1px solid ${border}` } }),
                  h('div', { key: 'l', style: { ...C.muted, fontSize: 9 } }, '模型生成稿（不变）'),
                ]),
                h('div', { key: 'prev', style: { textAlign: 'center' } }, [
                  h('img', { key: 'i', src: fileUrl(snap.preview) + `&v=${snap.revision}&t=${Date.now()}`, alt: '当前成品', style: { maxWidth: 160, maxHeight: 84, borderRadius: 5, border: `1px solid ${border}` } }),
                  h('div', { key: 'l', style: { ...C.muted, fontSize: 9 } }, '当前成品预览'),
                ]),
                error ? h('div', { key: 'err', style: { color: TONE.error, fontSize: 10, flex: 1, whiteSpace: 'pre-wrap' } }, error) : null,
              ]),
            ]),
            h('div', { key: 'side', style: { minHeight: 0, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 8, paddingRight: 2 } }, [
              h('div', { key: 'bind', style: { ...C.card, padding: 8 } }, [
                h('div', { key: 'h', style: { fontSize: 12, fontWeight: 700, marginBottom: 4 } }, '1 · 生成色卡 → PCB 色卡'),
                h('div', { key: 'palsel', style: { display: 'flex', alignItems: 'center', gap: 5, marginBottom: 5 } }, [
                  h('span', { key: 'l', style: { ...C.muted, fontSize: 10, flex: 'none' } }, 'PCB 色系'),
                  h('select', {
                    key: 's', value: snap.palette?.slug ?? '', disabled: busy,
                    'data-pcb-editor-palette': 'true',
                    title: '切换到其他 PCB 色号库并按新颜色重渲（不改生成色区、手绘与过渡区参数）',
                    style: { ...C.select, flex: 1, minWidth: 0, padding: '2px 4px', fontSize: 10 },
                    onChange: (e) => { void switchPalette(e.target.value) },
                  }, paletteChoices.map((p) => {
                    const off = Object.values(p.enabled ?? {}).filter((v) => v === false).length
                    return h('option', { key: p.slug, value: p.slug }, `${p.name ?? p.slug}${off ? `（${off} 色停用）` : ''}`)
                  })),
                  h('span', { key: 'cur', style: { ...C.mono, fontSize: 9, color: muted, flex: 'none' } }, currentPalette?.slug ?? ''),
                ]),
                h('div', { key: 'd', style: { ...C.muted, fontSize: 9.5, lineHeight: 1.5, marginBottom: 4 } }, '从生成色卡右侧圆点拖到要绑定的 PCB 色卡：一个生成色可拖出多条连线（一对多），多个生成色也可连到同一个 PCB 色（多对一）。点击连线可断开；点生成色卡可设为当前画笔色区。'),
                h('div', { key: 'graph', ref: graphRef, style: { position: 'relative', marginBottom: 5 } }, [
                  h('div', { key: 'cols', style: { display: 'grid', gridTemplateColumns: 'minmax(0,1fr) 40px minmax(0,1fr)', fontSize: 9.5, color: muted, marginBottom: 4 } }, [
                    h('span', { key: 'l' }, '生成色卡'),
                    h('span', { key: 'g' }),
                    h('span', { key: 'r' }, 'PCB 色卡'),
                  ]),
                  h('div', { key: 'wires', style: { position: 'absolute', inset: 0, zIndex: 1, pointerEvents: 'none' } },
                    h('svg', { key: 'svg', style: { position: 'absolute', inset: 0, width: '100%', height: '100%', overflow: 'visible' } }, [
                      ...wires.flatMap((w) => [
                        h('path', {
                          key: `hit:${w.key}`, d: wirePath(w), fill: 'none', stroke: 'rgba(0,0,0,0)', strokeWidth: 14, strokeLinecap: 'round',
                          style: { pointerEvents: 'stroke', cursor: 'pointer' },
                          'data-pcb-wire': w.key,
                          onClick: () => { void toggleBinding(w.rid, w.role) },
                        }),
                        h('path', {
                          key: `vis:${w.key}`, d: wirePath(w), fill: 'none', stroke: w.hex, strokeWidth: 2.4, strokeLinecap: 'round',
                          opacity: 0.95, style: { pointerEvents: 'none' },
                        }),
                      ]),
                      linking ? h('path', {
                        key: 'linking', d: wirePath({ x1: linking.x1, y1: linking.y1, x2: linking.x, y2: linking.y }),
                        fill: 'none', stroke: regionHex[linking.from] ?? 'var(--dsw-alias-brand-primary)', strokeWidth: 2,
                        strokeDasharray: '4 3', style: { pointerEvents: 'none' },
                      }) : null,
                    ])
                  ),
                  h('div', { key: 'grid', style: { display: 'grid', gridTemplateColumns: 'minmax(0,1fr) 40px minmax(0,1fr)', position: 'relative', zIndex: 2, alignItems: 'start', pointerEvents: 'none' } }, [
                    h('div', { key: 'left', style: { display: 'flex', flexDirection: 'column', gap: 6 } }, (snap.regions ?? []).map((r) => {
                      const active = paintRegion === r.id
                      return h('div', {
                        key: r.id, 'data-pcb-source-node': r.id,
                        style: {
                          position: 'relative', boxSizing: 'border-box', minHeight: 42, padding: '4px 5px', borderRadius: 7,
                          pointerEvents: 'auto',
                          border: `1px solid ${active ? 'var(--dsw-alias-brand-primary)' : border}`,
                          background: active ? 'color-mix(in srgb, var(--dsw-alias-brand-primary) 10%, transparent)' : surface,
                        },
                      }, [
                        h('button', {
                          key: 'pick', type: 'button', title: '设为当前画笔色区', onClick: () => setPaintRegion(r.id),
                          style: { display: 'flex', alignItems: 'center', gap: 4, width: '100%', minWidth: 0, padding: 0, border: 'none', background: 'transparent', color: text, textAlign: 'left', cursor: 'pointer' },
                        }, [
                          h('span', { key: 'sw', style: { width: 14, height: 14, borderRadius: 4, background: r.hex, border: `1px solid ${border}`, flex: 'none' } }),
                          h('span', { key: 'id', style: { ...C.mono, fontWeight: 700, fontSize: 10, flex: 'none' } }, r.id),
                          h('span', { key: 'meta', style: { display: 'flex', flexDirection: 'column', minWidth: 0, lineHeight: 1.2 } }, [
                            h('span', { key: 'hex', style: { ...C.mono, fontSize: 8.5 } }, r.hex),
                            h('span', { key: 'sh', style: { ...C.mono, fontSize: 8.5, color: muted } }, `${(Number(r.share) * 100).toFixed(1)}%${active ? ' · 当前' : ''}`),
                          ]),
                        ]),
                        h('button', {
                          key: 'port', type: 'button', title: '按住拖到右侧 PCB 色卡建立连线', 'data-pcb-port': `from:${r.id}`,
                          onPointerDown: (e) => beginLink(e, r.id), onPointerMove: moveLink, onPointerUp: endLink, onPointerCancel: cancelLink,
                          style: {
                            position: 'absolute', right: -7, top: '50%', transform: 'translateY(-50%)', width: 14, height: 14,
                            padding: 0, boxSizing: 'border-box', borderRadius: '50%', border: `2px solid ${surface}`,
                            background: 'var(--dsw-alias-brand-primary)', cursor: 'grab', touchAction: 'none', zIndex: 4,
                          },
                        }, null),
                      ])
                    })),
                    h('div', { key: 'gap' }),
                    h('div', { key: 'right', style: { display: 'flex', flexDirection: 'column', gap: 6 } }, LAYER_META.map((layer) => {
                      const on = (snap.regions ?? []).filter((r) => (bindings?.[r.id] ?? []).includes(layer.key)).length
                      const hot = linking?.hover === layer.key
                      return h('div', {
                        key: layer.key, 'data-pcb-role-node': layer.key, 'data-pcb-role': layer.key, title: layer.desc,
                        style: {
                          position: 'relative', boxSizing: 'border-box', minHeight: 42, padding: '4px 5px', borderRadius: 7,
                          pointerEvents: 'auto',
                          border: `1px solid ${hot ? 'var(--dsw-alias-brand-primary)' : border}`,
                          background: hot ? 'color-mix(in srgb, var(--dsw-alias-brand-primary) 14%, transparent)' : surface,
                          opacity: paletteDisabled[layer.key] === false ? 0.55 : 1,
                        },
                      }, [
                        h('span', { key: 'sw', style: { width: 14, height: 14, borderRadius: 4, background: paletteColors[layer.key] ?? '#888', border: `1px solid ${border}`, flex: 'none' } }),
                        h('span', { key: 'lbl', style: { display: 'flex', flexDirection: 'column', minWidth: 0, lineHeight: 1.2, flex: 1, gap: 1 } }, [
                          h('span', { key: 'n', style: { fontSize: 10, fontWeight: on > 0 ? 700 : 400 } }, layer.label),
                          h('span', { key: 'meta', style: { ...C.mono, fontSize: 8.5, color: muted } }, `${paletteColors[layer.key] ?? '—'}${on ? ` · 入 ${on}` : ''}`),
                        ]),
                        h('span', {
                          key: 'port', 'data-pcb-port': `to:${layer.key}`,
                          style: {
                            position: 'absolute', left: -7, top: '50%', transform: 'translateY(-50%)', width: 14, height: 14,
                            boxSizing: 'border-box', borderRadius: '50%', border: `2px solid ${surface}`,
                            background: hot ? 'var(--dsw-alias-brand-primary)' : (on ? 'var(--dsw-alias-brand-primary)' : border), zIndex: 4,
                          },
                        }),
                      ])
                    })),
                  ]),
                ]),
                h('div', { key: 'resetRow', style: { display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' } }, [
                  h('button', { key: 'resetb', type: 'button', style: compactBtn, disabled: busy, onClick: resetBindings }, '恢复自动匹配'),
                  h('span', { key: 'wirehint', style: { ...C.muted, fontSize: 9 } }, '拖动连线建立绑定；点连线断开'),
                ]),
              ]),
              h('div', { key: 'tr', style: { ...C.card, padding: 8 } }, [
                h('div', { key: 'h', style: { fontSize: 12, fontWeight: 700, marginBottom: 4 } }, '2 · 波点过渡'),
                h('div', { key: 'd', style: { ...C.muted, fontSize: 9.5, lineHeight: 1.5, marginBottom: 5 } },
                  '每个过渡区可单独设置波点大小、点距、排列角度、渐变率；手动框选的区还可手选交接图层。点由两个交接层的灰度决定：深色为墨点、浅色为底。自动建议只会在边界上挑少量局部斑块，不会把整张图铺满网点。'),
                h('div', { key: 'acts', style: { display: 'flex', gap: 5, flexWrap: 'wrap', marginBottom: 5 } }, [
                  h('button', { key: 'sug', type: 'button', style: compactBtn, disabled: busy, onClick: suggestTransitions, 'data-pcb-editor-suggest': 'true' }, '自动挑局部过渡斑块'),
                  mode === 'rect' ? h('span', { key: 'rh', style: { ...C.muted, fontSize: 9 } }, '正在框选…') : null,
                ]),
                transitions.length === 0 ? h('div', { key: 'none', style: { ...C.muted, fontSize: 9.5 } }, '暂无过渡区：点「自动挑局部过渡斑块」或用「▭ 矩形过渡区」在画面上框一个区域。') : null,
                ...transitions.map((tr) => h('div', { key: tr.id, style: { border: `1px solid ${selected === tr.id ? 'var(--dsw-alias-brand-primary)' : border}`, borderRadius: 6, padding: 4, marginBottom: 4, opacity: tr.enabled ? 1 : 0.6 } }, [
                  h('div', { key: 'head', style: { display: 'flex', alignItems: 'center', gap: 4 } }, [
                    h('input', { key: 'en', type: 'checkbox', checked: tr.enabled !== false, disabled: busy, onChange: () => { void toggleTransition(tr.id) } }),
                    h('button', { key: 'nm', type: 'button', style: { ...compactBtn, flex: 1, textAlign: 'left', border: 'none', background: 'transparent' }, onClick: () => setSelected(tr.id) },
                      `${tr.name}  ${roleLabel(tr.fromRole)}→${roleLabel(tr.toRole)}`),
                    h('button', { key: 'del', type: 'button', style: { ...compactBtn, color: TONE.error }, disabled: busy, onClick: () => { void removeTransition(tr.id) } }, '删'),
                  ]),
                  selected === tr.id ? h('div', { key: 'edit', style: { display: 'flex', flexDirection: 'column', gap: 3, marginTop: 4 } }, [
                    tr.source === 'auto-boundary' && tr.fromRegion && tr.toRegion ? h('div', { key: 'roles', style: { fontSize: 9.5, color: muted, lineHeight: 1.5 } },
                      `交接层跟随生成色区绑定：${roleLabel(tr.fromRole)} → ${roleLabel(tr.toRole)}（${tr.fromRegion} ↔ ${tr.toRegion}）`) : h('div', { key: 'roles', style: { display: 'flex', gap: 4, alignItems: 'center', fontSize: 10 } }, [
                      h('span', { key: 'a', style: { color: muted } }, 'A→B'),
                      h('select', { key: 'from', value: tr.fromRole, disabled: busy, style: { ...C.select, flex: 1, minWidth: 0, padding: '2px 4px', fontSize: 10 },
                        onChange: (e) => { if (e.target.value !== tr.toRole) patchTransition(tr.id, { fromRole: e.target.value }) } },
                        LAYER_META.map((l) => h('option', { key: l.key, value: l.key }, `${l.label}${paletteDisabled[l.key] === false ? '（停用）' : ''}`))),
                      h('span', { key: 'arrow', style: { color: muted } }, '→'),
                      h('select', { key: 'to', value: tr.toRole, disabled: busy, style: { ...C.select, flex: 1, minWidth: 0, padding: '2px 4px', fontSize: 10 },
                        onChange: (e) => { if (e.target.value !== tr.fromRole) patchTransition(tr.id, { toRole: e.target.value }) } },
                        LAYER_META.map((l) => h('option', { key: l.key, value: l.key }, `${l.label}${paletteDisabled[l.key] === false ? '（停用）' : ''}`))),
                    ]),
                    tr.source === 'auto-boundary' && tr.fromRegion && tr.toRegion ? sliderRow(tr, 'band', '过渡带宽', 2, 30, 1, (v) => `${v * 2}px`) : null,
                    sliderRow(tr, 'dotSize', '波点大小', 0.4, 2.2, 0.05, (v) => `${v.toFixed(2)}×`),
                    sliderRow(tr, 'pitch', '点间距', 2, 120, 1, (v) => `${v}px`),
                    sliderRow(tr, 'angle', '排列角度', 0, 180, 1, (v) => `${v}°`),
                    sliderRow(tr, 'gradient', '渐变率', 0.2, 4, 0.1, (v) => `${v.toFixed(1)}×`),
                  ]) : null,
                ])),
              ]),
              snap.warnings?.length ? h('div', { key: 'warn', style: { ...C.warnBox, fontSize: 9.5 } }, snap.warnings.join('；')) : null,
            ]),
          ]),
        ]),
      ])
    }

    // ------------------------------------------------------------------
    // 主面板
    // ------------------------------------------------------------------
    function Panel() {
      // 品牌色前景色只在这里算一次，需要的地方通过 props 往下传（避免多个 hook 各自监听）
      const brandOn = useBrandOnColor()
      const [pane, setPane] = useState('palettes')
      const [health, setHealth] = useState(null)
      const [palettes, setPalettes] = useState(null)
      const [paletteBusy, setPaletteBusy] = useState(false)
      const [versionText, setVersionText] = useState('')
      const [copied, setCopied] = useState('')
      const [alert, setAlert] = useState(null)
      const [jobs, setJobs] = useState([])
      const [selectedJob, setSelectedJob] = useState(null)
      const [logTail, setLogTail] = useState([])
      const [galleryKind, setGalleryKind] = useState('final')
      const [gallery, setGallery] = useState(null)
      const [galleryLoading, setGalleryLoading] = useState(false)
      const [galleryPalette, setGalleryPalette] = useState('all')
      // 成品默认最新在前；按钮可在 newest / oldest 之间切换
      const [gallerySort, setGallerySort] = useState('newest')
      const [workflows, setWorkflows] = useState(null)
      const [workflowId, setWorkflowId] = useState('')
      const [prompt, setPrompt] = useState('')
      const [promptBusy, setPromptBusy] = useState(false)
      const [runBusy, setRunBusy] = useState(false)
      const [runError, setRunError] = useState('')
      // 提示词库（用户自存的多套提示词，全局一库）与预设图库（收藏的原图目录）
      const [promptLib, setPromptLib] = useState(null)
      const [promptLibBusy, setPromptLibBusy] = useState(false)
      const [promptLibOpen, setPromptLibOpen] = useState(false)
      const [presets, setPresets] = useState(null)
      const [lightbox, setLightbox] = useState(null)
      const [editorFor, setEditorFor] = useState(null)
      // 图片取得方式：拖拽高亮 + 隐藏的 file input + 「从图库选」弹层
      const [dragActive, setDragActive] = useState(false)
      const [imagePicker, setImagePicker] = useState({ open: false, loading: false, items: [] })
      const panelRef = useRef(null)
      const fileInputRef = useRef(null)
      const lastPanelPointerDown = useRef(0)
      const [form, setForm] = useState({
        mode: 'batch', input: '', image: '', start: 1, count: 3, palette: 'blue',
        reuse: false, seed: 20261206, maxPixels: null, prompt: '', markTransitions: false,
      })
      const formRef = useRef(form)
      const promptLoaded = useRef(false)
      useEffect(() => { formRef.current = form }, [form])

      const showAlert = useCallback((type, title, detail = '', autoMs = 0) => {
        setAlert({ type, title, detail })
        if (autoMs > 0) setTimeout(() => setAlert((prev) => (prev && prev.title === title ? null : prev)), autoMs)
      }, [])

      const refreshHealth = useCallback(async () => {
        try {
          const value = await api.get('pcb/health')
          api.setToken(value.token)
          setHealth(value)
          setForm((prev) => (prev.input ? prev : { ...prev, input: value.config?.inputDir ?? '' }))
        } catch (error) {
          setHealth({ error: error.message })
        }
      }, [])

      const refreshPalettes = useCallback(async () => {
        try {
          setPalettes(await api.get('pcb/palettes'))
        } catch (error) {
          showAlert('error', '读取色号库失败', error.message)
        }
      }, [showAlert])

      const refreshJobs = useCallback(async () => {
        try {
          const value = await api.get('pcb/jobs')
          const list = value.jobs ?? []
          setJobs(list)
          setSelectedJob((prev) => {
            const current = prev ? list.find((j) => j.id === prev.id) : null
            const running = list.find((j) => ['running', 'queued', 'cancel_requested'].includes(j.status))
            return current ?? running ?? list[0] ?? null
          })
        } catch { /* 轮询失败不打扰 */ }
      }, [])

      const refreshPromptLib = useCallback(async () => {
        setPromptLibBusy(true)
        try {
          const value = await api.get('pcb/prompts')
          setPromptLib({ revision: value.revision, prompts: value.prompts ?? [] })
        } catch (error) {
          showAlert('error', '读取提示词库失败', error.message)
        } finally {
          setPromptLibBusy(false)
        }
      }, [showAlert])

      const refreshPresets = useCallback(async () => {
        try {
          const value = await api.get('pcb/presets')
          setPresets({ revision: value.revision, presets: value.presets ?? [] })
        } catch (error) {
          showAlert('error', '读取预设图库失败', error.message)
        }
      }, [showAlert])

      // 在资源管理器中打开目录 / 显示文件（后端对文件只做「选中」，绝不执行）
      const openLocation = useCallback(async (path, select) => {
        const target = String(path ?? '').trim()
        if (target === '') {
          showAlert('warning', '路径为空', '先选择或填写一个目录 / 图片路径。')
          return
        }
        try {
          await api.post('pcb/open', { path: target, select: select === true })
          showAlert('success', select === true ? '已在资源管理器中显示' : '已打开文件夹', target, 2000)
        } catch (error) {
          showAlert('error', '打开失败', error.message)
        }
      }, [showAlert])

      // ------------------------------------------------------------------
      // 图片来源：拖入 / 粘贴 / 选文件 / 从图库选
      // ------------------------------------------------------------------
      /**
       * 统一入口。Desktop 下 pathFor(file) 直接给真实路径（零副本，Python 读的就是原图）；
       * 拿不到路径时（浏览器形态、剪贴板截图）才把字节传到 /pcb/import 落一份再按路径生成。
       */
      const acceptImage = useCallback(async (file) => {
        if (!file) return
        if (!isImageFile(file)) {
          showAlert('warning', '不是图片文件', file.name || String(file.type || ''))
          return
        }
        const nativePath = hostPathFor(file)
        if (nativePath) {
          setForm((prev) => ({ ...prev, mode: 'one', image: nativePath }))
          setPane('params')
          showAlert('success', '已选图片', nativePath, 3000)
          return
        }
        try {
          const value = await api.upload('pcb/import', file)
          setForm((prev) => ({ ...prev, mode: 'one', image: value.path }))
          setPane('params')
          showAlert('success', '已导入图片', `已复制到 ${value.path}`, 5000)
        } catch (error) {
          showAlert('error', '导入图片失败', error.message)
        }
      }, [showAlert])

      const chooseImageFile = useCallback(() => {
        fileInputRef.current?.click()
      }, [])

      const refreshImagePicker = useCallback(async () => {
        setImagePicker((prev) => ({ ...prev, open: true, loading: true }))
        try {
          const value = await api.get('pcb/gallery?kind=source')
          setImagePicker({ open: true, loading: false, items: value?.items ?? [] })
        } catch (error) {
          setImagePicker((prev) => ({ ...prev, loading: false }))
          showAlert('error', '读取图库失败', error.message)
        }
      }, [showAlert])

      const openImagePicker = useCallback(() => {
        void refreshImagePicker()
      }, [refreshImagePicker])

      // 粘贴：只在「焦点在面板内」或「最近 30 秒点过面板」时接管，
      // 免得抢走聊天输入框里粘贴图片的默认行为。纯文本粘贴（没有文件）一律放行给输入框。
      useEffect(() => {
        const onPointerDown = (event) => {
          if (panelRef.current?.contains(event.target)) lastPanelPointerDown.current = Date.now()
        }
        const onPaste = (event) => {
          const file = imageFileFrom(event.clipboardData)
          if (!file) return
          const withinPanel = Boolean(panelRef.current?.contains(event.target))
          const recent = Date.now() - lastPanelPointerDown.current < 30000
          if (!withinPanel && !recent) return
          event.preventDefault()
          void acceptImage(file)
        }
        document.addEventListener('pointerdown', onPointerDown, true)
        document.addEventListener('paste', onPaste)
        return () => {
          document.removeEventListener('pointerdown', onPointerDown, true)
          document.removeEventListener('paste', onPaste)
        }
      }, [acceptImage])

      // 预设图库整体提交（只回传服务端认的三个字段，exists 由服务端重新探测）
      const writePresets = useCallback(async (nextList, successTitle, successDetail = '') => {
        try {
          const next = await api.put('pcb/presets', {
            presets: nextList,
            expectedRevision: presets?.revision ?? 0,
          })
          setPresets({ revision: next.revision, presets: next.presets ?? [] })
          if (successTitle) showAlert('success', successTitle, successDetail, 2600)
          return true
        } catch (error) {
          if (error.code === 'revision_conflict') {
            showAlert('error', '保存冲突（409）', '预设图库在别处被改过，已重新加载，请再试一次。')
            await refreshPresets()
          } else {
            showAlert('error', '预设保存失败', error.message)
          }
          return false
        }
      }, [presets, refreshPresets, showAlert])

      const savePreset = useCallback(async (path) => {
        const target = String(path ?? '').trim()
        if (target === '') {
          showAlert('warning', '原图目录为空', '先在「原图目录」里填一个路径，再存为预设。')
          return
        }
        const list = presets?.presets ?? []
        const normalized = (value) => String(value ?? '').replace(/[\\/]+$/, '').toLowerCase()
        if (list.some((p) => normalized(p.path) === normalized(target))) {
          showAlert('warning', '该目录已在预设里', target, 2500)
          return
        }
        const defaultName = target.split(/[\\/]/).filter(Boolean).pop() ?? target
        // 不用 window.prompt（Electron 渲染进程里 prompt() 不弹窗、直接返回 null）：
        // 名称直接取目录名，重名时加序号，chip 的 tooltip 里有完整路径可以区分。
        let name = [...String(defaultName).trim()].slice(0, 60).join('') || '未命名图库'
        if (list.some((p) => p.name === name)) {
          let n = 2
          while (list.some((p) => p.name === `${name} (${n})`)) n += 1
          name = `${name} (${n})`
        }
        await writePresets(
          [...list.map((p) => ({ id: p.id, name: p.name, path: p.path })), { name, path: target }],
          `已收藏预设「${name}」`,
          target,
        )
      }, [presets, writePresets, showAlert])

      const deletePreset = useCallback(async (id) => {
        const list = presets?.presets ?? []
        const target = list.find((p) => p.id === id)
        if (!target) return
        await writePresets(
          list.filter((p) => p.id !== id).map((p) => ({ id: p.id, name: p.name, path: p.path })),
          `已删除预设「${target.name}」`,
        )
      }, [presets, writePresets])

      // 提示词库整体提交（新增 / 改名 / 删除都走它，和 /pcb/palettes 同一模式）
      const writePromptLib = useCallback(async (nextList, successTitle) => {
        try {
          const next = await api.put('pcb/prompts', {
            prompts: nextList,
            expectedRevision: promptLib?.revision ?? 0,
          })
          setPromptLib({ revision: next.revision, prompts: next.prompts ?? [] })
          if (successTitle) showAlert('success', successTitle, '', 2600)
          return true
        } catch (error) {
          if (error.code === 'revision_conflict') {
            showAlert('error', '保存冲突（409）', '提示词库在别处被改过，已重新加载，请再试一次。')
            await refreshPromptLib()
          } else {
            showAlert('error', '提示词库保存失败', error.message)
          }
          return false
        }
      }, [promptLib, refreshPromptLib, showAlert])

      /** 新增（id 省略）或覆盖（给 id）一条提示词。 */
      const savePromptEntry = useCallback(async ({ id, name, palette, text: body } = {}) => {
        const list = promptLib?.prompts ?? []
        const entryName = [...String(name ?? '').trim()].slice(0, 80).join('')
        const content = String(body ?? '')
        if (entryName === '') {
          showAlert('warning', '名称不能为空', '先给这条提示词起个名字。')
          return false
        }
        if (content.trim() === '') {
          showAlert('warning', '提示词内容为空', '当前没有可保存的内容：先在「提示词配置」文本框里写或改一段提示词。')
          return false
        }
        if ([...content].length > 20000) {
          showAlert('warning', '提示词过长', '单条提示词最多 20000 个字符（后端校验）。')
          return false
        }
        const existing = id ? list.find((p) => p.id === id) : null
        if (existing && String(existing.text ?? '') === content) {
          showAlert('info', '内容没有变化', `「${existing.name}」和文本框里的提示词完全一致，无需覆盖。`)
          return false
        }
        const next = existing
          ? list.map((p) => (p.id === existing.id
              ? { ...p, name: entryName, palette: String(palette ?? ''), text: content }
              : p))
          : [...list, {
              id: `p-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 5)}`,
              name: entryName,
              palette: String(palette ?? ''),
              text: content,
            }]
        return writePromptLib(next, existing ? `已覆盖提示词「${entryName}」` : `已新增提示词「${entryName}」`)
      }, [promptLib, writePromptLib, showAlert])

      const deletePromptEntry = useCallback(async (id) => {
        const list = promptLib?.prompts ?? []
        const target = list.find((p) => p.id === id)
        if (!target) return
        await writePromptLib(list.filter((p) => p.id !== id), `已删除提示词「${target.name}」`)
      }, [promptLib, writePromptLib])

      const applyPrompt = useCallback((value) => {
        setForm((prev) => ({ ...prev, prompt: String(value ?? '') }))
      }, [])

      useEffect(() => {
        void refreshHealth(); void refreshPalettes(); void refreshJobs()
        const timer = setInterval(() => { void refreshHealth(); void refreshJobs() }, 5000)
        return () => clearInterval(timer)
      }, [refreshHealth, refreshPalettes, refreshJobs])

      // 选中任务详情轮询
      useEffect(() => {
        if (!selectedJob?.id) { setLogTail([]); return }
        let alive = true
        const load = async () => {
          try {
            const value = await api.get(`pcb/jobs/${selectedJob.id}`)
            if (!alive) return
            setLogTail(value.logTail ?? [])
            setSelectedJob(value)
          } catch { /* 忽略 */ }
        }
        void load()
        const timer = setInterval(load, 1500)
        return () => { alive = false; clearInterval(timer) }
      }, [selectedJob?.id])

      // 默认提示词是「自由五色」，与色号库无关：首次进入时取一次，切色号库
      // 不再重新取默认值，也不清空用户已经编辑过的提示词。
      const loadPrompt = useCallback(async (slug, options) => {
        const force = options?.force === true
        if (!force && promptLoaded.current) return
        setPromptBusy(true)
        try {
          const value = await api.get(`pcb/prompt?palette=${slug}`)
          promptLoaded.current = true
          setPrompt(value.prompt ?? '')
          if (force) setForm((prev) => (prev.prompt === '' ? prev : { ...prev, prompt: '' }))
        } catch (error) {
          promptLoaded.current = false
          showAlert('error', '读取提示词失败', error.message)
        } finally {
          setPromptBusy(false)
        }
      }, [showAlert])

      useEffect(() => { void loadPrompt(formRef.current.palette) }, [loadPrompt])

      // 提示词库 / 预设图库：首次进「生成参数」才拉（和 workflows 同一套懒加载）
      useEffect(() => {
        if (pane !== 'params' || promptLib) return
        void refreshPromptLib()
      }, [pane, promptLib, refreshPromptLib])

      useEffect(() => {
        if (pane !== 'params' || presets) return
        void refreshPresets()
      }, [pane, presets, refreshPresets])

      // 工作流
      useEffect(() => {
        if (pane !== 'params' || workflows) return
        void api.get('pcb/workflows').then((value) => {
          setWorkflows(value)
          setWorkflowId(value.workflows?.[0]?.id ?? '')
        }).catch(() => {})
      }, [pane, workflows])

      // 图库
      useEffect(() => {
        if (pane !== 'gallery') return
        setGalleryLoading(true)
        void api.get(`pcb/gallery?kind=${galleryKind}`).then(setGallery).catch(() => setGallery(null)).finally(() => setGalleryLoading(false))
      }, [pane, galleryKind])

      const changeColor = useCallback(async (slug, field, value) => {
        if (!palettes) return
        setPaletteBusy(true)
        try {
          const next = await api.put('pcb/palettes', { slug, field, value, expectedRevision: palettes.revision })
          setPalettes(next)
          const time = new Date().toLocaleTimeString('zh-CN', { hour12: false })
          setVersionText(`已保存 ${value} · ${time}`)
          showAlert('success', '色号已保存', `${slug}.${field} = ${value}`, 2500)
        } catch (error) {
          if (error.code === 'revision_conflict') {
            showAlert('error', '保存冲突（409）', '色号库在别处被改过，已重新加载，请再改一次。')
            await refreshPalettes()
          } else {
            showAlert('error', '保存失败', error.message)
          }
        } finally {
          setPaletteBusy(false)
        }
      }, [palettes, refreshPalettes, showAlert])

      // 色号勾选框：默认全选；取消后新生成 / 重渲的成品不再绘制该颜色。
      const toggleColorEnabled = useCallback(async (slug, field, enabled) => {
        if (!palettes) return
        const target = palettes.palettes.find((p) => p.slug === slug)
        if (!target) return
        const layer = LAYER_META.find((l) => l.key === field)
        const label = layer ? layer.label : field
        const nextMap = { ...(target.enabled || {}), [field]: Boolean(enabled) }
        if (!LAYER_META.some((l) => nextMap[l.key] !== false)) {
          showAlert('warning', '至少要保留一种颜色', '五个色号全部取消勾选后将无法生成成品。')
          return
        }
        setPaletteBusy(true)
        try {
          const next = await api.put('pcb/palettes', {
            slug, field, enabled: Boolean(enabled), expectedRevision: palettes.revision,
          })
          setPalettes(next)
          const time = new Date().toLocaleTimeString('zh-CN', { hour12: false })
          setVersionText(`${enabled ? '已启用' : '已取消'}「${label}」 · ${time}`)
          showAlert(enabled ? 'success' : 'info',
            enabled ? `已启用「${label}」` : `已取消「${label}」`,
            enabled
              ? `${target.name} · 之后的成品图会重新使用这个颜色。`
              : `${target.name} · 之后的成品图不再显示这个颜色，原色区会露出下层颜色。`,
            3000)
        } catch (error) {
          if (error.code === 'revision_conflict') {
            showAlert('error', '保存冲突（409）', '色号库在别处被改过，已重新加载，请再改一次。')
            await refreshPalettes()
          } else {
            showAlert('error', '保存失败', error.message)
          }
        } finally {
          setPaletteBusy(false)
        }
      }, [palettes, refreshPalettes, showAlert])

      /**
       * 新增自拟色系。名称由 PalettePane 的内联输入框传进来 ——
       * 这里刻意不用 window.prompt：Electron 渲染进程里 prompt() 不弹窗、直接返回 null，
       * 点了会静默无反应（2026-12-09 实测用户报「提示词管理无法写入」就是这个）。
       */
      const addPalette = useCallback(async (rawName) => {
        if (!palettes) return false
        const name = [...String(rawName ?? '').trim()].slice(0, 60).join('')
        if (name === '') {
          showAlert('warning', '色系名称不能为空', '先在内联输入框里填个名字。')
          return false
        }
        const base = palettes.palettes[0]
        const slug = `custom-${Date.now().toString(36)}`
        const allEnabled = LAYER_META.reduce((acc, layer) => { acc[layer.key] = true; return acc }, {})
        try {
          const next = await api.put('pcb/palettes', {
            palettes: [...palettes.palettes, { ...base, slug, name, source: 'custom', description: '自拟色系', enabled: allEnabled }],
            expectedRevision: palettes.revision,
          })
          setPalettes(next)
          showAlert('success', `已新增自拟色系「${name}」`, '', 3000)
          return true
        } catch (error) {
          showAlert('error', '新增失败', error.message)
          return false
        }
      }, [palettes, showAlert])

      const deletePalette = useCallback(async (slug) => {
        if (!palettes) return
        const target = palettes.palettes.find((p) => p.slug === slug)
        if (!target || target.source === 'card') {
          showAlert('warning', '实物取样色卡受保护', '内置的 5 套取样色卡不可删除。')
          return
        }
        try {
          const next = await api.put('pcb/palettes', {
            palettes: palettes.palettes.filter((p) => p.slug !== slug),
            expectedRevision: palettes.revision,
          })
          setPalettes(next)
          showAlert('success', `已删除「${target.name}」`, '', 3000)
        } catch (error) {
          showAlert('error', '删除失败', error.message)
        }
      }, [palettes, showAlert])

      const copyText = useCallback((text, key) => {
        navigator.clipboard?.writeText(text)
        setCopied(key)
        setTimeout(() => setCopied(''), 1500)
      }, [])

      // 启动任务。可选 overrides 覆盖表单字段（预设图库的 ▶ 用它「用该目录立即开跑」）。
      // 防御：如果被直接塞进 onClick，React 会传事件对象进来，这里只认纯对象。
      const run = useCallback(async (rawOverrides) => {
        const overrides = rawOverrides && typeof rawOverrides === 'object'
          && !Array.isArray(rawOverrides) && typeof rawOverrides.nativeEvent === 'undefined'
          ? rawOverrides
          : null
        setRunBusy(true)
        setRunError('')
        try {
          const payload = { ...form, ...(overrides ?? {}) }
          if (!payload.prompt || String(payload.prompt).trim() === '') delete payload.prompt
          if (payload.markTransitions) {
            const basePrompt = String(payload.prompt || prompt || '').trim()
            payload.prompt = `${basePrompt}${TRANSITION_PROMPT_APPEND}`.trim()
          }
          delete payload.markTransitions
          const value = await api.post('pcb/run', payload)
          showAlert('success', `任务已启动 #${value.jobId}`, value.reused ? '命中已有任务（幂等）' : '', 3500)
          setSelectedJob({ id: value.jobId, status: value.status, outDir: value.outDir, stats: value.stats, items: value.items })
          setPane('runs')
          await refreshJobs()
        } catch (error) {
          setRunError(error.message)
          showAlert('error', '启动失败', error.message)
        } finally {
          setRunBusy(false)
        }
      }, [form, prompt, refreshJobs, showAlert])

      // 删除任务记录：默认只删记录，purge = true 连 outputDir/<任务 ID> 一起删
      const deleteJob = useCallback(async (jobId, purge) => {
        try {
          await api.del(`pcb/jobs/${encodeURIComponent(jobId)}${purge ? '?purge=1' : ''}`)
          showAlert('success', `已删除任务 #${jobId}`, purge ? '任务记录与产物目录都已删除' : '只删了任务记录，产物目录保留', 3000)
          if (selectedJob?.id === jobId) { setSelectedJob(null); setLogTail([]) }
          await refreshJobs()
        } catch (error) {
          showAlert('error', '删除失败', error.message)
        }
      }, [refreshJobs, selectedJob?.id, showAlert])

      const cancelJob = useCallback(async (jobId) => {
        try {
          await api.post(`pcb/jobs/${jobId}/cancel`)
          showAlert('warning', `任务 #${jobId} 已取消`, '已保留已完成的输出。', 3000)
          await refreshJobs()
        } catch (error) {
          showAlert('error', '取消失败', error.message)
        }
      }, [refreshJobs, showAlert])

      // 五色 → 板层手动调整：只重渲（Python remap），不重新生图。
      const remapItem = useCallback(async (outDir, mapping) => {
        try {
          const value = await api.post('pcb/remap', { outDir, mapping })
          const patch = {
            color_regions: value.color_regions,
            coverage: value.coverage,
            fragments: value.fragments,
            fragment_notice: value.fragment_notice,
          }
          const applyPatch = (job) => ({
            ...job,
            items: (job.items ?? []).map((it) => (it.outDir === outDir ? { ...it, ...patch } : it)),
          })
          setSelectedJob((prev) => (prev ? applyPatch(prev) : prev))
          setJobs((prev) => prev.map(applyPatch))
          showAlert('success', '五色映射已更新', '已按新映射重渲成品；不需要重新生图。', 3000)
          return true
        } catch (error) {
          showAlert('error', '调整五色映射失败', error.message)
          return false
        }
      }, [showAlert])

      const activeJob = jobs.find((j) => ['running', 'queued', 'cancel_requested'].includes(j.status)) ?? jobs[0] ?? null
      const comfy = health?.comfy
      const promptState = form.prompt && form.prompt.trim() !== '' ? '状态：已自定义' : '状态：使用默认值'

      return h('div', {
        ref: panelRef,
        // 稳定的测试/调试锚点（拖拽投放目标就是它）
        'data-pcb-panel': 'root',
        // position:relative 供拖拽遮罩绝对定位；整个面板都是图片投放目标
        style: { ...C.page, position: 'relative' },
        onDragOver: (event) => {
          const types = Array.from(event.dataTransfer?.types ?? [])
          if (!types.includes('Files')) return
          event.preventDefault()
          event.dataTransfer.dropEffect = 'copy'
          if (!dragActive) setDragActive(true)
        },
        onDragLeave: (event) => {
          if (event.currentTarget.contains(event.relatedTarget)) return
          setDragActive(false)
        },
        onDrop: (event) => {
          event.preventDefault()
          setDragActive(false)
          const file = imageFileFrom(event.dataTransfer)
          if (file) void acceptImage(file)
        },
      }, [
        // 隐藏的原生文件对话框入口：点「选择图片…」时由 chooseImageFile 触发
        h('input', {
          key: 'file-input',
          type: 'file',
          accept: 'image/*',
          'data-pcb-file-input': 'image',
          ref: fileInputRef,
          style: { display: 'none' },
          onChange: (event) => {
            const file = event.target.files?.[0]
            event.target.value = ''
            if (file) void acceptImage(file)
          },
        }),
        h('div', { key: 'header', style: C.header }, [
          h('div', { key: 'brand', style: C.brandRow }, [
            h('div', { key: 'ic', style: C.brandIcon }, h(Icon, { name: 'cpu', size: 17 })),
            h('div', { key: 'tt', style: { flex: 1, minWidth: 0 } }, [
              h('div', { key: 'a', style: { display: 'flex', alignItems: 'center', gap: 6 } }, [
                h('span', { key: 'n', style: C.brandTitle }, TITLE),
                h('span', { key: 'b', style: { ...C.badgeTone('success'), fontSize: 9 } }, 'DSH 插件'),
              ]),
              h('div', { key: 'd', style: { ...C.muted, fontSize: 9.5 } }, '光绘分层与工艺色卡工作台'),
            ]),
            h('button', { key: 'r', type: 'button', style: C.iconBtn, title: '刷新', onClick: () => { void refreshHealth(); void refreshPalettes(); void refreshJobs() } }, h(Icon, { name: 'refresh', size: 12 })),
          ]),
          h(TopTask, {
            key: 'task', job: activeJob, counts: true,
            onCancel: () => activeJob && cancelJob(activeJob.id),
            onGoto: () => setPane('runs'),
          }),
          alert ? h(Banner, { key: 'banner', alert, onClose: () => setAlert(null) }) : null,
        ]),
        h('div', { key: 'tabs', style: C.tabs }, NAV.map((item) => {
          const badge = item.id === 'runs'
            ? (jobs.some((j) => j.status === 'running') ? '运行中' : String(jobs.length))
            : item.id === 'palettes' ? String(palettes?.palettes.length ?? 0)
            : item.id === 'gallery' ? '' : ''
          return h('button', {
            key: item.id, type: 'button',
            style: { ...C.tab, ...(pane === item.id ? C.tabActive : {}) },
            onClick: () => setPane(item.id),
          }, [
            h(Icon, { key: 'i', name: item.icon, size: 12 }),
            h('span', { key: 'l' }, item.label),
            badge ? h('span', {
              key: 'b',
              style: {
                fontSize: 8.5, padding: '0 4px', borderRadius: 999, fontFamily: 'monospace',
                background: badge === '运行中' ? TONE.brand : 'var(--dsw-alias-interactive-bg-hover)',
                color: badge === '运行中' ? brandOn : faint,
              },
            }, badge) : null,
          ])
        })),
        pane === 'palettes' ? h(PalettePane, {
          key: 'p', snapshot: palettes, onColorChange: changeColor, onEnabledChange: toggleColorEnabled, onDelete: deletePalette,
          onCopy: copyText, copied, onAdd: addPalette, versionText, busy: paletteBusy,
        }) : null,
        pane === 'params' ? h(ParamsPane, {
          key: 'g', form, setForm, palettes, prompt, promptBusy, promptState,
          onResetPrompt: () => {
            setForm((prev) => ({ ...prev, prompt: '' }))
            void loadPrompt(form.palette, { force: true })
          },
          onRun: run, runBusy, runError, activeJob,
          workflows, workflowId, setWorkflowId,
          brandOn,
          onOpenComfy: () => window.open('http://127.0.0.1:8188', '_blank', 'noopener'),
          promptLib, promptLibBusy, promptLibOpen, setPromptLibOpen,
          onPromptLibSave: savePromptEntry,
          onPromptLibDelete: deletePromptEntry,
          onPromptLibApply: applyPrompt,
          presets,
          onOpenDir: (path) => openLocation(path, false),
          onSavePreset: savePreset,
          onDeletePreset: deletePreset,
          onRunWith: run,
          onChooseImage: chooseImageFile,
          onOpenImagePicker: openImagePicker,
        }) : null,
        pane === 'gallery' ? h(GalleryPane, {
          key: 'ga', kind: galleryKind, setKind: setGalleryKind, gallery,
          palettes, jobs, paletteFilter: galleryPalette, setPaletteFilter: setGalleryPalette, loading: galleryLoading,
          sortOrder: gallerySort, setSortOrder: setGallerySort,
          onOpen: (payload) => setLightbox(payload),
          onOpenLocation: openLocation,
        }) : null,
        pane === 'runs' ? h(RunsPane, {
          key: 'r', jobs, selected: selectedJob, logTail, onSelect: (id) => {
            const job = jobs.find((j) => j.id === id) ?? null
            setSelectedJob(job)
          },
          onCancel: cancelJob, onRefresh: refreshJobs,
          onNew: () => setPane('params'),
          onDelete: deleteJob,
          onRemap: remapItem,
          onEdit: setEditorFor,
        }) : null,
        h('div', { key: 'foot', style: C.footer }, [
          h('span', { key: 'comfy', style: { display: 'inline-flex', alignItems: 'center', gap: 4 } }, [
            h('span', { key: 'd', style: C.dot(comfy?.online ? 'success' : 'error') }),
            `ComfyUI ${comfy?.online ? '在线' : '离线'}`,
          ]),
          h('span', { key: 'py', style: { display: 'inline-flex', alignItems: 'center', gap: 4 } }, [
            h('span', { key: 'd', style: C.dot(health?.error ? 'error' : 'success') }),
            'Python',
          ]),
          h('span', { key: 'cfg', style: { ...C.mono, flex: 1, textAlign: 'right' } }, health?.config?.inputDir ?? ''),
        ]),
        dragActive ? h('div', { key: 'drop', style: C.dropOverlay }, [
          h(Icon, { key: 'i', name: 'images', size: 26 }),
          h('div', { key: 't' }, '松开鼠标，导入这张图片'),
          h('div', {
            key: 's', style: { fontSize: 10, fontWeight: 400, opacity: 0.85 },
          }, hasHostPathBridge() ? '直接用原文件路径，不复制' : '会复制一份到插件目录再生成'),
        ]) : null,
        h(ImagePickerModal, {
          key: 'image-picker',
          open: imagePicker.open,
          items: imagePicker.items,
          loading: imagePicker.loading,
          onClose: () => setImagePicker((prev) => ({ ...prev, open: false })),
          onRefresh: () => { void refreshImagePicker() },
          onPick: (path) => {
            setForm((prev) => ({ ...prev, mode: 'one', image: path }))
            setImagePicker((prev) => ({ ...prev, open: false }))
            showAlert('success', '已选图片', path, 2500)
          },
        }),
        editorFor ? h(ImageEditor, {
          key: 'editor', outDir: editorFor, onClose: () => setEditorFor(null), onSaved: refreshJobs,
        }) : null,
        lightbox ? h('div', {
          key: 'lb', style: C.lightbox,
          onClick: () => setLightbox(null),
        }, [
          h('img', {
            key: 'img', src: fileUrl(lightbox.files[lightbox.index]?.path ?? lightbox.files[0].path),
            style: C.lightboxImg, alt: lightbox.title,
          }),
          h('div', { key: 'cap', style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', justifyContent: 'center' } }, [
            h('span', { key: 't', style: { color: '#fff', fontSize: 12, fontFamily: 'monospace' } }, lightbox.title),
            h('span', { key: 'i', style: { color: 'rgba(255,255,255,.7)', fontSize: 11 } }, `${lightbox.index + 1}/${lightbox.files.length}`),
            ...lightbox.files.map((file, idx) => h('button', {
              key: file.path, type: 'button',
              style: { border: '1px solid rgba(255,255,255,.35)', background: 'transparent', color: '#fff', borderRadius: 5, padding: '2px 6px', fontSize: 10, cursor: 'pointer', opacity: idx === lightbox.index ? 1 : 0.55 },
              onClick: (e) => { e.stopPropagation(); setLightbox({ ...lightbox, index: idx }) },
            }, file.name.replace(/^\d+_/, '').replace(/\.png$/, ''))),
            h('button', {
              key: 'open', type: 'button',
              style: {
                border: '1px solid rgba(255,255,255,.35)', background: 'rgba(0,0,0,.35)', color: '#fff',
                borderRadius: 5, padding: '2px 6px', fontSize: 10, cursor: 'pointer',
                display: 'inline-flex', alignItems: 'center', gap: 3,
              },
              title: '在资源管理器中显示这个文件',
              onClick: (e) => {
                e.stopPropagation()
                const current = lightbox.files[lightbox.index] ?? lightbox.files[0]
                if (current) void openLocation(current.path, true)
              },
            }, [h(Icon, { key: 'i', name: 'folder', size: 10 }), '在资源管理器中显示']),
          ]),
        ]) : null,
      ])
    }

    return {
      // 只强依赖 slots；右侧栏服务就绪后再注册
      inject: ['slots'],
      apply(ctx) {
        try {
          void fetch(new URL('pcb/probe', document.baseURI).toString()).catch(() => {})
        } catch { /* 自检失败不影响功能 */ }
        ctx.inject(['sidebarRight', 'sidebarRightTabs'], (scope) => {
          scope.effect(() => scope.sidebarRightTabs.register({
            id: ID,
            kind: KIND,
            priority: 'extension',
            title: () => TITLE,
            guide: [{
              id: 'pcb-paint',
              order: 10,
              title: () => TITLE,
              description: () => '色号库 · 批量转绘 · 作品图库',
            }],
          }), 'pcb-paint: tab type')

          scope.effect(() => scope.slots.inject('sidebar.right.pane.tab', () => scope.slots.register({
            name: 'sidebar.right.pane.tab',
            key: ID,
            inject: () => ({}),
          }, Panel)), 'pcb-paint: tab body')
        })
      },
    }
  },
})
