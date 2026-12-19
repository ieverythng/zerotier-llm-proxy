# ZeroTier LLM Proxy

Serve local LLM inference over a [ZeroTier](https://www.zerotier.com/) overlay network via an OpenAI-compatible API, with optional GPT-5 Oracle access.

## Architecture at a Glance

```
Windows Host (GPU)                    WSL (Orchestration)
┌──────────────┐                      ┌──────────────┐
│  llama.cpp   │:8080                 │  Hermes      │:8001
│  (Qwen3.8)   │───┐                  │  Gateway     │
└──────────────┘   │                  └──────────────┘
                   ▼
            ┌──────────────┐          ┌──────────────┐
            │  LiteLLM     │:4000    │ webchat2api  │:9000
            │  Proxy       │         │ (GPT-5)      │
            └──────┬───────┘         └──────────────┘
                   │
                   ▼
        ┌──────────────────────┐
        │  ZeroTier Network    │
        │  10.88.x.x:4000     │
        └──────────────────────┘
```

**Full architecture diagram:** [docs/architecture/zerotier-llm-proxy-architecture.html](docs/architecture/zerotier-llm-proxy-architecture.html)

## Lucebox/DFlash Pilot

Lucebox/DFlash preserves the ZeroTier/LiteLLM access pattern, but is not the
recommended production backend on the installed 16GB GPU. Its documented
Qwen3.6 target-plus-draft setup requires at least 22GB VRAM. The launchers
therefore block unsafe defaults unless an explicit experimental override is
used.

```powershell
# Experimental low-VRAM profile, 65k context
.\scripts\windows\Start-Lucebox65kStack.ps1

# Experimental maximum-context profile (requires explicit low-VRAM override)
.\scripts\windows\Start-Lucebox128kStack.ps1

# Stop Lucebox/DFlash, compatibility proxy, and LiteLLM
.\scripts\windows\Stop-LuceboxStack.ps1
```

Current endpoints when running:

| Service | ZeroTier |
|---------|----------|
| DFlash compatibility proxy | `http://<watson-zerotier-ip>:18080/v1` |
| LiteLLM / Hermes | `http://<watson-zerotier-ip>:4000/v1` |

Current measured recommendation: use llama.cpp with the Qwen3.8 IQ3_S GGUF for
normal Hermes/Codex work. The canonical model name is `qwen3.8`; LiteLLM also
preserves the historical `qwen36-turbo-hermes` aliases. See the
[benchmark suite](docs/reports/local-llm-benchmark-suite-2026-06-19.md) for measured
prefill, decode, compatibility, and memory findings.

## Context Management POC

[Headroom](docs/headroom-hermes-poc.md) runs as the default local proxy between
Hermes and LiteLLM. It targets tool-output and history growth and does not
replace the model backend.
See the [HTML operational guide](docs/headroom-hermes-integration.html) for the
runtime architecture, scripts, cutover, and rollback procedure.

## Watson Local: Saluki and Inkling

**Watson Observatory**, the Windows terminal selector, manages one GPU model at a time. Both models can
be registered in DeepSeek Harness (DSH); a request for a different model loads
it only after the existing request finishes. Busy requests return a conflict
rather than interrupting work. This stack is loopback-only and separate from
Hermes, ZeroTier and the legacy Watson launchers below.

**Optional: [Inkling Unbound Fast · PolyStrata](docs/knowledge/inkling-unbound-fast-r43.md)**
appears first in the Watson tab of Relay Deck. It is a separately staged,
supervised Windows recipe, not a change to the Classic default. The guide
covers the 90K comparison, the 150K allocation, DSH summary limits, the
native decode/KV meter and how to opt out.

```powershell
# Stage isolated Python dependencies and the Inkling 150K / 100K vision engine
.\scripts\windows\Install-LocalModelRuntime.ps1 -EngineBuild b12651
# Stage the separate engine for the optional short Inkling profile
.\scripts\windows\Install-LocalModelRuntime.ps1 -Only Engine -EngineBuild b12633
# Open the keyboard-driven selector; choose a profile and press Enter to start
.\scripts\windows\Start-LocalModelStack.ps1
```

The installer does not fetch GGUF models, projectors, or Saluki's separate
[llama.cpp b11433 CUDA 13.4 build](https://github.com/ggml-org/llama.cpp/releases/tag/b11433).
Place those artifacts at the paths in [the model registry](config/models.json),
or set the registry paths to your verified copies before selecting a profile.

The selector shows live RAM/VRAM, loaded and configured context, tested presets,
and [request flow with observed and inferred activity](docs/local-model-request-flow.md).
See the [terminal guide](docs/local-model-launcher-tui.md) and the
[DSH provider registration](docs/dsh-local-models.md). Saluki retains its
150,016-token allocation. The main Inkling profile supports **150,016-token
native text + vision** on b12651, with CPU projection, GPU KV, and an explicit
512 MiB / 1.25 GiB experimental admission policy. The **100,096 vision fallback** retains the
normal 2,048 MiB / 2 GiB policy; the short b12633 profile is unchanged.
Allocation includes input, images and output; the main output ceiling is 10,000
(default 4,096 if omitted). **B → 3** runs a guarded seven-case vision/text quick
check, and **V** shows historical qualification evidence. See the
[150K qualification and rollout](<docs/reports/watson-inkling-150k-2026-11-25.md>).

Isolated route: `127.0.0.1:4141/v1` → Headroom `18083` → LiteLLM `18082` →
llama.cpp `18081`. It supports OpenAI Chat Completions, not Responses; Headroom
runs without the legacy shared memory store, and the existing Hermes/ZeroTier
stack is not modified. For an explicitly authorized ZeroTier client, the separate
[opt-in, single-peer inference relay](docs/watson-zerotier-relay.md) forwards only
model listing and chat; the gateway and its control endpoints stay on loopback.
Use `-NoUi` to start it noninteractively, `-Serve` to keep
supervision in the foreground, or `-Direct` to diagnose without the proxies.
The launcher refuses to start while a legacy llama listener occupies port 8080.

## Quick Start: Legacy Watson/Hermes

### Start Everything (One Command)

```powershell
.\scripts\windows\Start-WatsonStack.ps1
```

This launches:
1. **llama.cpp** — Qwen3.8 IQ3_S on port 8080 (100,096-token allocation by default)
2. **LiteLLM Proxy** — OpenAI-compatible API on port 4000
3. **Headroom** — context/memory proxy on port 8787

The GPT-5 Oracle (`webchat2api`) is opt-in; add `-EnableOracle` when you need it.

The Qwen3.8 default is pinned to the verified official CUDA 13.3 build at
`C:\Users\Admin\PROJECTS\llama-b10621-win-cuda133`. Startup checks the loaded
executable identity and performs two bounded coherence probes before bringing
up the proxy. The older TurboQuant launcher remains available only when an
explicit non-default launcher is supplied.

### Options

```powershell
# Skip Oracle (llama.cpp + LiteLLM + Headroom only)
.\scripts\windows\Start-WatsonStack.ps1

# Custom model
.\scripts\windows\Start-WatsonStack.ps1 `
  -Model qwopus-3.6-27b `
  -ModelPath "D:\MODELS\Qwopus-VL-3.6-27B-Q3_K_M\Qwopus3.6-27B-v2-Q3_K_M.gguf"

# Skip llama.cpp startup (already running)
.\scripts\windows\Start-WatsonStack.ps1 -SkipLlamaStart
```

### Codex CLI profile

Install the repo-owned local provider, profile, and model catalog. The installer
reads the context window from live llama.cpp metadata and does not change the
default hosted model:

```powershell
.\scripts\windows\Install-CodexQwen38WatsonProfile.ps1
codex exec --profile qwen38-watson "Say hello"
```

The local catalog entry deliberately uses standard Responses transport
(`use_responses_lite=false`) and remains visible in API-key mode
(`supported_in_api=true`). Responses Lite is an OpenAI-hosted contract that
moves tools into an `additional_tools` input item; standard llama.cpp and Ollama
Responses endpoints expect top-level tools instead.

### Codex/ChatGPT desktop app

The desktop app uses one provider route for a running instance. The Watson
integration follows Ollama's model-router design: one loopback route sends only
`qwen3.8` to LiteLLM and forwards bundled models to the native ChatGPT Codex
backend. Install the Watson-enabled shortcut with:

```powershell
.\scripts\windows\Install-CodexWatsonShortcut.ps1
```

The `Codex - Watson Enabled` desktop shortcut defaults to GPT-5.6 and retains
the bundled hosted model picker while adding Qwen3.8. Watson runs through
LiteLLM on port 4000; the loopback-only selector listens on port 4010. The app
shortcut creates a fresh `config.before-watson-router.toml` recovery copy before
atomically installing the catalog and route into `~/.codex/config.toml`. Close
an already-running Codex window before using the shortcut because the model
catalog is loaded at startup. Restore the exact pre-Watson configuration with:

```powershell
.\scripts\windows\Set-CodexDesktopWatson.ps1 `
  -CodexHome "$env:USERPROFILE\.codex" -Restore
```

The router accepts loopback traffic only and strips ChatGPT credentials before
forwarding Qwen requests to LiteLLM. Hosted model requests retain their native
ChatGPT account route.

Headroom remains correct for Hermes chat traffic, but Codex's full Responses
request currently fails through Headroom while the same request passes through
LiteLLM. The desktop shortcut therefore uses the proven LiteLLM route.

### Ollama fallback

The repository includes an import recipe at
`config/ollama/Qwen3.8.Modelfile`. Use Windows Ollama 0.24 or newer; do not leave
an older WSL server bound to port 11434 because the Windows client will silently
talk to that server. Import with:

```powershell
ollama create qwen3.8-watson -f .\config\ollama\Qwen3.8.Modelfile
```

On Windows Ollama 0.34.0 this GGUF imports and its `qwen35` architecture loads,
but the bundled runner currently terminates the request at inference start and
returns HTTP 500. Treat it as a staged fallback until the `/api/chat` gate below
passes; do not route the app to it merely because `ollama create` succeeded.
Once a compatible runner is available, launch the supported integration with
`ollama launch chatgpt --model qwen3.8-watson`.

The equivalent Codex CLI route is:

```powershell
codex --oss --local-provider ollama -m qwen3.8-watson:latest "Say hello"
```

Do not treat a successful `ollama create` alone as proof of readiness; always
run an actual `/api/chat` request and check the Ollama service log for runner
load errors.

## Endpoints

| Service | Local | ZeroTier |
|---------|-------|----------|
| llama.cpp | `http://127.0.0.1:8080/v1` | — |
| LiteLLM Proxy | `http://127.0.0.1:4000/v1` | `http://<watson-zerotier-ip>:4000/v1` |
| webchat2api (Oracle) | `http://127.0.0.1:9000/v1` | — |

## GPT-5 Oracle (webchat2api)

The Oracle provides access to GPT-5 models via a ChatGPT Plus session proxy.

### Available Models
- `gpt-5` — Standard GPT-5
- `gpt-5-5` — GPT-5.5
- `gpt-5-5-thinking` — GPT-5.5 with extended reasoning (default)

### Usage from Hermes

```bash
# Via the ask-gpt5.sh script
bash /home/juanbeck/Watson/scripts/ask-gpt5.sh "Your question" gpt-5-5-thinking
```

### Token Refresh

When OpenAI revokes your access token (you'll see `密钥无效或已失效`):

```powershell
.\scripts\windows\Refresh-ChatGPTToken.ps1 -RestartProxy
```

This script:
1. Attempts to extract your `__Secure-access_token` from Chrome/Edge cookies
2. Updates `webchat2api/data/accounts.json` with the new token
3. Restarts the webchat2api proxy

**Manual fallback:** If automatic extraction fails, the script will prompt you to paste the token from browser DevTools (Application → Cookies → `__Secure-access_token`).

### Oracle Limitations

- **Text-only** — No function calling, no tool use, no image input
- **Rate limited** — ~50 messages per 8-hour window (ChatGPT Plus)
- **Token rotation** — OpenAI periodically revokes access tokens; refresh required
- **ToS risk** — Automated usage of ChatGPT Plus session may violate Terms of Service

For tasks requiring tool calling, use **Codex delegation** instead (configured as the default delegation provider in Hermes).

## Codex Delegation

Hermes Agent uses OpenAI Codex CLI (OAuth) for delegated coding tasks:
- Full function calling and tool use
- Terminal execution capabilities
- No token revocation issues

Configured in `~/.hermes/config.yaml`:
```yaml
delegation:
  model: codex
  provider: openai-codex
```

## Model Swap

To load a different model (e.g., for benchmarking):

```powershell
# Stop current server
.\llama-cpp-server\scripts\stop_llama_server.ps1

# Start the canonical Watson stack with a custom model
.\scripts\windows\Start-WatsonStack.ps1 `
  -Model custom-model `
  -ModelPath "D:\MODELS\path\to\model.gguf"
```

For the legacy Qwen3.6 TurboQuant/MTP experiments only, use the explicit
compatibility wrapper and its matching profile:

```powershell
.\llama-cpp-server\scripts\start_turbo_hermes.ps1 `
  -Profile hermes-qwen36-64k `
  -ModelPath "D:\MODELS\path\to\model.gguf"
```

## Scripts Reference

### Windows Scripts (`scripts/windows/`)

| Script | Purpose |
|--------|---------|
| `Start-WatsonStack.ps1` | Canonical generic startup: llama.cpp + LiteLLM + Headroom + optional Oracle |
| `Watch-WatsonTraffic.ps1` | Passive live GPU, llama slot, service, and caller/route monitor |
| `Start-Lucebox65kStack.ps1` | Lucebox/DFlash + proxy + LiteLLM, recommended 65k context profile |
| `Start-Lucebox128kStack.ps1` | Lucebox/DFlash + proxy + LiteLLM, experimental 128k context profile |
| `Start-LuceboxZeroTierStack.ps1` | Parameterized Lucebox/DFlash stack launcher |
| `Stop-LuceboxStack.ps1` | Stop Lucebox/DFlash, compatibility proxy, and LiteLLM |
| `Benchmark-LocalLlmEndpoint.ps1` | Benchmark OpenAI-compatible local LLM endpoints |
| `Start-Qwen36LiteLLM.ps1` | LiteLLM proxy only |
| `Refresh-ChatGPTToken.ps1` | Extract browser token, update accounts.json |
| `Switch-Qwen36ContextMode.ps1` | Switch between context size profiles |
| `Test-Qwen36ContextMode.ps1` | Test current context configuration |
| `Measure-Qwen36ProxyThroughput.ps1` | Benchmark throughput metrics |
| `Invoke-QwenContextSweep.ps1` | Sweep test across context sizes |
| `Compare-QwenSweepResults.ps1` | Compare benchmark results |

To see whether GPU activity is real inference and which process or remote host
is connected to each layer, run the passive traffic monitor in another terminal:

```powershell
.\scripts\windows\Watch-WatsonTraffic.ps1
```

It polls llama.cpp `/slots` and Windows TCP state. It deliberately does not call
LiteLLM `/health`, because that endpoint performs a real upstream model probe.
The display redraws as one width-bounded frame and switches to a stacked layout
in narrow terminals. Preview that layout without a running stack with:

```powershell
.\scripts\windows\Watch-WatsonTraffic.ps1 -Demo -Once -NoClear -FrameWidth 72
```

The normal launcher also performs two bounded coherence generations after
llama.cpp starts; use `-SkipCoherenceCheck` only when a quiet startup is more
important than validating model output.

## Project Structure

```
zerotier-llm-proxy/
├── config/server/litellm-config.yaml    # LiteLLM backend config
├── docs/architecture/                   # Architecture documentation
├── scripts/windows/                     # PowerShell scripts
└── README.md                            # This file
```

## Requirements

- **Windows host** with NVIDIA GPU (CUDA)
- **WSL 2** with Ubuntu
- **Python 3.11+** in WSL (for webchat2api)
- **PowerShell 5+** on Windows
- **ZeroTier** installed and connected to network `3b19b3a716937e29`

## Baseline Performance

Qwen3.6 TurboQuant Hermes 27B (Q3_K_M):

| Context | Throughput | TTFT |
|---------|-----------|------|
| Short (500 tok) | 42.7 tok/s | 0.93s |
| Medium (2K ctx) | 25.9 tok/s | 2.89s |
| Long (8K ctx) | 8.9 tok/s | 8.89s |
