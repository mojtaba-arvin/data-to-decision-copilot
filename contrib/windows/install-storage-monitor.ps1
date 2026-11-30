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
$expectedConfigPath = [System.IO.Path]::ChangeExtension($WrapperPath, ".xml")
if ([System.IO.Path]::GetFullPath($ConfigPath) -ne [System.IO.Path]::GetFullPath($expectedConfigPath)) {
    throw "WinSW requires the XML filename to match the wrapper executable basename."
}
New-Item -ItemType Directory -Force -Path (Join-Path $DataDirectory "logs") | Out-Null
$account = "$env:COMPUTERNAME\d2d-monitor"
if (-not (Get-LocalUser -Name "d2d-monitor" -ErrorAction SilentlyContinue)) {
    throw "Create the dedicated local d2d-monitor account before installing the service."
}
& $WrapperPath install
if ($LASTEXITCODE -ne 0) { throw "WinSW service installation failed." }
& icacls.exe $DataDirectory /inheritance:r /grant:r "SYSTEM:(OI)(CI)F" "BUILTIN\Administrators:(OI)(CI)F" ($account + ":(OI)(CI)RX") /T /C
if ($LASTEXITCODE -ne 0) { throw "Failed to apply read-only service data ACLs." }
$logDirectory = Join-Path $DataDirectory "logs"
& icacls.exe $logDirectory /grant:r ($account + ":(OI)(CI)M") /T /C
if ($LASTEXITCODE -ne 0) { throw "Failed to apply service log ACLs." }
Start-Service -Name $serviceName
Get-Service -Name $serviceName
