# Inkling Unbound Fast · PolyStrata

**Decision, 19 Dec 2026.** Prefer Unbound for long local chats on the tested RTX 5070 Ti. Reading a fresh 90,000-token input took about 49 seconds instead of 282. The newer llama.cpp build is competitive at generation alone. Keep Classic available and keep the existing defaults. This is a Windows, single-GPU, loopback-only recipe, not a universal model ranking.

## Use on an enrolled host

```powershell
# Read-only. Omit -Snapshot for the interactive Relay Deck.
.\Watson.cmd -RelayDeck -Profile watson -Preset inkling2-unbound-fast -Snapshot
```

1. In **Watson**, select **Inkling Unbound Fast · PolyStrata**. A picker entry is not a running model. Look for **LIVE**, a verified resident, and a fresh gateway observation. `L` selects the live preset. `Q` detaches the Deck; it does not stop inference.
2. With a verified **empty, idle** managed gateway, Enter opens the load review; confirm with literal `LOAD`. A verified exited Unbound worker is identified separately. `LOAD` never replaces a live model. If the stack is off, see the staging requirements below. Never adopt an unknown listener.
3. To **switch** between stock Unbound and Classic at 150,016, use ↑/↓ in Watson, press Enter, read both names and type `SWITCH`. The updated gateway verifies the same idle worker again under exclusive admission. It releases that worker before the cold start. A failed startup can leave the gateway empty. Inspect **Served model** before taking another action. No force, fallback or automatic retry. This control does not cover widened Classic, Compact or Direct mode.
4. In DeepSeek Harness select **Watson Local → Inkling Unbound Fast · PolyStrata** (`watson-local/inkling2-unbound-fast`). The endpoint is `http://127.0.0.1:4141/v1`, Chat Completions. Use a new chat for the quickest first try. An old thread may summarize using its *previous* model first, then load the new one.

**Regular or Personal?** Use the regular command for monitoring and switching. Add `-Personal` to use your private catalog revisions. `P` opens a draft; typing `SAVE` publishes it locally. You can change allowed defaults, priorities and thresholds or create supported context/output variants. Selecting a preset or previewing a context does not save that draft. Unbound stays an explicit, fixed, nondefault choice. Both views use the same gateway. Reopen an older terminal after updating the Deck.

**Keys and context.** The bottom legend stays visible under notices. Press `?` for the full key guide; `?` or Esc returns. On a stock editable model press `C`, type the total positions (for example `131072` or `131,072` on V3.1), then Enter to preview. Esc cancels. Enter again reviews a separate managed load or switch; check the model and size before approving. Editing does not start a model, save a Personal preset or change DSH limits.

- **Unbound Fast** is fixed at 150,016. Press ↓ in Watson to highlight **Classic**, then `C` to edit its preview. A live Unbound → Classic switch still requires 150,016; review a wider Classic allocation separately after switching.
- **Classic:** 150,016, 175,104 or 200,192. The wider allocations require the existing guarded runtime and enough memory.
- **Inkling V3.1:** 100,096–150,016 inclusive, in multiples of 256. Values are not silently rounded. These are allowed allocations, not a guarantee of available memory or tested prompt length.

**Stop or abort.** In either Deck, highlight Unbound or Classic in the main view (`G` returns from graphs). The top row shows availability. The confirmation identifies the **actual** shared stack or request, not the highlighted preset. Enter without typing cancels.

- **S → `STOP`** closes the verified idle model and gateway for all clients. The terminal stays open. Busy stops are refused, never queued or forced. `Q` just detaches.
- **A → `ABORT`** (`X` also works) is a last resort for one verified active inference. It unloads the worker and blocks new requests; it does not guarantee downstream cancellation. Wait for the handler to finish, then use **S → `STOP`** before restarting. No automatic retry or restart. `A abort (idle)` means there is no request to abort. A dash means the action is unavailable.

**Gateway traffic.** The pulse means the gateway observed an admitted request. Headroom and LiteLLM show the configured path, not separately measured activity. A short inference can complete between polls: its outcome stays visible for up to five seconds on the same worker. Gateway totals cover inference and benchmark posts since that gateway started, across model changes. “Completed” means transport completed, not that the answer was correct. Backend measurements are sampled separately and reset with the worker. `G` is host monitoring, not per-request attribution.

The route is Gateway → Headroom (18083) → LiteLLM (18082) → supervised PolyStrata bridge (18081). Only the gateway is the client interface. A request to a different alias can change the resident when idle. Overlapping work can return 409; let the active step finish rather than issuing blind retries. No general-purpose queue or multi-user cache guarantee.

### Limits

