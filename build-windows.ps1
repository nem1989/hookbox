[CmdletBinding()]
param(
    [switch] $InstallTools,
    [switch] $SkipDesktopSmoke,
    [ValidatePattern('^[0-9a-f]{40}$')][string] $SigningCertificateThumbprint,
    [ValidatePattern('^http://[^\s]+$')][string] $TimestampServer
)

$ErrorActionPreference = 'Stop'
if ($TimestampServer -and !$SigningCertificateThumbprint) {
    throw '-TimestampServer requires -SigningCertificateThumbprint.'
}
$root = $PSScriptRoot
$savedPath = $env:Path

function Invoke-Checked {
    param([string] $Program, [string[]] $Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program exited with code $LASTEXITCODE" }
}

function Test-HookboxConfig {
    param([string] $Executable, [string] $Configuration)
    # Piping the output makes PowerShell wait for the Windows GUI executable.
    & $Executable --config $Configuration --check-config | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "$Executable rejected $Configuration with code $LASTEXITCODE" }
}

function Resolve-BuildTool {
    param([string] $Command, [string] $Package, [string] $Directory)
    if (!(Get-Command $Command -CommandType Application -ErrorAction SilentlyContinue)) {
        if (!(Test-Path -LiteralPath (Join-Path $Directory $Command))) {
            if (!$InstallTools) { throw "Install $Package or run the script with -InstallTools." }
            Invoke-Checked 'winget.exe' @('install', '--exact', '--id', $Package, '--source', 'winget') | Out-Host
        }
        $env:Path = "$Directory;$env:Path"
    }
    (Get-Command $Command -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
}

$output = Join-Path $root 'dist\windows'
$stage = Join-Path $root ('dist\build-' + [guid]::NewGuid().ToString('N'))
$bundled = @('powershell', 'python', 'vsphere')
Push-Location -LiteralPath $root
try {
    $go = Resolve-BuildTool 'go.exe' 'GoLang.Go' (Join-Path $env:ProgramFiles 'Go\bin')
    $npm = Resolve-BuildTool 'npm.cmd' 'OpenJS.NodeJS.LTS' (Join-Path $env:ProgramFiles 'nodejs')
    $node = Join-Path (Split-Path -Parent $npm) 'node.exe'
    if (!(Test-Path -LiteralPath $node)) { $node = (Get-Command node.exe -CommandType Application).Source }
    Push-Location web
    try {
        Invoke-Checked $npm @('install', '--no-audit', '--no-fund', '--package-lock=false')
        Invoke-Checked $npm @('run', 'build')
    } finally { Pop-Location }

    $payload = Join-Path $root 'internal/desktop/payload.zip'
    $legacy = Join-Path $output 'Hookbox Manager.exe'
    if (!(Test-Path -LiteralPath $legacy)) { $legacy = Join-Path $root 'dist/windows-legacy-gui/Hookbox Manager.exe' }
    if (!(Test-Path -LiteralPath $legacy)) { $legacy = $null }
    & (Join-Path $root 'deploy/go/build-desktop.ps1') -OutputFile $payload -LegacyManager $legacy
    Invoke-Checked $go @('test', '-count=1', '-timeout=3m', './...')
    Invoke-Checked $go @('test', '-tags', 'hookbox_desktop', './internal/desktop', '-run', '^TestEmbeddedDesktopRuntime$', '-count=1', '-timeout=90s')
    & (Join-Path $root 'deploy/go/sign-windows.test.ps1')
    [void][IO.Directory]::CreateDirectory($stage)
    $exe = Join-Path $stage 'hookbox.exe'
    $updater = Join-Path $stage 'hookbox-update.exe'
    Invoke-Checked $go @('build', '-trimpath', '-tags', 'hookbox_desktop', '-ldflags=-H=windowsgui', '-o', $exe, './cmd/hookbox')
    Invoke-Checked $go @('build', '-trimpath', '-o', $updater, './cmd/hookbox-update')
    if ($SigningCertificateThumbprint) {
        $signing = @{Path = @($exe, $updater); Thumbprint = $SigningCertificateThumbprint}
        if ($TimestampServer) { $signing.TimestampServer = $TimestampServer }
        & (Join-Path $root 'deploy/go/sign-windows.ps1') @signing
    }
    Invoke-Checked $node @('deploy/go/package-plugins.test.mjs')
    Invoke-Checked $node @('deploy/go/package-plugins.mjs', $stage)
    Copy-Item -LiteralPath 'config.example.yaml','LICENSE','deploy/go/README.md' -Destination $stage
    Test-HookboxConfig $exe (Join-Path $stage 'config.example.yaml')
    Invoke-Checked $node @('deploy/go/start-local.test.mjs', $stage, '--expect-gui')
    if (!$SkipDesktopSmoke) {
        Invoke-Checked $node @('deploy/go/start-desktop.test.mjs', $stage)
    } else {
        Write-Host 'Native WebView2 smoke skipped.'
    }
    Invoke-Checked $node @('web/smoke.mjs', $exe)

    [void][IO.Directory]::CreateDirectory($output)
    $active = Join-Path $output 'config.yaml'
    $installedPlugins = Join-Path $output 'plugins'
    $candidatePlugins = Join-Path $stage 'plugins'
    if (Test-Path -LiteralPath $installedPlugins) {
        $pluginRoot = Get-Item -LiteralPath $installedPlugins -Force
        if ($pluginRoot.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Installed plugin directory is a link.' }
    }
    if (Test-Path -LiteralPath $active) {
        $previousPluginDir = $env:HOOKBOX_PLUGIN_DIR
        try {
            if (!$previousPluginDir) {
                if (Test-Path -LiteralPath $installedPlugins -PathType Container) {
                    Get-ChildItem -LiteralPath $installedPlugins -Directory -Force |
                        Where-Object { $_.Name -notin $bundled -and !($_.Attributes -band [IO.FileAttributes]::ReparsePoint) } |
                        ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $candidatePlugins -Recurse }
                }
                $env:HOOKBOX_PLUGIN_DIR = $candidatePlugins
            }
            Test-HookboxConfig $exe $active
        } finally { $env:HOOKBOX_PLUGIN_DIR = $previousPluginDir }
    }

    $backups = @{}
    foreach ($id in $bundled) {
        $package = Join-Path $installedPlugins $id
        if ((Test-Path -LiteralPath $package) -and ((Get-Item -LiteralPath $package -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Installed plugin package is a link: $package"
        }
        foreach ($name in @('plugin.json', 'plugin.wasm', 'provider.exe', 'provider')) {
            $file = Join-Path $package $name
            $backup = $null
            if (Test-Path -LiteralPath $file -PathType Leaf) {
                $backup = Join-Path $stage "$id-$name.backup"
                Copy-Item -LiteralPath $file -Destination $backup
            }
            $backups[$file] = $backup
        }
    }
    $destination = Join-Path $output 'hookbox.exe'
    try {
        Invoke-Checked $node @('deploy/go/package-plugins.mjs', $output, $stage)
        if (Test-Path -LiteralPath $destination) {
            [IO.File]::Replace($exe, $destination, (Join-Path $stage 'previous.exe'))
        } else {
            [IO.File]::Move($exe, $destination)
        }
    } catch {
        foreach ($file in $backups.Keys) {
            if ($backups[$file]) {
                Copy-Item -LiteralPath $backups[$file] -Destination $file -Force
            } elseif (Test-Path -LiteralPath $file -PathType Leaf) {
                Remove-Item -LiteralPath $file -Force
            }
        }
        throw
    }
    Copy-Item -LiteralPath $updater,'docs/plugins.md','config.example.yaml','LICENSE','deploy/go/README.md' -Destination $output -Force
    $obsoleteLauncher = Join-Path $output 'Start Hookbox.cmd'
    if (Test-Path -LiteralPath $obsoleteLauncher -PathType Leaf) {
        Remove-Item -LiteralPath $obsoleteLauncher
    }
    foreach ($name in @('Hookbox Manager.exe', 'WebView2Loader.dll', 'Microsoft.Web.WebView2.Core.xml', 'Microsoft.Web.WebView2.WinForms.xml', 'Microsoft.Web.WebView2.Wpf.xml', 'install-service.ps1')) {
        $obsolete = Join-Path $output $name
        if (Test-Path -LiteralPath $obsolete -PathType Leaf) {
            $legacyDir = Join-Path $root 'dist/windows-legacy-gui'
            [void][IO.Directory]::CreateDirectory($legacyDir)
            $legacyDestination = Join-Path $legacyDir $name
            if (Test-Path -LiteralPath $legacyDestination) {
                $legacyDestination = Join-Path $legacyDir ([guid]::NewGuid().ToString('N') + '-' + $name)
            }
            Move-Item -LiteralPath $obsolete -Destination $legacyDestination
        }
    }
    Write-Host "Windows tests passed. Built $destination"
} finally {
    $env:Path = $savedPath
    Pop-Location
    if (Test-Path -LiteralPath $stage) {
        # Remove only this build's own files, including the replaced executable.
        $resolvedStage = (Resolve-Path -LiteralPath $stage).Path
        $distDir = (Resolve-Path -LiteralPath (Join-Path $root 'dist')).Path
        if ([IO.Path]::GetDirectoryName($resolvedStage) -eq $distDir -and [IO.Path]::GetFileName($resolvedStage) -match '^build-[a-f0-9]{32}$') {
            Remove-Item -LiteralPath $resolvedStage -Recurse -Force
        }
    }
}
