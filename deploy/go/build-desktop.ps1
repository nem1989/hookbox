[CmdletBinding()]
param(
    [Parameter(Mandatory)][string] $OutputFile,
    [string] $LegacyManager
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
$destination = [IO.Path]::GetFullPath($OutputFile)
$payload = Join-Path ([IO.Path]::GetTempPath()) ('hookbox-desktop-' + [guid]::NewGuid().ToString('N'))
$stagedZip = $destination + '.' + [guid]::NewGuid().ToString('N') + '.tmp'
$backupZip = $stagedZip + '.bak'
try {
    [void][IO.Directory]::CreateDirectory($payload)
    [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($destination))
    $dotnet = Join-Path $env:ProgramFiles 'dotnet/dotnet.exe'
    if (!(Test-Path -LiteralPath $dotnet)) {
        $dotnet = (Get-Command dotnet.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
    }
    if ($dotnet -and (& $dotnet --list-sdks | Where-Object { $_ -match '^10\.' })) {
        & $dotnet publish (Join-Path $root 'manager/HookboxManager.csproj') -c Release -r win-x64 --self-contained true -p:PublishSingleFile=true -p:IncludeNativeLibrariesForSelfExtract=true -p:DebugType=None -o $payload
        if ($LASTEXITCODE) { throw "dotnet publish exited with code $LASTEXITCODE" }
    } else {
        $localBuilder = Join-Path $root 'manager/build-local.ps1'
        $pwsh = (Get-Command pwsh.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
        if (!$pwsh) { throw 'Install the .NET 10 SDK or use the local desktop builder from PowerShell 7.' }
        $arguments = @('-NoProfile', '-File', $localBuilder, '-OutputDirectory', $payload)
        if ($LegacyManager) { $arguments += @('-LegacyExecutable', $LegacyManager) }
        & $pwsh @arguments
        if ($LASTEXITCODE) { throw "Local desktop build exited with code $LASTEXITCODE" }
    }
    $desktopExe = Join-Path $payload 'HookboxDesktop.exe'
    $desktopDll = Join-Path $payload 'HookboxDesktop.dll'
    $runtimeConfig = Join-Path $payload 'HookboxDesktop.runtimeconfig.json'
    $portableDotnet = Join-Path $payload 'dotnet/dotnet.exe'
    if (!(Test-Path -LiteralPath $desktopExe -PathType Leaf) -and
        (!(Test-Path -LiteralPath $desktopDll -PathType Leaf) -or
         !(Test-Path -LiteralPath $runtimeConfig -PathType Leaf) -or
         !(Test-Path -LiteralPath $portableDotnet -PathType Leaf))) {
        throw 'The desktop payload requires a self-contained executable or an application with a bundled runtime.'
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::CreateFromDirectory($payload, $stagedZip, [IO.Compression.CompressionLevel]::Optimal, $false)
    if (Test-Path -LiteralPath $destination) {
        [IO.File]::Replace($stagedZip, $destination, $backupZip)
    } else {
        [IO.File]::Move($stagedZip, $destination)
    }
} finally {
    if (Test-Path -LiteralPath $stagedZip) { Remove-Item -LiteralPath $stagedZip -Force }
    if (Test-Path -LiteralPath $backupZip) { Remove-Item -LiteralPath $backupZip -Force }
    if (Test-Path -LiteralPath $payload) {
        $resolved = (Resolve-Path -LiteralPath $payload).Path
        if ($resolved -eq $payload -and [IO.Path]::GetDirectoryName($resolved) -eq [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\') -and [IO.Path]::GetFileName($resolved) -match '^hookbox-desktop-[a-f0-9]{32}$') {
            Remove-Item -LiteralPath $resolved -Recurse -Force
        }
    }
}
