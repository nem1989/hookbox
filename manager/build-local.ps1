[CmdletBinding()]
param(
    [Parameter(Mandatory)][string] $OutputDirectory,
    [string] $LegacyExecutable = (Join-Path $PSScriptRoot '..\dist\windows\Hookbox Manager.exe')
)

$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSVersion.Major -lt 7 -or ![Environment]::Is64BitProcess) {
    throw 'The fallback compiler requires 64-bit PowerShell 7.'
}
$referencesDir = Join-Path $PSHOME 'ref'
$dotnetRoot = Join-Path $env:ProgramFiles 'dotnet'
$desktopRoot = Join-Path $dotnetRoot 'shared\Microsoft.WindowsDesktop.App'
$coreRoot = Join-Path $dotnetRoot 'shared\Microsoft.NETCore.App'
$hostRoot = Join-Path $dotnetRoot 'host\fxr'
$desktopRuntime = Get-ChildItem -LiteralPath $desktopRoot -Directory -ErrorAction SilentlyContinue |
    Where-Object {
        $_.Name -match '^10\.0\.\d+$' -and
        (Test-Path -LiteralPath (Join-Path $coreRoot "$($_.Name)\coreclr.dll") -PathType Leaf)
    } |
    Sort-Object { [Version] $_.Name } -Descending | Select-Object -First 1
$hostRuntime = Get-ChildItem -LiteralPath $hostRoot -Directory -ErrorAction SilentlyContinue |
    Where-Object {
        $_.Name -match '^10\.0\.\d+$' -and
        (Test-Path -LiteralPath (Join-Path $_.FullName 'hostfxr.dll') -PathType Leaf)
    } |
    Sort-Object { [Version] $_.Name } -Descending | Select-Object -First 1
if (!$desktopRuntime -or !$hostRuntime -or
    !(Test-Path -LiteralPath (Join-Path $dotnetRoot 'dotnet.exe') -PathType Leaf) -or
    !(Test-Path -LiteralPath $referencesDir -PathType Container)) {
    throw 'Install the .NET 10 SDK or the x64 .NET 10 Desktop Runtime and PowerShell 7.'
}

[void][IO.Directory]::CreateDirectory($OutputDirectory)
$required = @('Microsoft.Web.WebView2.Core.dll', 'Microsoft.Web.WebView2.WinForms.dll', 'WebView2Loader.dll')
& {
    if (!(Test-Path -LiteralPath $LegacyExecutable -PathType Leaf)) {
        throw 'Pass -LegacyExecutable with the previous Hookbox Manager build, or install the .NET 10 SDK.'
    }
    # The earlier Manager was shipped as a .NET single-file app. Read its bundle
    # manifest and copy only WebView2 SDK assets used by the new managed assembly.
    $bundle = [IO.File]::OpenRead((Resolve-Path -LiteralPath $LegacyExecutable).Path)
    try {
        $reader = [IO.BinaryReader]::new($bundle)
        $signature = '8B1202B96A612038727B930214D7A03213F5B9E6EFAE3318EE3B2DCE24B36AAE'
        $header = $reader.ReadBytes([int][Math]::Min(16MB, $bundle.Length))
        $index = [Convert]::ToHexString($header).IndexOf($signature, [StringComparison]::Ordinal)
        if ($index -lt 16 -or $index % 2 -ne 0) { throw 'The previous Manager has no valid .NET bundle signature.' }
        $manifest = [BitConverter]::ToInt64($header, ($index / 2) - 8)
        if ($manifest -lt 1 -or $manifest -ge $bundle.Length) { throw 'Invalid .NET bundle manifest offset.' }
        $bundle.Position = $manifest
        $major = $reader.ReadUInt32()
        $null = $reader.ReadUInt32()
        $count = $reader.ReadInt32()
        $null = $reader.ReadString()
        if ($major -lt 6 -or $count -lt 1 -or $count -gt 10000) { throw 'Unsupported .NET bundle manifest.' }
        $bundle.Position += 40
        $entries = @{}
        for ($i = 0; $i -lt $count; $i++) {
            $offset = $reader.ReadInt64()
            $size = $reader.ReadInt64()
            $compressed = $reader.ReadInt64()
            $null = $reader.ReadByte()
            $name = [IO.Path]::GetFileName($reader.ReadString())
            if ($name -in $required) { $entries[$name] = @($offset, $size, $compressed) }
        }
        foreach ($name in $required) {
            $destination = Join-Path $OutputDirectory $name
            if (!$entries.ContainsKey($name) -and $name -eq 'WebView2Loader.dll') {
                $loader = Join-Path (Split-Path -Parent $LegacyExecutable) $name
                if (Test-Path -LiteralPath $loader -PathType Leaf) {
                    Copy-Item -LiteralPath $loader -Destination $destination -Force
                    continue
                }
            }
            if (!$entries.ContainsKey($name)) { throw "Missing $name in the previous Manager." }
            $offset, $size, $compressed = $entries[$name]
            $encodedSize = if ($compressed -gt 0) { $compressed } else { $size }
            if ($offset -lt 0 -or $size -le 0 -or $size -gt 16MB -or $encodedSize -gt 16MB -or $offset + $encodedSize -gt $bundle.Length) {
                throw "Invalid .NET bundle entry for $name."
            }
            $bundle.Position = $offset
            $bytes = $reader.ReadBytes([int]$encodedSize)
            if ($compressed -gt 0) {
                $inputStream = [IO.MemoryStream]::new($bytes)
                $outputStream = [IO.MemoryStream]::new()
                $deflate = [IO.Compression.DeflateStream]::new($inputStream, [IO.Compression.CompressionMode]::Decompress)
                try {
                    $deflate.CopyTo($outputStream)
                    $bytes = $outputStream.ToArray()
                } finally {
                    $deflate.Dispose()
                    $inputStream.Dispose()
                    $outputStream.Dispose()
                }
            }
            if ($bytes.Length -ne $size) { throw "Truncated .NET bundle entry for $name." }
            [IO.File]::WriteAllBytes($destination, $bytes)
        }
    } finally { $bundle.Dispose() }
}

