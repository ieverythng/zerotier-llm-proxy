# Observatory sidebar pass: existing Inkling qualification

2026-12-04, Windows / RTX 5070 Ti, existing registered `inkling2-mini-long`, stock supervised gateway → Headroom → LiteLLM → llama.cpp. 150,016 tokens **allocated**, not tested input length. No floor, runtime, registry, or parallel-slot change. No external model downloaded.

- Short [routed transport matrix](<../../tests/watson_synthetic_route_smoke.py>): 13 ingress, 11 accepted, 11 completed, 2 deliberately refused while occupied; 9/9 exact-answer checks. Three singles: 0.734–1.312 s. Both fully drained two-turn exchanges succeeded, as did both post-contention recoveries. These are HTTP cases, not DSH `steer` events.
- Viewer-to-Watson read-only integration: using the browser launcher's `BoundedStatusOpener` and `OwnedStatus` from the linked worktree, a temporary loopback viewer returned HTTP 200 for its public shell, 401 for a snapshot without its view key, and 200 with a per-run key. The authenticated projection reported `headroom_litellm` and context 150,016. The probe closed its listener and made no inference or control requests. This verifies HTTP behavior, not browser rendering or the DSH sidebar.
- [Synthetic label recall](<../../tests/watson_label_recall_probe.py>): one planted garden label per input, streaming, temperature 0, up to 512 output tokens. Each ended normally and returned the exact label:

| Actual prompt tokens | Cached prompt tokens | Generated tokens | Seconds to first answer | Seconds to complete |
| ---: | ---: | ---: | ---: | ---: |
| 1,059 | 1,055 | 137 | 1.98 | 2.05 |
| 4,132 | 12 | 129 | 9.05 | 9.14 |
| 12,323 | 12 | 137 | 24.56 | 24.64 |

An earlier separate 1,059-token attempt with a 128-token cap returned no answer text at that cap. The 1,059-token result above is a warm-cache repeat, not cold prefill performance. Single examples do not establish maximum context, full-context quality, p95, or why the prior [long DSH turn](<watson-live-canary-2026-12-04.md>) failed. At the initial preflight the configured testing spoke was stored with unknown live route.

## Follow-up: verified native DSH steer

The owner supplied the fresh thread’s exact ID and authorized replacing only the MODEL TESTING roster entry. Plugin Manager applied the replacement; exact role and ID preflights agreed on an idle live `watson-local/inkling2-mini-long` root. GRILL received the expected nonce ACK/PONG from that ID, then confirmed it was idle before sending a follow-up. For that follow-up the agent acknowledged the task; GRILL steered the **running** turn with a previously unspecified empty-list behavior (`None`). The attributed terminal reply was `return sum(values) / len(values) if values else None`. This verifies a native follow-up after completion and a steer delivered at a cooperative tool boundary; it is not evidence that a running GPU decode was interrupted. In a separate guarded direct-to-Watson single request, the model supplied the exact zero-on-empty variant in 1.62 s. Neither probe executed generated code or edited user files.
