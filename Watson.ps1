# Worktree entry point. Resolve the installed runtime separately from the UI code.
[CmdletBinding(DefaultParameterSetName='Terminal')]
param(
    [Parameter(ParameterSetName='Browser', Mandatory)][switch]$Browser,
    [Parameter(ParameterSetName='Export', Mandatory)][switch]$Export,
    [Parameter(ParameterSetName='Watch', Mandatory)][switch]$Watch,
    [Parameter(ParameterSetName='Terminal')][switch]$Snapshot
)
$ErrorActionPreference = 'Stop'
$common = git -C $PSScriptRoot rev-parse --path-format=absolute --git-common-dir
if ($LASTEXITCODE -ne 0 -or -not $common) { throw 'Cannot locate the canonical Watson checkout.' }
$canonical = Split-Path -Parent $common
$python = Join-Path $canonical '.runtime\local-model-deps\tui-rich15.0.0\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw "Watson's staged interpreter is missing: $python" }
$state = Join-Path $canonical '.runtime\local-stack'
Push-Location -LiteralPath $PSScriptRoot
try {
    if ($Browser) {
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
