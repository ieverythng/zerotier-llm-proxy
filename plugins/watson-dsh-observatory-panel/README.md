# Watson Observatory — native right sidebar

Read-only Watson **stack** telemetry, not a trace of this DSH session. This is the separately staged 0.2.0 replacement for `@local/watson-dsh-observatory`, pinned to Desktop 0.2.2-rc.5. It does not modify the earlier linked source. An owner-authorized upgrade via Plugins → Add plugin must select this directory before these controls appear; no install or build script runs at activation.

1. Open a conversation. Use **Open right sidebar** in its top-right corner. If a content page is open, select **+ (New tab)** to show **Start**.
2. Select **Watson Observatory**, or **More tools → Open Watson Observatory**. **More tools → Show Observatory on Start** toggles the guide card only; it does not disable the plugin or close its tab. Pin choices reset when the sidebar plugin reloads. The tab can use DSH's standard Close, collapse, split, or fullscreen controls.
3. The starting view is labeled **Example · synthetic data**. To inspect actual gateway telemetry, run one of these commands **from the worktree root**, with the owned Watson stack already running:

   ```powershell
   .\Watson.ps1 -Export   # one sanitized snapshot
   .\Watson.ps1 -Watch    # keep refreshing it; Ctrl+C stops only the exporter
   ```

4. Select **Import snapshot** for a single read, or **Watch snapshot file** for repeated reads where the browser supports a secure-context file picker. Choose `.runtime\observatory\watson-observatory.json` under this worktree. Only an explicit user selection of that exact basename is accepted; **Import** also works without the watch API. No password, URL, clipboard payload, or directory grant. Atomic replacement behavior depends on the platform: if watching fails or capture age keeps rising, reselect the file or import again. Watching a file is not proof the exporter is still writing it.
5. The panel reports capture age, UTC last gateway observation, configured/inferred/observed route evidence, active stages, recent transport outcomes/timing, counters, RAM/VRAM used versus total, CPU/GPU utilization, and context size. Expand **Resources at capture** or **Gateway totals** for details. Age over 15 seconds or an absent/unusable capture time is flagged. Stale or unavailable resource/backend readings are unknown, not zero. CPU/GPU/backend observations do not attribute work to a request. RAM used is total minus available; VRAM used is total minus free.

## Data and lifetime

Only the sanitized `local_stack.observatory._snapshot` projection is supported, optionally extended with UTC `captured_at`. A file of up to 512 KiB is read in memory and projected into a new view model of exact enums and finite bounded numbers. Arbitrary strings, model identifiers and filenames never enter the view model. Raw status envelopes/flow versions are not supported. An imported file is **user-supplied**, not signed or authenticated by the client. The separate exporter owns source/ownership verification. There is no network connection from this bundle, no Host functionality, no session reads and no persisted content or file handle. DSH may retain its ordinary tab **layout** independently.

Watch reads only the selected file, starting its next 2.5 s delay after the previous read finishes. It stops on read/validation failure, navigation, disconnect or removal; late results are discarded. Hiding the browser page or the Observatory tab clears its content and drops the handle, so select again after returning. An existing window with an unsupported picker can always import once.

## Implementation checks

`node build.mjs` regenerates `client.js` from the scripts in `src/`. `node build.mjs --check`, `node --check client.js`, and `node --test test/bundle.test.mjs` verify artifact agreement, syntax, registration/cleanup, bounded projection and file-follow semantics without opening a session or running Watson. The manifest includes the ready-built artifact and reuses the original project monitor glyph.

Installed rc.5 source references (relative to `@deepseek-ai` in Desktop): `dsh-client-ui-sidebar-files/src/client/index.ts:162–180` and `definition.tsx:25–39` for page registration; `dsh-client-ui-sidebar-right/src/client/tabs/guide/GuideBody.tsx:99–115,138–171` for real More menu actions, and `src/client/contract/slots.ts:245–270` for their exact callback contract. The bundle contributes its own menu rows; rc.5 does not automatically add third-party tool toggles there. A live visual/keyboard/theme and file-picker acceptance check still requires an authorized installation in the user's GUI.