- 150,016 **total** positions, 10,000 output ceiling (4,096 by default). Reserve the whole 10,000 even for a shorter answer. At most 140,016 input positions including rendered history, tools and image expansion. The successful long mixed request below is evidence for that input, not a promise of 150K of user text.
- At most one inline image in the entire request, with a CPU projector and up to 768 visual tokens. Function tools with `auto` or `none`; no forced tool selection, arbitrary format constraints or custom executable flags. The worker validates the finished response before releasing it. SSE comments keep the connection alive but are **not** generated text.
- A close-to-full input may be reduced earlier by DSH. RC4 Standard can compact around 74,480 tokens with this stock summary policy. Tool history can be pruned independently. No change to those thresholds or to user histories.

## Read the right meter

The **Watson native** entry before DSH's usual counters describes the last measured Unbound **step**, not the whole chat. Hover for the values or click to cycle. A tool turn can have several steps. A new step clears the previous reading.

| Reading | Calculation | Measured example |
|---|---|---:|
| Native decode | (generated − 1) / native decode seconds; prefill produces token one | 260 / 2.5182 = **103.2 tok/s** |
| End-to-end | generated / DSH seconds from step start to committed response, including overhead and any retries | 261 / 4.591 = **56.9 tok/s** |
| KV reuse | reused prompt / total prompt | 40,944 / 41,170 = **99.45%** |
| Fresh input | total prompt − reused, not total plus reused | **226 tokens** |

The underlying count includes all generated tokens, not just visible words. The stock session rate divides output by delivery time **after the first delivered delta**. A buffered reply can look like thousands of tokens/s. That is not GPU speed. Stock usage totals include earlier steps whose cache reads were never reported. No retroactive estimates or changes to DSH clocks. A cold request, a different prefix or another workload can legitimately have no reusable prefix.

Both JSON and SSE now report `usage.prompt_tokens_details.cached_tokens` as a subset of `prompt_tokens`. The [meter](../../plugins/watson-native-meter/README.md) binds native times to each response using the provider's opaque ID in normal replay metadata. It validates the provider, model, event and disjoint DSH usage fields. Missing, mismatched and interrupted samples do not produce a reading. There is no shared last-request lookup in the UI.

## Evidence and tradeoffs

Windows, RTX 5070 Ti (16,303 MiB reported), Ryzen 7 5800X, 15.92 GiB RAM, driver 621.47. Warm processes, same 90,000 input token IDs, no prefix reuse, 128 generated tokens, 150,016 allocation. Prefill = input / wall time to first engine token; decode is the engine rate. The table shows individual runs, not pooled medians. Checks are a separate six-task screen with 24 scored conditions. No production prompt or transcript is needed to interpret these numbers.

| Model / backend | Input tok/s | First engine token, s | Decode tok/s | Checks |
|---|---:|---:|---:|---:|
| Original Mix-12G · llama.cpp b12651, 128/32 | 319.27 | 281.89 | 54.50 | 21/24 |
| Mix-12G · b13494, 128/128 | 920.58 | 97.77 | 86.50 | 19/24 |
| Unbound v3 Fast Q3mix · b13494, 128/128 | 925.00 | 97.30 | 83.93 | 24/24 |
| ShortThink V2.1 IQ3_S · b13494, 128/128, embedding on GPU | 940.87 | 95.66 | 86.06 | 23/24 |
| SQ-10 · Strata 0.1.83 FP8 | 1,728.81 | 52.06 | 72.22 | 24/24 |
| Mix-12G · PolyStrata .16 Q4_0 | 1,812.03 | 49.67 | 79.10 | 20/24 |
| **Unbound · PolyStrata .16 Q4_0** | **1,853.75** | **48.55** | **83.58** | **24/24** |
| Unbound · PolyStrata repeat | 1,846.48 | 48.74 | 82.35 | 24/24 |

- About **5.8×** the original prefill and **53%** higher decode. On the *same* Unbound weights, PolyStrata doubled prefill over b13494 with similar decode. Compared with the faster b13494 Mix decoder, Unbound on PolyStrata generated about 3.4% more slowly. The large long-input gain is mainly the engine, not a claim that the weights alone are faster.
- On PolyStrata across seeds 42–44: Unbound **72/72** vs Mix **52/72** conditions. On a harder nine-task holdout: **24/36** vs **20/36**, both **5/9** complete. These small screens are not proof of general reasoning quality. One live answer returned the requested values but also added unrequested text.
- **Managed API:** 139,023 prompt tokens with image and tools, 142 generated, 90.282 s. All five checks passed, including early/middle/late recall, absent information and OCR. Follow-up: 139,103 input, 43 generated, 2.406 s. Separate streamed/nonstreamed tool, exact tool-result requery, image, authorization and over-budget controls passed.
- **Actual DSH chats:** A previously failing model switch summarized 85,621 input tokens to 910 on the old model in 356.4 s, then loaded Unbound and completed a tool turn. Another chat reached 68,912 input tokens before automatic pruning reduced a later step to 37,212. File reads, arithmetic, updates, absent facts and image recall were checked. A concurrent request received 409 while the GPU was occupied.
- **DSH Host stream, separate from a saved chat:** a dense 138,736-token summary completed in 75.577 s and its follow-up recovered the reference in 0.930 s. An intentionally verbose 111,335-token case hit a different limit: the installed SDK estimates context from characters and clamped output to one token. The matching managed API case succeeded. Do not equate exact tokenizer capacity with guaranteed DSH admission.
- **Cache audit:** 15 matched DSH steps, 656,238 logical input, 116,446 fresh and 539,792 reused (82.26%); both sides counted 2,672 generated. This aggregate predates per-step reporting. The warm example above is a separate post-fix observation, not an expected average.

