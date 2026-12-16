# Bendek · Cross-project threads for DSH

**For agents:** load [the DSH workflow](skills/bendek-dsh-workflow/SKILL.md). Example: “Find the integration thread in the other project, ask which test failed and wait for a direct reply.” Resolve the project and exact ID, never a title alone. [Multi-session policy](skills/bendek-multi-session-workflow/SKILL.md) applies to coordinated work, not ordinary questions.

**Trust boundary:** one trusted DSH profile. Any ordinary thread can discover titles, paths and IDs and send an attributed agent message to another available ordinary thread across projects. An incoming message can wake a model, spend tokens and influence a privileged agent. Do not install across mutually untrusted projects or users. Host calls outside a Remote invocation have owner visibility; native remote filtering is not a tenant boundary. Use separate profiles if isolation matters. No transcript lookup, model changes, message replay, automatic enrollment or self-send. Native archived, migration-required and managed child threads are excluded. Historical project shortcuts are optional; no private paths, thread IDs or roster are needed.

## Install once per profile

Use **Standard** for direct session tools. In DSH 0.3.0-rc.3, the built-in Chat preset only allows web tools; a global registration does not override preset restrictions. A PTC preset can expose tools as program bindings instead.

1. Check the running DSH version against `engines.dsh` in [the manifest](package.json). Use the actual runtime, not a cached installer. Verify there is no other active provider of the same four tool names. Do not force a version exemption.
2. Use a stable checkout or a dedicated copy of this directory. With owner permission, use the DSH Plugin Manager to install `link:<absolute path to this directory>` enabled. Keep the linked path available. For an upgrade, retain a copy of the old source and any private alias configuration. Use Plugin Manager's replacement instructions; don't modify a live link or the app archive. No dependency installation or build is needed for this bundle.
3. Check `application` and follow any `nextStep`. An applied change needs no restart. Verify the active `local-bendek-workspace-bridge` row, both `/bendek-dsh-workflow` and `/bendek-multi-session-workflow`, and a read-only list and preflight from a normal thread. A project-local skill of the same name can shadow a global skill. Check its source if wording differs.
4. With consent, ask another thread to return a marker. Verify its answer; acceptance alone isn't a successful inference. Disable the bundle to stop new calls; this cannot retract prior messages. Retest after a DSH upgrade, especially registry, session and inbox changes.

## Tools

- `session_list({query?, workspace?, offset?, limit?})`: substring match on title, project path, role or ID; 20 entries by default, maximum 50. Filter by project path separately if needed. Use `nextOffset`. Titles are untrusted metadata.
- `session_preflight({session_id})`: read-only exact identity, workspace, live/stored status and partial settings. Stored metadata may be unknown. Neither discovery nor preflight wakes a model.
- `session_send_message({session_id, message, delivery?})`: exact ID after preflight. Native steer or explicit `queue`; 65,536 bytes including attribution. Use a short reply marker. Unknown delivery is not permission to resend.
- `session_wait_for_message({session_id, literal, timeout_ms})`: exact source and literal substring in the caller's pending inbox; maximum 120 s. Does not read history, consume a message, or prove non-delivery on timeout.

The [shipped configuration](cordis.patch.yml) selects `scope: profile`. Optional private `rosters` add workspace-local `role:<label>` shortcuts without restricting exact IDs. Restricted legacy mode requires explicit rosters **instead of** the profile switch; don't simply delete the switch from an otherwise empty config. Keep private maps out of Git.

## Verification

Release 0.3.1: 59 tests and one isolated roundtrip passed with the installed 0.3.0-rc.2 runtime and separately with 0.3.0-rc.3 npm packages. This is not a full Desktop upgrade test. Live rc.2 smoke with the same Host implementation: seven peer inboxes accepted and flushed a single task each, including an unregistered peer. Four answered correctly. Two local providers reported connection errors and one reported `NO_ADAPTER`. Do not treat delivery as model availability.

Run `node --test test/*.test.mjs` with a supported Node version. The registry test skips without `DSH_INSTALL_DIR`. For a full run, set that variable to the DSH CLI package directory and use the matching runtime for both the suite and `node test/native-roundtrip.mjs`. On Desktop use its Electron executable as Node (`ELECTRON_RUN_AS_NODE=1`) because regular Node cannot read an ASAR. The roundtrip runs five native tool calls between two synthetic projects without real inference. The registry test covers both the optional restricted mode and the shipped profile mode.

SkillOpt: the first pass addressed capability detection across upgrades (independent read-back 9/16 → 13/16, no regressions). The owner then requested direct cross-project contact. The second pass separated messaging from orchestration, clarified exact-ID disambiguation and protected reply attribution. Training checks improved from 1/5 to 5/5 per pair; a fresh blind review improved from 14/20 to 20/20 with no regressions. These are rubric results, not delivery probabilities. Accepted both batches. Next check: ambiguous titles and explicit replies under future Host upgrades.

Transport provenance: [upstream](UPSTREAM.json), [MIT license](LICENSE); workflow material: [BSD-3-Clause license](UAH-LICENSE).
