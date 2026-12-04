import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';
import * as host from '../index.js';

const read = (file) => readFile(new URL(`../${file}`, import.meta.url), 'utf8');
const manifest = JSON.parse(await read('package.json'));
const client = await read('client.js');
const slot = 'conversation.composer.dock';

function loadClient() {
  const loads = [];
  runInNewContext(client, {
    window: { __ModuleLoader__: { load: (entry) => loads.push(entry) } },
  });
  assert.equal(loads.length, 1);
  assert.equal(loads[0].id, manifest.name);
  return loads[0].factory((name) => {
    assert.equal(name, 'react');
    // Test registration only: do not fake a React render or browser DOM.
    const unavailable = () => { throw new Error('No render in registration tests'); };
    return { createElement: unavailable, useSyncExternalStore: unavailable };
  });
}

function registrationProbe(plugin) {
  const mounted = new Map();
  const dictionaries = new Map();
  const cleanup = [];
  const own = (setup) => cleanup.push(setup());
  plugin.apply({
    effect: own,
    locale: {
      bind: () => (key) => key,
      register: (_namespace, locale, dict) => {
        assert.ok(!dictionaries.has(locale));
        dictionaries.set(locale, dict);
        return () => dictionaries.delete(locale);
      },
    },
    slots: {
      inject: (owner, setup) => { assert.equal(owner, slot); own(setup); },
      register: ({ name, id, order }, view) => {
        assert.equal(name, slot);
        assert.ok(order > 3); // Comes after the inspected stock dock entries.
        assert.equal(typeof view, 'function');
        assert.ok(!mounted.has(id));
        mounted.set(id, view);
        return () => mounted.delete(id);
      },
    },
  });
  return { mounted, dictionaries, dispose: () => cleanup.reverse().forEach((fn) => fn()) };
}

test('manifest pins rc.5 and references complete local resources', async () => {
  assert.equal(manifest.engines.dsh, '0.2.2-rc.5');
  assert.equal(manifest.private, true);
  assert.equal(manifest.dsh.client.platform, 'web');
  assert.deepEqual(Object.keys(manifest.scripts), ['test']);
  assert.equal(manifest.dependencies, undefined);
  for (const file of ['index.js', 'client.js', 'icon.svg', 'locale/en.json', 'locale/zh.json']) {
    assert.ok((await read(file)).trim());
  }
  assert.match(await read('icon.svg'), /viewBox="0 0 36 36"/);
  assert.deepEqual(Object.keys(manifest.exports).sort(), ['.', './client', './icon', './locale/*.json']);
  assert.deepEqual(manifest.files.sort(), ['client.js', 'cordis.patch.yml', 'icon.svg', 'index.js', 'locale/*.json']);
  const patch = await read(manifest.dsh.bundle.patch.slice(2));
  assert.equal(patch.trim(), `- insert:\n    - id: watson-dsh-observatory\n      name: '${manifest.name}'`);
});

test('Host activation has no data or control dependencies', () => {
  const unused = new Proxy({}, { get: () => { throw new Error('Host dependency accessed'); } });
  assert.deepEqual(Object.keys(host), ['apply']);
  assert.equal(host.apply(unused), undefined);
});

test('Client owns one additive dock registration and removes it and locale effects', () => {
  const plugin = loadClient();
  assert.deepEqual(Array.from(plugin.inject), ['slots', 'locale']);
  for (let i = 0; i < 2; i++) {
    const probe = registrationProbe(plugin);
    assert.deepEqual([...probe.mounted.keys()], ['watson-dsh-observatory-offline']);
    assert.deepEqual([...probe.dictionaries.keys()], ['en', 'zh']);
    probe.dispose();
    assert.equal(probe.mounted.size, 0);
    assert.equal(probe.dictionaries.size, 0);
  }
});

test('both locale dictionaries label the example and unavailable evidence', async () => {
  const probe = registrationProbe(loadClient());
  try {
    for (const [lang, offline, synthetic] of [['en', 'Offline preview', 'Synthetic'], ['zh', '离线预览', '合成']]) {
      const messages = probe.dictionaries.get(lang);
      const { meta } = JSON.parse(await read(`locale/${lang}.json`));
      assert.deepEqual(Object.keys(messages).sort(), ['disclosure', 'example', 'prepared', 'settled', 'summary', 'unavailable', 'upstream']);
      assert.ok(messages.summary.includes(offline));
      assert.ok(messages.disclosure.includes(synthetic));
      assert.ok(meta.description.includes(offline));
      assert.ok(messages.unavailable);
    }
  } finally {
    probe.dispose();
  }
});

test('staged Client has no data carrier, persistence, or motion primitives', () => {
  assert.doesNotMatch(client, /\b(fetch|XMLHttpRequest|WebSocket|EventSource|sendBeacon|localStorage|sessionStorage|indexedDB|useSession|useProjection|useTrajectory|sessionId|setTimeout|setInterval|requestAnimationFrame)\b|\bctx\.remote\b|\b(animation|transition)\s*:/);
  assert.deepEqual([...new Set(client.match(/--dsw-alias-[\w-]+/g))].sort(), [
    '--dsw-alias-bg-layer-1', '--dsw-alias-border-l1', '--dsw-alias-label-primary', '--dsw-alias-label-secondary',
  ]);
});
