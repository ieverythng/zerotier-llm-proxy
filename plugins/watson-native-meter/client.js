window.__ModuleLoader__.load({
  id: '@local/watson-native-meter',
  factory(require) {
    const {createElement: h, useState} = require('react')
    const ns = 'watsonNativeMeter'
    const locales = {
      en: {native:'Watson native', unit:'tok/s', cache:'KV', wall:'Watson end-to-end', prompt:'prompt', reused:'reused', out:'generated',
        hint:'Last Unbound step. Native excludes prefill. Step time includes retries. DSH times buffered delivery, which can exaggerate speed. Click to cycle through readings.'},
      es: {native:'Watson nativo', unit:'tok/s', cache:'KV', wall:'Watson efectivo', prompt:'entrada', reused:'reutilizados', out:'generados',
        hint:'Último paso de Unbound. La tasa nativa excluye la precarga. El paso incluye reintentos. DSH mide la entrega en bloque y puede exagerar la velocidad. Pulsa para cambiar.'},
      zh: {native:'Watson 原生', unit:'词元/秒', cache:'KV', wall:'Watson 端到端', prompt:'输入', reused:'复用', out:'生成',
        hint:'上一次完成的 Unbound 步骤。原生速度不含预填充；DSH 默认速度衡量缓冲后的交付。点击切换。'},
    }
    function Meter({useProjection, t}) {
      const s = useProjection('watsonNativeMeter')
      const [view, setView] = useState(0)
      if (!s?.prompt || s.wallMs <= 0) return null
      const speed = s.generated > 1 && s.decodeUs > 0
        ? ((s.generated - 1) * 1e6 / s.decodeUs).toFixed(1) : '—'
      const ratio = 100 * s.cached / s.prompt
      const percent = s.cached && ratio < 0.1 ? '<0.1' : s.cached < s.prompt && ratio > 99.9 ? '>99.9' : ratio.toFixed(1)
      const main = `${t('native')} ${speed} ${t('unit')} · ${percent}% ${t('cache')}`
      const wall = `${t('wall')} ${(s.generated * 1000 / s.wallMs).toFixed(1)} ${t('unit')}`
      const counts = `${s.cached} ${t('reused')} / ${s.prompt} ${t('prompt')} · ${s.generated} ${t('out')}`
      const pages = [main, wall, counts]
      const label = [...pages, t('hint')].join('\n')
      return h('button', {type:'button', title:label, 'aria-label':`${pages[view]}. ${t('hint')}`,
        onClick:() => setView(v => (v + 1) % pages.length), style:{color:'inherit', background:'transparent', font:'inherit',
          fontVariantNumeric:'tabular-nums', border:0, padding:'0 0.2em', maxWidth:'100%', overflow:'hidden',
          textOverflow:'ellipsis', whiteSpace:'nowrap', cursor:'pointer'}}, pages[view])
    }
    return {inject:['slots','locale'], apply(ctx) {
      ctx.effect(() => ctx.locale.register(ns, locales))
      ctx.slots.inject('conversation.composer.dock', () => ctx.slots.register({
        name:'conversation.composer.dock', id:'watson-native-meter', order:-1, locale:ns,
      }, Meter))
    }}
  },
})
