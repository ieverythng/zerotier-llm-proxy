# Worktree entry point. Resolve the installed runtime separately from the UI code.
[CmdletBinding(DefaultParameterSetName='Terminal')]
param(
    [Parameter(ParameterSetName='Browser', Mandatory)][switch]$Browser,
    [Parameter(ParameterSetName='Export', Mandatory)][switch]$Export,
    [Parameter(ParameterSetName='Watch', Mandatory)][switch]$Watch,
    [Parameter(ParameterSetName='ProfilePreview', Mandatory)][string]$PreviewProfile,
    [Parameter(ParameterSetName='Deck', Mandatory)][switch]$RelayDeck,
    [Parameter(ParameterSetName='Deck')][switch]$Compare,
    [Parameter(ParameterSetName='Deck')][string]$Profile = 'watson',
    [Parameter(ParameterSetName='ProfilePreview')][Parameter(ParameterSetName='Deck')][string]$Catalog,
    [Parameter(ParameterSetName='ProfilePreview')][Parameter(ParameterSetName='Deck')][switch]$Personal,
    [Parameter(ParameterSetName='ProfilePreview')][Parameter(ParameterSetName='Deck')][string]$Preset,
    [Parameter(ParameterSetName='ProfilePreview')][Parameter(ParameterSetName='Deck')][string]$RepositoryId,
    [Parameter(ParameterSetName='BalancedServe', Mandatory)][switch]$BalancedServe,
    [Parameter(ParameterSetName='BalancedServe')][switch]$MixedPlacement,
    [Parameter(ParameterSetName='BalancedStatus', Mandatory)][switch]$BalancedStatus,
    [Parameter(ParameterSetName='BalancedStop', Mandatory)][switch]$BalancedStop,
    [Parameter(ParameterSetName='CompactServe', Mandatory)][switch]$CompactServe,
    [Parameter(ParameterSetName='CompactStatus', Mandatory)][switch]$CompactStatus,
    [Parameter(ParameterSetName='CompactPreflight', Mandatory)][switch]$CompactPreflight,
    [Parameter(ParameterSetName='CompactStop', Mandatory)][switch]$CompactStop,
    [Parameter(ParameterSetName='CompactStop', Mandatory)][guid]$Generation,
    [Parameter(ParameterSetName='CivilianQwen4', Mandatory)][switch]$CivilianQwen4,
    [Parameter(ParameterSetName='CivilianQwen4')][switch]$CivilianVision,
    [Parameter(ParameterSetName='Terminal')][Parameter(ParameterSetName='Deck')][switch]$Snapshot
)
$ErrorActionPreference = 'Stop'
$common = git -C $PSScriptRoot rev-parse --path-format=absolute --git-common-dir
if ($LASTEXITCODE -ne 0 -or -not $common) { throw 'Cannot locate the canonical Watson checkout.' }
$canonical = Split-Path -Parent $common
$python = Join-Path $canonical '.runtime\local-model-deps\tui-rich15.0.0\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw "Watson's staged interpreter is missing: $python" }
$state = Join-Path $canonical '.runtime\local-stack'
if ($Personal -and $Catalog) { throw 'Choose either -Personal or -Catalog, not both.' }
if ($Catalog) { $Catalog = (Resolve-Path -LiteralPath $Catalog).ProviderPath }
$aux = Join-Path $PSScriptRoot 'artifacts\qwen4-civilian'
Push-Location -LiteralPath $PSScriptRoot
try {
    if ($RelayDeck -or $PSCmdlet.ParameterSetName -eq 'ProfilePreview') {
        if ($RelayDeck) {
            $deckArgs = @('-B', '-m', 'local_stack.civilian_deck', '--runtime-root', $canonical, '--profile', $Profile)
            if ($Snapshot) { $deckArgs += '--snapshot' }
            if ($Compare) { $deckArgs += '--compare' }
            if ($Personal) { $deckArgs += '--personal' }
        } else {
            $deckArgs = @('-B', '-m', 'local_stack.civilian_profiles', $PreviewProfile)
            if ($Personal) { $deckArgs += @('--personal-runtime', $canonical) }
        }
        if ($Catalog) { $deckArgs += @('--catalog', $Catalog) }
        if ($Preset) { $deckArgs += @('--preset', $Preset) }
        if ($RepositoryId) { $deckArgs += @('--repository', $RepositoryId) }
        & $python @deckArgs
    } elseif ($CompactServe -or $CompactStatus -or $CompactPreflight -or $CompactStop) {
        $compactArgs = @('status')
        if ($CompactPreflight) { $compactArgs = @('preflight') }
        if ($CompactServe) { $compactArgs = @('start') }
        if ($CompactStop) { $compactArgs = @('stop', '--generation', $Generation.ToString()) }
        & $python -I -B (Join-Path $aux 'compact_serve.py') @compactArgs
    } elseif ($BalancedServe -or $BalancedStatus -or $BalancedStop) {
        $action = if ($BalancedServe) { 'start' } elseif ($BalancedStop) { 'stop' } else { 'status' }
        $balancedArgs = @($action)
        if ($MixedPlacement) { $balancedArgs += '--mixed-placement' }
        & $python -I -B (Join-Path $aux 'balanced_serve.py') @balancedArgs
    } elseif ($CivilianQwen4) {
        $civilianArgs = @('-B', (Join-Path $aux 'tui.py'))
        if ($CivilianVision) { $civilianArgs += '--vision' }
        & $python @civilianArgs
    } elseif ($Browser) {
        & $python -B -m local_stack.observatory --state-dir $state
    } elseif ($Export -or $Watch) {
        $exportArgs = @('--canonical-root', $canonical, '--directory', (Join-Path $PSScriptRoot '.runtime\observatory'))
        if ($Watch) { $exportArgs += '--watch' }
        & $python -B -m local_stack.observatory_export @exportArgs
    } else {
        $uiArgs = @('--runtime-root', $canonical, '--state-dir', $state, '--registry', (Join-Path $canonical 'config\models.json'))
        if ($Snapshot) { $uiArgs += '--snapshot' }
        & $python -B -m local_stack ui @uiArgs
    }
    $result = $LASTEXITCODE
} finally { Pop-Location }
exit $result
