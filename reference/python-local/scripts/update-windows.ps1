#Requires -Version 5.1
[CmdletBinding()]
param([Parameter(ValueFromRemainingArguments = $true)][string[]]$UpdaterArguments)

$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONNOUSERSITE = '1'
$env:PYTHONSAFEPATH = '1'
Remove-Item Env:PYTHONHOME, Env:PYTHONPATH -ErrorAction SilentlyContinue

try {
    $prefixArguments = @()
    if ($env:HOOKBOX_PYTHON) {
        $pythonExecutable = $env:HOOKBOX_PYTHON
    }
    elseif (Get-Command py -CommandType Application -ErrorAction SilentlyContinue) {
        $pythonExecutable = (Get-Command py -CommandType Application).Source
        $prefixArguments = @('-3')
    }
    elseif (Get-Command python -CommandType Application -ErrorAction SilentlyContinue) {
        $pythonExecutable = (Get-Command python -CommandType Application).Source
    }
    else {
        throw 'Install base Python 3.11+ or set HOOKBOX_PYTHON to its executable.'
    }
    & $pythonExecutable @prefixArguments -I (Join-Path $PSScriptRoot 'update.py') @UpdaterArguments
    exit $LASTEXITCODE
}
catch {
    Write-Error "Updater could not start: $($_.Exception.Message)"
    exit 2
}
