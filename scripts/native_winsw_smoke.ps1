[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
if ($env:D2D_RUN_NATIVE_SERVICE_TESTS -ne "1") {
    throw "Set D2D_RUN_NATIVE_SERVICE_TESTS=1 to enable Windows service installation."
}
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "WinSW smoke test requires an elevated Windows runner."
}

$version = "2.14.2"
$expectedSha256 = "77bc980a0ad882ada588d7682ad4281fcdf4a540e6dd599e35d3a28d1f622448"
$downloadUrl = "https://github.com/winsw/winsw/releases/download/v$version/WinSW-x64.exe"
$root = Join-Path $env:ProgramData "d2d-winsw-native-$PID"
$wrapper = Join-Path $root "d2d-winsw-smoke.exe"
$configPath = Join-Path $root "d2d-winsw-smoke.xml"
$scriptPath = Join-Path $root "service-child.ps1"
$logDirectory = Join-Path $root "logs"
$counterPath = Join-Path $root "start-count.txt"
$serviceName = "D2DWinSWSmoke"
$installed = $false

try {
    New-Item -ItemType Directory -Force -Path $logDirectory | Out-Null
    Invoke-WebRequest -Uri $downloadUrl -OutFile $wrapper
    $actualSha256 = (Get-FileHash -LiteralPath $wrapper -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actualSha256 -ne $expectedSha256) {
        throw "Downloaded WinSW v$version binary failed SHA-256 verification."
    }
    Unblock-File -LiteralPath $wrapper

    $counterLiteral = $counterPath.Replace("'", "''")
    $childScript = @'
$count = 0
if (Test-Path -LiteralPath '__COUNTER__') {
    $count = [int](Get-Content -LiteralPath '__COUNTER__' -Raw)
}
$count++
Set-Content -LiteralPath '__COUNTER__' -Value $count
if ($count -eq 1) {
    exit 1
}
while ($true) {
    Start-Sleep -Seconds 1
}
'@
    $childScript = $childScript.Replace("__COUNTER__", $counterLiteral)
    Set-Content -LiteralPath $scriptPath -Value $childScript -Encoding UTF8
    & icacls.exe $root /grant "*S-1-5-19:(OI)(CI)M" /T /C | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not grant LocalService access to the disposable test directory." }

    $powershellExe = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
    $xml = @"
<service>
  <id>$serviceName</id>
  <name>D2D WinSW Native CI Smoke</name>
  <description>Disposable native Windows Service Control Manager lifecycle test.</description>
  <executable>$powershellExe</executable>
  <arguments>-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$scriptPath"</arguments>
  <workingdirectory>$root</workingdirectory>
  <serviceaccount><domain>NT AUTHORITY</domain><user>LocalService</user></serviceaccount>
  <startmode>Manual</startmode>
  <onfailure action="restart" delay="2 sec" />
  <resetfailure>1 hour</resetfailure>
  <autoRefresh>false</autoRefresh>
  <stoptimeout>5 sec</stoptimeout>
  <logpath>$logDirectory</logpath>
  <log mode="roll-by-size"><sizeThreshold>1048576</sizeThreshold><keepFiles>3</keepFiles></log>
</service>
"@
    Set-Content -LiteralPath $configPath -Value $xml -Encoding UTF8

    & $wrapper install
    if ($LASTEXITCODE -ne 0) { throw "WinSW v$version install command failed." }
    $installed = $true

    $service = Get-CimInstance Win32_Service -Filter "Name='$serviceName'"
    if (-not $service) { throw "WinSW did not register the disposable service." }
    $startName = ([string]$service.StartName) -replace '^NT AUTHORITY\\', ''
    if ($startName -ne "LocalService") {
        throw "SCM service identity mismatch: expected LocalService, got '$($service.StartName)'."
    }

    & $wrapper start
    if ($LASTEXITCODE -ne 0) { throw "WinSW start command failed." }
    $deadline = (Get-Date).AddSeconds(35)
    do {
        Start-Sleep -Seconds 1
        $count = 0
        if (Test-Path -LiteralPath $counterPath) {
            $count = [int](Get-Content -LiteralPath $counterPath -Raw)
        }
        $state = (Get-Service -Name $serviceName).Status
    } while (($count -lt 2 -or $state -ne "Running") -and (Get-Date) -lt $deadline)
    if ($count -lt 2) { throw "WinSW/SCM did not restart the child after its deliberate first failure." }
    if ($state -ne "Running") { throw "WinSW service did not return to Running after child restart." }

    & $wrapper stop
    if ($LASTEXITCODE -ne 0) { throw "WinSW stop command failed." }
    $deadline = (Get-Date).AddSeconds(20)
    do {
        Start-Sleep -Milliseconds 500
        $state = (Get-Service -Name $serviceName).Status
    } while ($state -ne "Stopped" -and (Get-Date) -lt $deadline)
    if ($state -ne "Stopped") { throw "Windows SCM did not report the service stopped." }

    & $wrapper uninstall
    if ($LASTEXITCODE -ne 0) { throw "WinSW uninstall command failed." }
    $installed = $false
    if (Get-Service -Name $serviceName -ErrorAction SilentlyContinue) {
        throw "WinSW uninstall left the service registered."
    }
    Write-Output "PASS: WinSW $version install, LocalService identity, failure restart, stop, and uninstall."
}
finally {
    if ($installed) {
        & $wrapper stop 2>$null
        & $wrapper uninstall 2>$null
    }
    Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue
}
