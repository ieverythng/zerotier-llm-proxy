# Watson benign qualification gates

These are local pass/fail checks, not public benchmark scores. Use only hand-authored
civilian images and synthetic conversations. The add-on holdouts below have not been
run; the measured short baseline is recorded at the end.

## Bounded quality checks

Use the existing launcher [B → 3: `vision-quick`](../local-model-launcher-tui.md#L177-L189)
on the eligible native-vision Inkling alias as the baseline. Its seven synthetic
checks and short timing run are a smoke test, not a high-context qualification.
Keep the following add-on cases separate from the built-in profile:

| Check | Synthetic prompt and pass condition |
| --- | --- |
| Chart reading and reasoning ([ChartQA](https://github.com/vis-nlp/ChartQA)) | Render Monday/Tuesday library returns as unlabelled bars at heights 12/17, then 17/12. Keep axis ticks, colors, filenames and prompt independent of the answers. In fresh, randomly ordered turns ask for Tuesday’s count and Tuesday minus Monday, or nulls if unreadable. Require `(17, 5)` and `(12, -5)`; a third, masked-bar image must return `(null, null)`. Score reading and arithmetic separately. |
| OCR ([TextVQA](https://openaccess.thecvf.com/content_CVPR_2019/html/Singh_Towards_VQA_Models_That_Can_Read_CVPR_2019_paper.html)) | A fictional library sign reads `Room B-07`. Ask for the room code only. Require `B-07` exactly after trimming outer whitespace. |
| Instruction following ([IFEval check registry](https://github.com/google-research/google-research/blob/master/instruction_following_eval/instructions_registry.py)) | In a text-only prompt, give the room code `B-07` and ask for a JSON object with exactly one key, `room`. Require the entire response to parse as JSON and equal `{"room":"B-07"}`; reject fences, prose, or extra keys. |

## Synthetic requery and compaction

Start with an early one-key JSON constraint, a superseded room `B-04`, a confirmed
replacement `B-07`, and a later proposal `B-09` that was never approved. Use two
identical histories and query each only once: one uncompacted, one compacted.
Ask for the currently confirmed room without repeating any code or format.
Require the exact JSON value in both replies (no duplicate or extra keys).
Verify that compaction occurred and both the correction and constraint were
outside the raw tail; otherwise the compacted arm was not exercised. With mocks,
inspect outgoing context as well as output. Vary the confirmed code on holdout.

## Installed-adapter smoke

Run `ELECTRON_RUN_AS_NODE=1` with the installed `DSH_NODE_EXECUTABLE` and
`--test tests/test_dsh_openai_requery.mjs` (Desktop rc.5). The fixture replaces
fetch with in-memory SSE. It checks fragmented tool-call replay, a gateway
terminal error after both text and tool finishes, and one non-retried 409 at the
adapter boundary. It also checks that the same synthetic inline PNG reaches both
vision requests and that a text-only route refuses it before attachment I/O.
It does not execute tools, run the live agent loop, or exercise GPU projection.

The companion `tests/test_dsh_title_service.mjs` runs the real installed title
scheduler, with in-memory events and fake LLM preparation. Set
`DSH_WATSON_TITLE_BUNDLE_DIR` to the exact enabled bundle source directory.
It checks that a Watson request commits an unattributed deterministic title with
zero auxiliary attempts, the stock control schedules one attempt, and hosted
routes retain stock attribution. This does not substitute for a Desktop turn.

## What counts as evidence

- **Fixture checks** can verify request construction, image serialization,
  compaction inputs, and scoring. They cannot establish real vision quality,
  live DSH tool execution, GUI behavior, latency, or GPU fit.
- **Title proof:** on a fresh synthetic Watson session, require a completed
  main turn and an accepted provider-sourced deterministic title for its
  first message, with neither model attribution nor a `session/title-llm-request`.
  A plugin marked active or a fallback title alone is not live-turn evidence.
- **Local qualification** requires the actual GUI and Watson GPU on the exact
  candidate model, backend, and context. Record those identifiers, fixture
  revision, per-case outcomes, time to first token, and minimum free VRAM. Verify
  both the real compaction event and the final reply in the GUI. A missing run,
  failed check, or unavailable resource measurement is not a pass.
- **No production promotion** on fixture results, upstream scores, or short-run
  evidence alone. Require passing local evidence at the intended context and
  review it against the approved resource limits before promotion.

## Measured short baseline — 2026-12-04

The owned canonical Watson stack served the unchanged `inkling2-mini-long` at
150,016 allocated context with a 10,000 output ceiling and text/image support.
Four serial routed SSE requests (text, immediate requery, two position/color
images) passed with `[DONE]`, zero gateway rejections, and zero gateway failures.
The requery started immediately after the first sentinel, without polling for a
new passive metrics sample; its end-to-end time was 1.219 s. Routed minima over
19 samples were 881 MiB free VRAM and 2.071 GiB available RAM.

Canonical `vision-quick` passed 7/7, including three image checks. Its separate
native 1,024/64 timing case recorded 511.19 prefill tok/s, 71.68 decode tok/s and
2.000 s TTFT. That run sampled 851 MiB free VRAM and 1.830 GiB available RAM at
minimum. These are short workloads at a 150K **allocation**, not a 150K input,
a 10K decode, or sustained concurrency evidence. The active Desktop title patch
survived restart, but a fresh title event and DSH-main-turn trace were not captured.

A passive backend sample still showed `processing` after verified SSE completion
and release. [The sampler](../../local_stack/request_flow.py#L158-L201) refreshes in
background every two seconds; use `[DONE]` and request outcomes to diagnose
handoff, not that badge alone. Keep real admissions single-slot on this profile.

A separate routed fixture returned one well-formed `read_library_notice` call
and `[DONE]` in 1.344 s. The caller inserted a fixed synthetic result and
resubmitted immediately with the matching call ID. The next reply returned the
exact fixture answer with no further tool calls in 1.109 s. Both requests
completed, with zero rejections or failures. This verifies the actual Watson
wire exchange, not Desktop execution of a tool or long turn loop behavior.

Later, the enrolled `MODEL TESTING` Desktop root preflighted as live Standard on
`watson-local/inkling2-mini-long`. A single synthetic Bendek relay produced the
expected attributed reply through its native message tool. The root returned to
idle; Watson completed two more requests with zero failures or rejections. This
verifies live Desktop inference and the reply tool for that existing root. It
cannot trigger the first-human-prompt title path: the relay is `agent-message`,
not `user`, and the recipient session already exists.