## Staging and rollback

This checkout contains source, not a turnkey model download. Keep the supervised Classic installation intact. Use a separate staging window and a Windows checkout with no whitespace in the native image scratch path. Do not restart a working stack just to inspect the picker.

1. Stage the normal [Windows runtime](../../scripts/windows/Install-LocalModelRuntime.ps1) and Classic files first. Stage `-Only Engine -EngineBuild b13494` alongside them for the CUDA 13.5 pair. No global toolkit change. The optional `-ProxyPair Candidate` (LiteLLM 1.114.2 / Headroom 0.46.0) is independent of this decision. The serving pair remains 1.110.2 / 0.45.0.
2. Supply the precise executable, projector, weights, tokenizer, template and CUDA files in [the fixed recipe and SHA-256 list](../../local_stack/poly_profile.py). This uses `D:/MODELS/watson-r43` and checkout-local engine staging. Do not substitute similarly named files. The isolated **base** interpreter behind the staged terminal Python must have the dependencies; the tested versions were Python 3.11.13, Jinja2 3.1.6, Pillow 11.1.0, psutil 7.0.0 and tokenizers 0.22.1. Verify privately with `python -I -c "import jinja2, PIL, psutil, tokenizers"` using that base interpreter. The normal installer does not supply these model assets or edit a shared base Python.
3. With the canonical stack stopped and the assets verified, opt in only by creating the local regular file `.runtime/local-stack/enable-unbound-fast` with exact ASCII bytes `poly.16/pi-v3/150016` followed by one LF, **no BOM or CR**. Never commit it. The next supervised generation can advertise the additional recipe. Start with `.\scripts\windows\Start-LocalModelStack.ps1 -NoUi` and inspect the Deck. Do not use Direct mode or invoke the bridge manually. A selection does not bypass hash checks at load.
4. The launch requires at least 3,709 MiB available RAM and 14,823 MiB free GPU memory. Ready thresholds: 1,536/768 MiB; runtime: 1,280/512 MiB. Shared WDDM usage is capped at 512 MiB with at most 256 MiB growth from ready. If refused, free resources normally and recheck; do not lower guards. No draft, no expert skipping, Q4_0 KV.
5. On **DSH 0.3.0-rc.4**, install the [summary budget](../../plugins/watson-summary-budget/README.md) and [native meter](../../plugins/watson-native-meter/README.md) as local bundles through the plugin manager. Keep their source checkout reachable. Use [the one-shot settings helper](../../plugins/watson-unbound-model-sync/README.md) only under explicit owner review on the verified gateway. Do not install the helper as a persistent bundle or force-load legacy preset overrides. The summary hook narrows the stock 65,536 request to 8,192 on four exact Watson aliases; ordinary chat, unrelated models and truncation handling are unchanged.
6. To return to Classic, wait for an idle slot and select `inkling2-mini-long`. To disable Unbound on future starts, first move dependent chats off it, stop only the verified owned stack while idle, move the marker aside and restart normally. Review the saved DSH entry separately; do not delete settings by stale index. Removing the meter restores the stock display. Removing the summary guard restores the original oversized request on affected RC4 routes.

Separate Balanced and Compact utilities require their own operator assets and evidence. See `WATSON_QWEN_DATA_DIR`, `WATSON_BALANCED_BASE_PYTHON`, `WATSON_BALANCED_CONTEXT_EVIDENCE` and `WATSON_BALANCED_KV_EVIDENCE`. Historical pins may reject a changed checkout and must not be rewritten to simulate qualification. The matched-36 maintenance benchmark needs private inputs; the synthetic vision fixtures do not. Local evidence tests require explicit `WATSON_TEST_LOCAL_EVIDENCE=1` and the real prerequisites. Neither a passing source suite nor a visible preset attests a different host.
