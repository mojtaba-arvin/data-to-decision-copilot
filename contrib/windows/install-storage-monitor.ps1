[CmdletBinding()]
param(
    [string]$WrapperPath = "C:\Program Files\d2d\monitor\d2d-storage-monitor.exe",
    [string]$ConfigPath = "C:\Program Files\d2d\monitor\d2d-storage-monitor.xml",
    [string]$DataDirectory = "C:\ProgramData\d2d"
)
$ErrorActionPreference = "Stop"
$serviceName = "D2DStorageMonitor"
$expectedWinSWSha256 = "77bc980a0ad882ada588d7682ad4281fcdf4a540e6dd599e35d3a28d1f622448"

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run this installer from an elevated PowerShell session."
}
if (Get-Service -Name $serviceName -ErrorAction SilentlyContinue) {
    throw "The storage monitor service is already installed; stop and uninstall it before reinstalling."
}
if (-not (Test-Path -LiteralPath $WrapperPath -PathType Leaf)) {
    throw "Install the reviewed WinSW v2.14.2 x64 wrapper first."
}
if (-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) {
    throw "Place the service XML beside the wrapper first."
}
$expectedConfigPath = [System.IO.Path]::ChangeExtension($WrapperPath, ".xml")
if ([System.IO.Path]::GetFullPath($ConfigPath) -ne [System.IO.Path]::GetFullPath($expectedConfigPath)) {
    throw "WinSW requires the XML filename to match the wrapper executable basename."
}
$actualHash = (Get-FileHash -LiteralPath $WrapperPath -Algorithm SHA256).Hash.ToLowerInvariant()
if ($actualHash -ne $expectedWinSWSha256) {
    throw "WinSW binary SHA-256 mismatch. Expected reviewed v2.14.2 x64 release asset."
}
[xml]$config = Get-Content -LiteralPath $ConfigPath -Raw
if ($config.service.serviceaccount.domain -ne "NT AUTHORITY" -or
    $config.service.serviceaccount.user -ne "LocalService") {
    throw "The service XML must run under the restricted NT AUTHORITY\LocalService account."
}
if ($config.service.serviceaccount.password) {
    throw "Do not store service-account passwords in WinSW XML."
}

function Assert-RestrictedServiceConfigPath {
    param([Parameter(Mandatory = $true)][string]$Path)
    $acl = Get-Acl -LiteralPath $Path
    $ownerSid = ([Security.Principal.NTAccount]$acl.Owner).Translate(
        [Security.Principal.SecurityIdentifier]
    ).Value
    if ($ownerSid -notin @("S-1-5-18", "S-1-5-32-544")) {
        throw "Service wrapper/config path must be owned by SYSTEM or BUILTIN\\Administrators: $Path"
    }

    $restrictedSids = @(
        "S-1-5-19",       # LocalService
        "S-1-1-0",        # Everyone
        "S-1-5-11",       # Authenticated Users
        "S-1-5-32-545",   # BUILTIN\\Users
        "S-1-5-32-546"    # BUILTIN\\Guests
    )
    $writeMask = [int](
        [Security.AccessControl.FileSystemRights]::WriteData -bor
        [Security.AccessControl.FileSystemRights]::AppendData -bor
        [Security.AccessControl.FileSystemRights]::WriteAttributes -bor
        [Security.AccessControl.FileSystemRights]::WriteExtendedAttributes -bor
        [Security.AccessControl.FileSystemRights]::Delete -bor
        [Security.AccessControl.FileSystemRights]::DeleteSubdirectoriesAndFiles -bor
        [Security.AccessControl.FileSystemRights]::ChangePermissions -bor
        [Security.AccessControl.FileSystemRights]::TakeOwnership -bor
        [Security.AccessControl.FileSystemRights]::Modify -bor
        [Security.AccessControl.FileSystemRights]::FullControl
    )
    foreach ($rule in $acl.Access) {
        if ($rule.AccessControlType -ne [Security.AccessControl.AccessControlType]::Allow) {
            continue
        }
        $sid = $rule.IdentityReference.Translate(
            [Security.Principal.SecurityIdentifier]
        ).Value
        if ($sid -in $restrictedSids -and ([int]$rule.FileSystemRights -band $writeMask) -ne 0) {
            throw "Service wrapper/config path is writable by a broad or service identity ($sid): $Path"
        }
    }
}

