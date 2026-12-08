[CmdletBinding()]
param(
    [Parameter(Mandatory)][string[]] $Path,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-f]{40}$')][string] $Thumbprint,
    [ValidatePattern('^http://[^\s]+$')][string] $TimestampServer
)

$ErrorActionPreference = 'Stop'
$now = Get-Date
$certificate = Get-ChildItem -LiteralPath 'Cert:\CurrentUser\My','Cert:\LocalMachine\My' -CodeSigningCert |
    Where-Object { $_.Thumbprint -eq $Thumbprint -and $_.HasPrivateKey -and $_.NotBefore -le $now -and $_.NotAfter -gt $now } |
    Select-Object -First 1
if (!$certificate) {
    throw "No current code-signing certificate with a private key matches $Thumbprint."
}

$executables = foreach ($file in $Path) {
    $item = Get-Item -LiteralPath $file
    if ($item.PSIsContainer -or $item.Extension -ine '.exe') {
        throw "Expected a Windows executable: $file"
    }
    $item
}

$options = @{Certificate = $certificate; HashAlgorithm = 'SHA256'; IncludeChain = 'NotRoot'}
if ($TimestampServer) {
    $options.TimestampServer = $TimestampServer
}
foreach ($executable in $executables) {
    Set-AuthenticodeSignature -LiteralPath $executable.FullName @options | Out-Null
    $signature = Get-AuthenticodeSignature -LiteralPath $executable.FullName
    if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Thumbprint -ne $Thumbprint) {
        throw "Signature verification failed for $($executable.Name): $($signature.StatusMessage)"
    }
    if ($TimestampServer -and !$signature.TimeStamperCertificate) {
        throw "The requested timestamp is missing from $($executable.Name)."
    }
    Write-Host "Verified Authenticode signature on $($executable.Name)."
}
