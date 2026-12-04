window.__ModuleLoader__.load({
  id: '@local/watson-dsh-observatory',
  factory(require) {
    const { createElement: h, useSyncExternalStore } = require('react');
    const slot = 'conversation.composer.dock';
    const namespace = 'watson-dsh-observatory-panel';
    const fixture = [
      ['prepared', 'example'],
      ['settled', 'example'],
      ['upstream', 'unavailable'],
    ];
    const dictionaries = {
      en: {
        summary: 'Watson Observatory · Offline preview',
        disclosure: 'Synthetic example only. No live Watson or session data.',
        prepared: 'DSH request prepared',
        settled: 'DSH attempt settled',
        upstream: 'Watson upstream and GPU activity',
        example: 'Illustrative',
        unavailable: 'Not observed',
      },
      zh: {
        summary: 'Watson Observatory · 离线预览',
        disclosure: '仅为合成示例，不读取 Watson 或会话的实时数据。',
        prepared: 'DSH 请求已准备',
        settled: 'DSH 尝试已结束',
        upstream: 'Watson 上游与 GPU 活动',
        example: '示例',
        unavailable: '未观测',
      },
    };

    return {
      inject: ['slots', 'locale'],
      apply(ctx) {
        const locale = ctx.locale;
        for (const [language, dictionary] of Object.entries(dictionaries)) {
          ctx.effect(() => locale.register(namespace, language, dictionary));
        }
        const subscribe = (notify) => locale.subscribe(notify);
        const snapshot = () => locale.getSnapshot();
        const t = locale.bind(namespace);

        function Observatory() {
          useSyncExternalStore(subscribe, snapshot);
          return h('details', {
            style: {
              minInlineSize: 0,
              maxInlineSize: '100%',
              overflowWrap: 'anywhere',
              padding: '0.35rem 0.6rem',
              borderRadius: '0.4rem',
              border: '1px solid var(--dsw-alias-border-l1)',
              background: 'var(--dsw-alias-bg-layer-1)',
              color: 'var(--dsw-alias-label-primary)',
            },
          },
          h('summary', { style: { cursor: 'pointer' } }, t('summary')),
          h('p', { style: { color: 'var(--dsw-alias-label-secondary)' } }, t('disclosure')),
          h('dl', null, fixture.map(([phase, evidence]) => h('div', { key: phase },
            h('dt', null, t(phase)),
            h('dd', { style: { marginInlineStart: '1rem' } }, t(evidence)),
          ))));
        }

        ctx.slots.inject(slot, () => ctx.slots.register({
          name: slot, id: 'watson-dsh-observatory-offline', order: 20,
        }, Observatory));
      },
    };
  },
});