$programFilesRoot = [System.IO.Path]::GetFullPath($env:ProgramFiles).TrimEnd('\')
$wrapperDirectory = [System.IO.Path]::GetFullPath((Split-Path -Parent $WrapperPath))
if (-not $wrapperDirectory.StartsWith(
    $programFilesRoot + '\',
    [System.StringComparison]::OrdinalIgnoreCase
)) {
    throw "Install the wrapper and XML below the protected Program Files directory."
}
Assert-RestrictedServiceConfigPath -Path $WrapperPath
Assert-RestrictedServiceConfigPath -Path $ConfigPath
$currentDirectory = $wrapperDirectory
while ($currentDirectory -ine $programFilesRoot) {
    Assert-RestrictedServiceConfigPath -Path $currentDirectory
    $parentDirectory = Split-Path -Parent $currentDirectory
    if (-not $parentDirectory -or $parentDirectory -ieq $currentDirectory) { break }
    $currentDirectory = $parentDirectory
}

$programDataRoot = [System.IO.Path]::GetFullPath($env:ProgramData).TrimEnd('\')
$dataDirectoryFullPath = [System.IO.Path]::GetFullPath($DataDirectory)
if (-not $dataDirectoryFullPath.StartsWith(
    $programDataRoot + '\',
    [System.StringComparison]::OrdinalIgnoreCase
)) {
    throw "The journal data directory must be below the protected ProgramData directory."
}
if (Test-Path -LiteralPath $dataDirectoryFullPath) {
    if ((Get-Item -LiteralPath $dataDirectoryFullPath).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "The journal data directory must not be a symlink or reparse point."
    }
}
$archiveDirectory = Join-Path $dataDirectoryFullPath "journal-archive"
if (Test-Path -LiteralPath $archiveDirectory) {
    if ((Get-Item -LiteralPath $archiveDirectory).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "The journal archive directory must not be a symlink or reparse point."
    }
}
New-Item -ItemType Directory -Force -Path $archiveDirectory | Out-Null
$logDirectory = Join-Path $dataDirectoryFullPath "logs"
if (Test-Path -LiteralPath $logDirectory) {
    if ((Get-Item -LiteralPath $logDirectory).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "The journal log directory must not be a symlink or reparse point."
    }
}
New-Item -ItemType Directory -Force -Path $logDirectory | Out-Null
$serviceSid = "*S-1-5-19" # NT AUTHORITY\LocalService
& icacls.exe $DataDirectory /grant:r ($serviceSid + ":(OI)(CI)RX") /T /C
if ($LASTEXITCODE -ne 0) { throw "Failed to apply read-only service data ACLs." }
& icacls.exe $archiveDirectory /grant:r ($serviceSid + ":(OI)(CI)RX") /T /C
if ($LASTEXITCODE -ne 0) { throw "Failed to apply read-only archive ACLs." }
$archiveAcl = Get-Acl -LiteralPath $archiveDirectory
foreach ($rule in $archiveAcl.Access) {
    if ($rule.AccessControlType -ne [Security.AccessControl.AccessControlType]::Allow) { continue }
    $sid = $rule.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value
    $writeMask = [int](
        [Security.AccessControl.FileSystemRights]::WriteData -bor
        [Security.AccessControl.FileSystemRights]::AppendData -bor
        [Security.AccessControl.FileSystemRights]::WriteAttributes -bor
        [Security.AccessControl.FileSystemRights]::WriteExtendedAttributes -bor
        [Security.AccessControl.FileSystemRights]::Delete -bor
        [Security.AccessControl.FileSystemRights]::DeleteSubdirectoriesAndFiles -bor
        [Security.AccessControl.FileSystemRights]::ChangePermissions -bor
        [Security.AccessControl.FileSystemRights]::TakeOwnership -bor
        [Security.AccessControl.FileSystemRights]::Modify -bor
        [Security.AccessControl.FileSystemRights]::FullControl
    )
    if ($sid -eq "S-1-5-19" -and ([int]$rule.FileSystemRights -band $writeMask) -ne 0) {
        throw "LocalService must have read/traverse-only access to the journal archive."
    }
}
& icacls.exe $logDirectory /grant:r ($serviceSid + ":(OI)(CI)M") /T /C
if ($LASTEXITCODE -ne 0) { throw "Failed to apply service log ACLs." }

& $WrapperPath install
if ($LASTEXITCODE -ne 0) { throw "WinSW service installation failed." }
$service = Get-CimInstance Win32_Service -Filter "Name='$serviceName'"
if (-not $service) { throw "WinSW did not register the expected Windows service." }
$startName = ([string]$service.StartName) -replace '^NT AUTHORITY\\', ''
if ($startName -ne "LocalService") {
    & $WrapperPath uninstall
    throw "Service identity mismatch: expected NT AUTHORITY\LocalService, got '$($service.StartName)'."
}
Start-Service -Name $serviceName
$deadline = (Get-Date).AddSeconds(30)
do {
    Start-Sleep -Seconds 1
    $state = (Get-Service -Name $serviceName).Status
} while ($state -ne "Running" -and (Get-Date) -lt $deadline)
if ($state -ne "Running") { throw "Storage monitor service did not reach Running state." }
Get-Service -Name $serviceName