# PowerShell 7 ships Roslyn and reference assemblies. Compile the same sources
# as the csproj, adding the Windows Desktop libraries from the installed runtime.
Add-Type -Path (Join-Path $PSHOME 'Microsoft.CodeAnalysis.dll')
Add-Type -Path (Join-Path $PSHOME 'Microsoft.CodeAnalysis.CSharp.dll')
$metadataPaths = @{}
Get-ChildItem -LiteralPath $referencesDir -File -Filter '*.dll' | ForEach-Object { $metadataPaths[$_.Name] = $_.FullName }
foreach ($name in 'Accessibility.dll', 'System.Drawing.Common.dll', 'System.Windows.Forms.dll', 'System.Windows.Forms.Primitives.dll', 'System.Private.Windows.Core.dll', 'System.Private.Windows.GdiPlus.dll') {
    $metadataPaths[$name] = Join-Path $desktopRuntime.FullName $name
}
foreach ($name in $required | Where-Object { $_ -ne 'WebView2Loader.dll' }) {
    $metadataPaths[$name] = Join-Path $OutputDirectory $name
}
$metadata = [System.Collections.Generic.List[Microsoft.CodeAnalysis.MetadataReference]]::new()
foreach ($path in $metadataPaths.Values) {
    $metadata.Add([Microsoft.CodeAnalysis.MetadataReference]::CreateFromFile($path))
}
$syntaxTrees = [System.Collections.Generic.List[Microsoft.CodeAnalysis.SyntaxTree]]::new()
$globalUsings = 'global using System; global using System.Collections.Generic; global using System.Drawing; global using System.IO; global using System.Linq; global using System.Threading; global using System.Threading.Tasks; global using System.Windows.Forms;'
$syntaxTrees.Add([Microsoft.CodeAnalysis.CSharp.CSharpSyntaxTree]::ParseText($globalUsings))
Get-ChildItem -LiteralPath $PSScriptRoot -File -Filter '*.cs' | ForEach-Object {
    $syntaxTrees.Add([Microsoft.CodeAnalysis.CSharp.CSharpSyntaxTree]::ParseText(
        [IO.File]::ReadAllText($_.FullName), $null, $_.FullName))
}
$options = [Microsoft.CodeAnalysis.CSharp.CSharpCompilationOptions]::new([Microsoft.CodeAnalysis.OutputKind]::WindowsApplication).
    WithNullableContextOptions([Microsoft.CodeAnalysis.NullableContextOptions]::Enable).
    WithOptimizationLevel([Microsoft.CodeAnalysis.OptimizationLevel]::Release).
    WithDeterministic($true)
$compiler = [Microsoft.CodeAnalysis.CSharp.CSharpCompilation]::Create('HookboxDesktop', $syntaxTrees, $metadata, $options)
$app = Join-Path $OutputDirectory 'HookboxDesktop.dll'
$compiled = [IO.MemoryStream]::new()
try {
    $result = $compiler.Emit($compiled)
    if (!$result.Success) {
        throw (($result.Diagnostics | Where-Object Severity -EQ 'Error' | ForEach-Object ToString) -join "`n")
    }
    [IO.File]::WriteAllBytes($app, $compiled.ToArray())
} finally { $compiled.Dispose() }
$runtimeconfig = '{"runtimeOptions":{"tfm":"net10.0","framework":{"name":"Microsoft.WindowsDesktop.App","version":"' +
    $desktopRuntime.Name + '"}}}'
[IO.File]::WriteAllText((Join-Path $OutputDirectory 'HookboxDesktop.runtimeconfig.json'), $runtimeconfig)

# The private muxer resolves both frameworks beside dotnet.exe. Keep their
# normal .NET directory structure and ship only the selected runtime versions.
$portableDotnet = Join-Path $OutputDirectory 'dotnet'
$portableHost = Join-Path $portableDotnet 'host\fxr'
$portableCore = Join-Path $portableDotnet 'shared\Microsoft.NETCore.App'
$portableDesktop = Join-Path $portableDotnet 'shared\Microsoft.WindowsDesktop.App'
foreach ($directory in $portableHost, $portableCore, $portableDesktop) {
    [void][IO.Directory]::CreateDirectory($directory)
}
foreach ($name in 'dotnet.exe', 'LICENSE.txt', 'ThirdPartyNotices.txt') {
    Copy-Item -LiteralPath (Join-Path $dotnetRoot $name) -Destination $portableDotnet
}
Copy-Item -LiteralPath $hostRuntime.FullName -Destination $portableHost -Recurse
Copy-Item -LiteralPath (Join-Path $coreRoot $desktopRuntime.Name) -Destination $portableCore -Recurse
Copy-Item -LiteralPath $desktopRuntime.FullName -Destination $portableDesktop -Recurse
Write-Host "Built $app with the local PowerShell compiler"
