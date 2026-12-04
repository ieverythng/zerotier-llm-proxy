# Watson admission evidence: first slice

## Incident evidence

The supplied screenshot's `local_stack_error` and exact busy text identify the Watson admission guard, not a model answer error. The gateway may refuse while inference, a benchmark, or another model operation holds the lease. A local status sample taken later showed one rejected request plus seven accepted failures since that gateway generation began; the last recorded failure was `upstream_io` at 313.812 s. These are aggregate and last-outcome facts, not a join to the screenshot. We do not know what held the lease then, or whether the shown DSH retry belongs to the same failure class. No application session content was inspected.

## Deeper interface

Extend the existing authenticated `/control/status` request-flow view additively: `recent` holds at most 24 completion-ordered rows within one generation. Each row has an allowlisted `last_stage`, `admitted` flag, and UTC observation `ended_at` alongside the existing transport fields. No prompts, session IDs, caller addresses, or raw errors. The rows are in memory only, can be evicted, and do not establish which request held the lease. The existing active snapshot and counters remain unchanged. This gives both renderers one small seam and avoids duplicating request accounting.

The [standalone interaction prototype](<watson-observatory-prototype.html>) consumes synthetic snapshots modeled on that interface, not live data. Three layouts (flow, incidents, inventory) share the same evidence, label inferred proxies and process-wide samples, and respect reduced motion. A lightweight rendering layer is enough to test legibility; do not make high-cost animation or double polling a dependency of inference. The [DSH panel design](<watson-dsh-observatory-panel.md>) uses an owner-only exact-session view and leaves existing picker/start/stop/benchmark controls in place. Do not have a browser dial any Watson listener. DSH attempt, gateway request, and individual proxy spans should remain unjoined until a controlled propagation test verifies each join.

## Admission follow-up

The fake-upstream HTTP regression deliberately blocks upstream EOF. It verifies the exact 409 response while the slot is held, no second upstream call, and a successful follow-up after the completed response. The bounded history must still contain the refusal after that later success. Related staged tests cover SSE sentinel ordering and benchmark completion versus lease release. They do not prove the screenshot had the same trigger.

Keep the current one-slot policy for this slice. The [offline admission model](<../../local_stack/admission_queue.py>) tests opt-in bounded waiting, FIFO order, expiry before dispatch, and an exclusive lease that survives cancellation until a matching idle acknowledgement. Its synthetic worker capability is not live authentication. The model does not run requests, measure wait in DSH, enforce an end-to-end HTTP deadline, or change current 409 behavior.

Before enabling a queue, qualify it against a synthetic worker with a total deadline, transport disconnects, and proof that a cancelled attempt cannot resume after idle. Require zero worker calls for an expired waiter, no second lease while the first is active, and one terminal outcome per caller. Do not retry after uncertain dispatch or a partial stream. See [trace synchronization](<watson-trace-synchronization.md>) for evidence sources and limits.
