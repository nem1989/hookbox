$ErrorActionPreference = 'Stop'
$thumbprint = '0123456789ABCDEF0123456789ABCDEF01234567'
$state = @{
    HasPrivateKey = $true
    Status = 'Valid'
    Timestamped = $true
    Options = $null
}

# Keep the regression independent of the host certificate stores and timestamp service.
function Get-ChildItem {
    param([string[]] $LiteralPath, [switch] $CodeSigningCert)
    if (!$CodeSigningCert) { throw 'Expected a code-signing certificate search.' }
    [pscustomobject]@{
        Thumbprint = $thumbprint
        HasPrivateKey = $state.HasPrivateKey
        NotBefore = (Get-Date).AddDays(-1)
        NotAfter = (Get-Date).AddDays(1)
    }
}

function Set-AuthenticodeSignature {
    param([string] $LiteralPath, $Certificate, [string] $HashAlgorithm, [string] $IncludeChain, [string] $TimestampServer)
    $state.Options = @{
        Path = $LiteralPath
        Thumbprint = $Certificate.Thumbprint
        Algorithm = $HashAlgorithm
        Chain = $IncludeChain
        TimestampServer = $TimestampServer
    }
}

function Get-AuthenticodeSignature {
    param([string] $LiteralPath)
    [pscustomobject]@{
        Status = $state.Status
        StatusMessage = $state.Status
        SignerCertificate = @{Thumbprint = $thumbprint}
        TimeStamperCertificate = if ($state.Timestamped) { @{Thumbprint = 'test'} }
    }
}

function Assert-SigningFailure {
    param([hashtable] $Options, [string] $Message)
    try { & $sign @Options }
    catch {
        if ($_.Exception.Message -like $Message) { return }
        throw
    }
    throw "Expected signing to fail with $Message."
}

$sign = Join-Path $PSScriptRoot 'sign-windows.ps1'
$file = Join-Path ([IO.Path]::GetTempPath()) ('hookbox-sign-' + [guid]::NewGuid().ToString('N') + '.exe')
[IO.File]::WriteAllText($file, 'signing regression fixture')
try {
    $options = @{Path = $file; Thumbprint = $thumbprint; TimestampServer = 'http://timestamp.example.test'}
    & $sign @options 6> $null
    if ($state.Options.Path -ne $file -or $state.Options.Thumbprint -ne $thumbprint -or
        $state.Options.Algorithm -ne 'SHA256' -or $state.Options.Chain -ne 'NotRoot' -or
        $state.Options.TimestampServer -ne $options.TimestampServer) {
        throw 'Unexpected Authenticode signing options.'
    }
    $state.Timestamped = $false
    Assert-SigningFailure $options 'The requested timestamp is missing*'
    $state.Status = 'HashMismatch'
    Assert-SigningFailure $options 'Signature verification failed*'
    $state.Options = $null
    $state.HasPrivateKey = $false
    Assert-SigningFailure $options 'No current code-signing certificate*'
    if ($state.Options) { throw 'Signing should require a private key.' }
} finally {
    [IO.File]::Delete($file)
}
