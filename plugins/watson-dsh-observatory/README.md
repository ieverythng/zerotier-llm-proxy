# Watson Observatory offline preview

Historical DSH Desktop **0.2.2-rc.5** composer fixture. For the supported right-side tab use the [sidebar bundle](../watson-dsh-observatory-panel/README.md) instead. These bundles share a package name; do not install both. Its only UI is a collapsed disclosure, **Watson Observatory · Offline preview**, in the session-scoped composer dock. Every occurrence shows the same synthetic example. “Illustrative” marks example DSH stages; “Not observed” marks upstream/GPU activity. None of these rows are measurements or evidence of current activity.

The Host entry does nothing. The Client registers an additive dock entry and two dictionaries through DSH's lazy loader, slot, and locale interfaces. It does not read slot Session props, history, prompts, files, tools, or the built-in Trajectory. It opens no connection or subscription to the Host or Watson, stores no data, and adds no runtime controls or motion. The only subscription is for the local Client locale. There is no panel-specific configuration; bundle activation is the only future opt-in. The existing composer, model picker, context meter, built-in Trajectory, and terminal Watson Observatory are unchanged.

## Offline verification

Run `node --test plugins/watson-dsh-observatory/test/bundle.test.mjs` from the repository root. Tests exercise manifest/resource consistency, inert Host activation, Client loader and dock ownership/cleanup with registration probes, bilingual labels, and basic static checks for excluded Client facilities. They do not emulate React or assert rendered behavior.

The installed `dsh-doc` decoration template, Host/Client guides, and Client locale README informed the bundle shape. Read-only inspection confirmed `conversation.composer.dock` is a session-scoped list and confirmed the Client locale methods and four theme tokens used. No existing Session data was queried.

A separate, authorized disposable-profile trial is required to verify real loader activation, actual React rendering, narrow-width layout, native keyboard focus, light/dark appearance, locale switching, and removal on disable/re-enable. No live data should be added until exact attempt attribution and a separately verified, authorized Session-scoped carrier are available. Do not infer request or GPU activity from the fixture.
