[CmdletBinding()]
param(
    [string]$WrapperPath = "C:\Program Files\d2d\monitor\d2d-storage-monitor.exe",
    [string]$ConfigPath = "C:\Program Files\d2d\monitor\d2d-storage-monitor.xml",
    [string]$DataDirectory = "C:\ProgramData\d2d"
)
$ErrorActionPreference = "Stop"
$serviceName = "D2DStorageMonitor"
if (-not (Test-Path -LiteralPath $WrapperPath -PathType Leaf)) { throw "Install the reviewed WinSW v3 wrapper first." }
if (-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) { throw "Place the service XML beside the wrapper first." }
New-Item -ItemType Directory -Force -Path (Join-Path $DataDirectory "logs") | Out-Null
& $WrapperPath install
if ($LASTEXITCODE -ne 0) { throw "WinSW service installation failed." }
$serviceSid = "NT SERVICE\" + $serviceName
& icacls.exe $DataDirectory /inheritance:r /grant:r "SYSTEM:(OI)(CI)F" "BUILTIN\Administrators:(OI)(CI)F" ($serviceSid + ":(OI)(CI)M")
if ($LASTEXITCODE -ne 0) { throw "Failed to apply service data ACLs." }
Start-Service -Name $serviceName
Get-Service -Name $serviceName
