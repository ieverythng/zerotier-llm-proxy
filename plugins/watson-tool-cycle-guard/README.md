# Watson tool cycle guard — fixture only

Source-only fixture, not a production plugin or registry release. Host-only advisory for DSH **0.2.2-rc.5**. Empty configuration registers no hooks. To exercise it in a detached harness, pass the fixture root's exact `sessionId` and absolute `cwd` to `apply`; both must match the live agent's unseeded, non-child session header. No case folding, path-prefix matches, or session-store lookups. This package registers no tools and does not monitor generic workspace reads.

Only the synthetic `watson_guard_fixture_read` contract is recognized: `arguments.target` is `A` or `B`, and the successful structured value is a nonempty revision string of at most 128 UTF-16 code units. Six consecutive successful observations of two alternating, unchanged targets (ABABAB or BABABA) produce one fixed advisory per turn at the next continuation step. Narration and rendered content are ignored. A changed revision no longer matches the old cycle; failures, unrelated tools, and fresh claimed input break the window. A successful `run_code` envelope with observed subcalls is not counted twice. One-sided repeated reads never qualify. The warning is advice; intentional repetition can continue. PTC is evaluated after the program yields back to the next step, not inside a still-running program.

The optional `dominantSignature: true` mode also recognizes fixture target `C`. It advises when one unchanged target/revision occurs at least 10 times in the last 24 qualifying reads spanning all three targets, without requiring a contiguous repeating motif. This synthetic threshold was not tuned against real traces. Both modes share the one-notice-per-turn limit.

The post hook passes through `next()`. Only the registry's final outcome is counted, once per execution object. State is weakly keyed by live agent, reinitialized on a new turn, and bounded to six keyed digests (24 with dominant mode) and at most sixteen parent tokens per agent. No arguments, tool responses, paths from tool calls, or narration are retained or logged. The fixed notice can enter normal DSH history through the admitted `agent/pre-step` decision. The guard does not deny or cancel calls, change tool or model limits, write session records itself, or reopen a concluded batch. Hard stop is deliberately not implemented: the installed pre-step rejection contract consumes claimed input, and a safe stop with preserved steering was not validated. No localization or artwork: this is a non-installed validation fixture, not a production package.

## Installed source contract (0.2.2-rc.5)

Paths below are relative to the installed `@deepseek-ai` package directory inside `app.asar`; the package version was checked in `dsh/package.json:2–4`.

- `dsh-tools/src/events.ts:30–49`, `dsh-tools/src/pipeline.ts:343–395,494–532`: normalized `tools/post-execute` waterfall followed by the authoritative frozen `tools/result` emit, including finalization and cancellation.
- `dsh-tool-executor-ptc/src/index.ts:39–44,60–62`, `dsh-tool-executor-ptc/src/ptc.ts:519–530,594–622`: the installed PTC executor routes nested bindings through the shared tool pipeline, with the original agent and the parent token.
- `dsh-agent/src/runtime-types.ts:320–329,339–351`, `dsh-agent-loop/src/agent.ts:289–318,350–367,590–603`: claimed steering, pre-step preservation, and ordinary tool continuation vs. concluded batch.
- `dsh-session/src/index.ts:97–137,574`, `dsh-llm/src/message.ts:103–115,138–164,241–249`: header identity and standard user-message shape.

## Detached red/green check (Windows PowerShell)

Uses the installed Electron/ASAR runtime and actual Cordis dispatcher, `ToolExecutionPipeline`, and `PtcExecutor`. The test supplies in-memory tool and session-shaped stubs and a fake PTC runtime that invokes the actual executor's nested bindings; no guest code, profile, real session, provider, or GPU is involved. `agent/pre-step` uses installed dispatch with a fixture terminal decision, not a full model turn or desktop installation.

```powershell
$f = (Resolve-Path -LiteralPath plugins/watson-tool-cycle-guard/guard.test.cjs).Path
foreach ($stock in @('1', '0')) {
  $s = [Diagnostics.ProcessStartInfo]::new($env:DSH_NODE_EXECUTABLE)
  $s.Arguments = '"' + $f + '"'
  $s.UseShellExecute = $false
  $s.RedirectStandardOutput = $true
  $s.RedirectStandardError = $true
  $s.EnvironmentVariables['ELECTRON_RUN_AS_NODE'] = '1'
  $s.EnvironmentVariables['WATSON_GUARD_STOCK'] = $stock
  $p = [Diagnostics.Process]::Start($s)
  $err = $p.StandardError.ReadToEndAsync()
  $p.StandardOutput.ReadToEnd()
  $p.WaitForExit()
  $err.Result
  if ($p.ExitCode -ne [int]$stock) { throw "Unexpected exit $($p.ExitCode)" }
}
```

Stock fails at the missing warning in the native, mixed PTC, post-steering, and nonperiodic dominant traces (the three negative controls pass). Candidate passes all seven checks, including opt-out and changed-revision controls for the optional advisory. Neither run validates live loader activation, the actual PTC guest sandbox, or model compliance with the advisory.
