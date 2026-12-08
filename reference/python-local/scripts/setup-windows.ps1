# The batch entry point has no GOTO labels and works with source ZIP LF endings.
$SetupArguments = @($args)
$ErrorActionPreference = 'Stop'

function Show-Usage {
    Write-Host 'Usage: setup-windows.bat [--dev | --help]'
}

if ($SetupArguments.Count -gt 1) { Show-Usage; exit 2 }
$Requirements = 'requirements.txt'
if ($SetupArguments.Count -eq 1) {
    switch ($SetupArguments[0]) {
        '--help' {
            Show-Usage
            Write-Host 'Creates or updates .venv and initializes config.yaml only when missing.'
            Write-Host 'Set HOOKBOX_PYTHON to choose Python 3.11+ for a new virtual environment.'
            exit 0
        }
        '--dev' { $Requirements = 'requirements-dev.txt' }
        default { Show-Usage; exit 2 }
    }
}

$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONNOUSERSITE = '1'
$env:PYTHONSAFEPATH = '1'
Remove-Item Env:PYTHONHOME,Env:PYTHONPATH -ErrorAction SilentlyContinue

function Invoke-CheckedPython([string]$Executable, [string[]]$Arguments) {
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Error: Hookbox setup failed with exit code $LASTEXITCODE. Existing configuration was not replaced."
        exit $LASTEXITCODE
    }
}

try {
    $ProjectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
    $VenvDirectory = Join-Path $ProjectRoot '.venv'
    $VenvPython = Join-Path $VenvDirectory 'Scripts\python.exe'
    foreach ($name in @('main.py', 'hookbox\config.py', 'scripts\initialize-config.py', $Requirements)) {
        if (-not (Test-Path -LiteralPath (Join-Path $ProjectRoot $name) -PathType Leaf)) {
            throw "Required Hookbox source files are missing from $ProjectRoot."
        }
    }

    # Do not execute Python through an environment redirected to another tree.
    foreach ($path in @($VenvDirectory, (Join-Path $VenvDirectory 'Scripts'), $VenvPython)) {
        $item = Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
        if ($null -ne $item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Virtual environment paths must not be links or reparse points.'
        }
    }
    $existing = Get-Item -LiteralPath $VenvDirectory -Force -ErrorAction SilentlyContinue
    if ($null -ne $existing -and -not $existing.PSIsContainer) {
        throw 'The .venv path must be a directory.'
    }
    if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
        if ($null -ne $existing) {
            throw '.venv already exists but its Python is missing. Rename or repair it before retrying.'
        }
        $Bootstrap = $env:HOOKBOX_PYTHON
        $BootstrapArguments = @()
        $VersionCode = 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'
        if ($Bootstrap) {
            & $Bootstrap -c $VersionCode
            if ($LASTEXITCODE -ne 0) { throw 'The selected Python cannot run or is older than 3.11. Check HOOKBOX_PYTHON.' }
        }
        else {
            $launcher = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue
            if ($null -ne $launcher) {
                & $launcher.Source -3 -c $VersionCode
                if ($LASTEXITCODE -eq 0) {
                    $Bootstrap = $launcher.Source
                    $BootstrapArguments = @('-3')
                }
            }
            if (-not $Bootstrap) {
                $python = Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue
                if ($null -eq $python) {
                    throw 'Python 3.11 or newer was not found. Install Python or set HOOKBOX_PYTHON to python.exe.'
                }
                $Bootstrap = $python.Source
                & $Bootstrap -c $VersionCode
                if ($LASTEXITCODE -ne 0) { throw 'The selected Python is older than 3.11 or cannot be started.' }
            }
        }
        Write-Host "Creating virtual environment in $VenvDirectory..."
        Invoke-CheckedPython $Bootstrap ($BootstrapArguments + @('-m', 'venv', $VenvDirectory))
    }

    & $VenvPython -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) and sys.prefix != sys.base_prefix else 1)'
    if ($LASTEXITCODE -ne 0) {
        throw '.venv must be a working Python 3.11+ virtual environment. Rename or repair it before retrying.'
    }
    Push-Location -LiteralPath $ProjectRoot
    try {
        Write-Host "Installing Hookbox dependencies from $Requirements..."
        Invoke-CheckedPython $VenvPython @('-m', 'pip', 'install', '--upgrade', '--requirement', (Join-Path $ProjectRoot $Requirements))
        Invoke-CheckedPython $VenvPython @('-m', 'pip', 'check')
        Invoke-CheckedPython $VenvPython @('-I', (Join-Path $ProjectRoot 'scripts\initialize-config.py'))
        Invoke-CheckedPython $VenvPython @((Join-Path $ProjectRoot 'main.py'), '--config', (Join-Path $ProjectRoot 'config.yaml'), '--check-config')
    }
    finally { Pop-Location }
    Write-Host 'Hookbox is ready. No service was registered or started.'
    Write-Host ('Start: "{0}" "{1}" --config "{2}"' -f $VenvPython, (Join-Path $ProjectRoot 'main.py'), (Join-Path $ProjectRoot 'config.yaml'))
    Write-Host 'Open /admin after starting the server. First startup creates data/.hookbox-admin-password beside the default database.'
    exit 0
}
catch {
    Write-Host ('Error: ' + $_.Exception.Message)
    exit 2
}
