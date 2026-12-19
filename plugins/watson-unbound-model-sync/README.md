# Watson Unbound Fast model registration — DSH 0.3.0-rc.4

An **operator-invoked one-shot adapter**, not a Host plugin or an inference adapter. Importing it does nothing. It needs no Loader patch, plugin-manager action, account access, network client, persistent receipt, or session journal. The only possible registration write is the next numeric index of `llm-pi-ai → providers → watson-local → models` through RC4 Settings. It adds `inkling2-unbound-fast`, “Inkling Unbound Fast · PolyStrata”, text/image, combined context **150016**, max output **10000**. These are selector metadata; Watson still owns actual admission and qualification.

## Operator activation (after approval)

1. Verify the exact managed upstream route, projector, effective capacity and output ceiling by the separately approved qualification procedure. This helper never probes the gateway. Confirm the trusted RC4 owner's Settings UI shows an existing Watson Local Chat Completions provider with the exact literal `http://127.0.0.1:4141/v1` (no alternate host, path, or trailing slash). Coordinate an exclusive settings/defaults window. No consumer should select the new ID until validation is complete.
2. In an existing authorized **owner-operated** runner, pass its stable same-Host `remote` client. The only methods used are `llm.listConfigurableProviders()` (local directory metadata, not discovery), `settings.describe()` (RC4's redacted layered view), and `settings.mutate(ns, ops, expectedRevision)`.

   ```js
   import { createModelSync } from './index.mjs'
   const sync = createModelSync({ runtimeVersion: verifiedVersion, remote: ownerRemote })
   const plan = await sync.preview() // inspect only; fixed alias, append index and revision
   // Pause for explicit operator review. Only on the qualified managed route:
   const receipt = await sync.append(plan, { qualifiedRoute: 'watson-local/inkling2-unbound-fast' })
   // Keep this same helper, transport and receipt alive for the rollback window.
   // await sync.rollback(receipt) // separately decide/authorize exact inverse
   ```

   For an existing authenticated owner RPC wrapper, the method/payload equivalents are `llm/listConfigurableProviders` with `{}`, `settings/describe` with `{}`, and `settings/mutate` with `{ns, ops, expectedRevision}`. Do not fetch or pass credential values to this module; do not dump the settings response.
3. Confirm only the one new picker entry appears and the same default remains selected. Selecting it and any real inference checks are separate operator actions. This package was not installed or exercised against a real profile.

Compaction is independently routed: any preset override keyed to `inkling2-mini-long` does not cover this new ID. Stock RC4 Standard/PTC default summary cap (65,536) exceeds Watson's 10,000 output ceiling. Verify a separate exact-route compaction policy before long-session use; this adapter does not install or change one.

## Refusal and rollback

The adapter requires exactly one current configurable-provider owner matching the legacy `llm-pi-ai` map, live RC4 descriptors, and a literal stored array whose existing IDs and order match the effective list. It refuses inherited-only or shadowed rows, duplicate IDs, an existing candidate (even if identical), a candidate model override, candidate default, or origin/protocol drift. It does not read API key references, credential services, environment variables, or headers; it never sets them or updates another namespace.

A successful write must advance the expected Settings revision once and a fresh redacted read must show the exact append/inverse and unchanged default. RC4 does **not** make this a transaction with the separate default namespace or the operator's gateway qualification. Keep the same authenticated profile/Host connection (do not reconnect across restart) and exclude other writers. An uncertain reply or unexpected post-read is `write-unverified`: stop and inspect natively, never retry or auto-restore. Exact inverse is one fenced `unset` of the appended index, only with the same instance's successful receipt and unchanged post-append state. It restores logical model values/order, not YAML bytes or usage/history; if drift/restart occurred or the receipt was lost, there is no automatic rollback. Before removal, ensure the model is not used as a default or depended on by active/saved sessions; this module does not inspect sessions.

Offline verification: `node --test tests/test_watson_unbound_model_sync.mjs` from the workspace. The optional `node .runtime/hill-r43/dsh-review/check-rc4-path-op.cjs` uses `DSH_INSTALL_DIR` to exercise only the installed compiled array-mutation functions on synthetic data without booting DSH. Native seam references are in the installed RC4 packages: `dsh-api-settings-controller/src/index.ts` (redacted describe and fenced mutate), `dsh-settings/src/index.ts` (numeric array append/splice and in-editor revision check), and `dsh-llm-pi-ai/src/{config,index}.ts` (model fields and configurable-provider ownership path). Neither test is a live settings activation.
