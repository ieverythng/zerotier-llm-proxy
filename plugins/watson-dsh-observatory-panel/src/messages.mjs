export const messages = {
  en: {
    noTime:'Capture time unknown · freshness cannot be established', observedAt:'Gateway last observed (UTC)', instructions:'From the worktree root, run one of these commands, then select the resulting file:',ram:'RAM used',vram:'VRAM used',
    title:'Watson Observatory', description:'Inspect gateway routes and request outcomes', open:'Open Watson Observatory', pin:'Show Observatory on Start',
    sample:'Example · synthetic data', imported:'Imported snapshot · not live', watching:'Watching selected file · every 2.5 s', waiting:'Reading selected file…', unavailable:'No snapshot displayed',
    intro:'Watson gateway data for the stack, not a trace of this DSH conversation.', importFile:'Import snapshot', watch:'Watch snapshot file', reset:'Show example / disconnect',
    help:'Choose watson-observatory.json from the local exporter. Import reads once. Watch follows only that file while this panel is visible.',
    invalid:'Could not read the sanitized snapshot. Select watson-observatory.json again; use Import if watching is unavailable.',
    captured:'Capture age', flowAge:'Gateway observation age', old:'Older capture · the exporter may have stopped', seconds:'s', unknown:'Unknown', route:'Configured route', direct:'Direct to backend', headroom_litellm:'Headroom → LiteLLM → backend',
    path:'Route evidence', gateway:'Watson gateway', headroom:'Headroom', litellm:'LiteLLM', backend:'Backend process', bypassed:'Bypassed · configured', inferred:'In flight · inferred',
    active:'Active', idle:'Idle', processing:'Processing', counters:'Gateway totals', ingress:'Received', accepted:'Admitted', completed:'Completed', failed:'Failed', rejected:'Rejected', cancelled:'Cancelled',
    inProgress:'Active requests', recent:'Recent outcomes · newest first', empty:'None at capture', benchmark:'Benchmark', inference:'Inference', validated:'Validated', load_or_validate:'Load / validate', forward_wait:'Awaiting upstream', response_headers:'Response headers', streaming:'Streaming', first_content:'First content', first:'First content',
    resources:'Resources at capture', context:'Context size', cpu:'CPU utilization', gpu:'GPU utilization', resourceAge:'Resource sample age',
    limits:'Completed means gateway transport ended, not task success. Proxy execution is inferred, and process/GPU samples cannot identify a request.'
  },
  es: {
    noTime:'Fecha de captura desconocida · antigüedad no verificable', observedAt:'Última observación de pasarela (UTC)', instructions:'Desde la raíz del árbol de trabajo ejecuta uno de estos comandos y selecciona el archivo resultante:',ram:'RAM usada',vram:'VRAM usada',
    title:'Observatorio Watson', description:'Examina rutas y resultados de solicitudes', open:'Abrir Observatorio Watson', pin:'Mostrar el observatorio en Inicio',
    sample:'Ejemplo · datos sintéticos', imported:'Captura importada · no en directo', watching:'Leyendo el archivo elegido cada 2,5 s', waiting:'Leyendo el archivo…', unavailable:'No hay captura',
    intro:'Datos de la pasarela Watson de toda la pila, no una traza de esta conversación.', importFile:'Importar captura', watch:'Seguir archivo', reset:'Mostrar ejemplo / desconectar',
    help:'Elige watson-observatory.json del exportador local. Importar lee una vez. Seguir lee solo ese archivo mientras el panel está visible.',
    invalid:'No se pudo leer la captura saneada. Vuelve a elegir watson-observatory.json; si no puedes seguirlo, usa Importar.',
    old:'Captura antigua · es posible que el exportador se haya detenido', captured:'Antigüedad de captura', flowAge:'Antigüedad de observación', unknown:'Desconocido', seconds:'s', route:'Ruta configurada', direct:'Directa al backend', headroom_litellm:'Headroom → LiteLLM → backend',
    path:'Evidencia de ruta', gateway:'Pasarela Watson', headroom:'Headroom', litellm:'LiteLLM', backend:'Proceso backend', bypassed:'Omitido · configuración', inferred:'En tránsito · inferido', active:'Activo', idle:'Inactivo', processing:'Procesando',
    counters:'Totales de la pasarela', ingress:'Recibidas', accepted:'Admitidas', completed:'Completadas', failed:'Fallidas', rejected:'Rechazadas', cancelled:'Canceladas', inProgress:'Solicitudes activas', recent:'Resultados · más recientes primero', empty:'Ninguna en la captura',
    benchmark:'Prueba de rendimiento', inference:'Inferencia', validated:'Validada', load_or_validate:'Cargar / validar', forward_wait:'Esperando al servidor', response_headers:'Cabeceras recibidas', streaming:'Transmitiendo', first_content:'Primer contenido', first:'Primer contenido',
    resources:'Recursos en la captura', context:'Tamaño de contexto', cpu:'Uso de CPU', gpu:'Uso de GPU', resourceAge:'Antigüedad de muestra', limits:'Completada significa fin del transporte, no éxito de la tarea. Los proxies son inferidos y las muestras de proceso/GPU no identifican una solicitud.'
  },
  zh: {
    noTime:'采集时间未知 · 无法确认时效性', observedAt:'网关上次观测时间 (UTC)', instructions:'在工作树根目录中运行以下任一命令，然后选择生成的文件：',ram:'已用 RAM',vram:'已用显存',
    title:'Watson 观测台', description:'查看网关路由和请求结果', open:'打开 Watson 观测台', pin:'在开始页显示观测台',
    sample:'示例 · 模拟数据', imported:'已导入快照 · 非实时', watching:'每 2.5 秒读取所选文件', waiting:'正在读取所选文件…', unavailable:'暂无快照', intro:'显示 Watson 网关整体状态，不是当前 DSH 会话的跟踪记录。', importFile:'导入快照', watch:'持续读取文件', reset:'显示示例 / 断开', help:'请选择本地导出器生成的 watson-observatory.json。导入仅读取一次。持续读取仅在本面板可见时读取该文件。', invalid:'无法读取已净化的快照。请重新选择 watson-observatory.json；若无法持续读取，请使用导入。',
    old:'快照较旧 · 导出器可能已经停止', captured:'快照距今', flowAge:'网关观测距今', unknown:'未知', seconds:'秒', route:'配置的路由', direct:'直连后端', headroom_litellm:'Headroom → LiteLLM → 后端', path:'路由证据', gateway:'Watson 网关', headroom:'Headroom', litellm:'LiteLLM', backend:'后端进程', bypassed:'已绕过 · 配置', inferred:'传输中 · 推断', active:'活跃', idle:'空闲', processing:'处理中', counters:'网关计数', ingress:'已接收', accepted:'已准入', completed:'已完成', failed:'失败', rejected:'被拒绝', cancelled:'已取消', inProgress:'活跃请求', recent:'最近结果 · 最新优先', empty:'采集时为空', benchmark:'基准测试', inference:'推理', validated:'已验证', load_or_validate:'加载 / 验证', forward_wait:'等待上游', response_headers:'已收到响应头', streaming:'流式传输', first_content:'首段内容', first:'首段内容', resources:'采集时资源情况', context:'上下文长度', cpu:'CPU 利用率', gpu:'GPU 利用率', resourceAge:'资源采样距今', limits:'完成仅表示网关传输结束，并非任务成功。代理活动是推断值，进程或 GPU 采样无法关联具体请求。'
  }
};
