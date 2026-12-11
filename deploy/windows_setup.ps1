#Requires -RunAsAdministrator
<#
  تجهيز سيرفر ويندوز لتشغيل بوت MT5 على حساب ديمو.
  الاستخدام على السيرفر (PowerShell كمسؤول):
      .\windows_setup.ps1 -CredsFile C:\mt5bot\creds.json
  ملف الاعتماد: {"login":616840,"password":"...","server":"FusionMarkets-Demo"} (صلاحياته للأدمن فقط)
  السكربت مبيطبعش الباسورد ولا بيكتبه في اللوج.
#>
param(
    [string]$WorkDir   = "C:\mt5bot",
    [string]$CredsFile = "C:\mt5bot\creds.json",
    [string]$Mt5Exe    = "",
    [string]$RepoZip   = "https://github.com/qalabi/bot-results/archive/refs/heads/main.zip"
)

$ErrorActionPreference = "Stop"
function Say($m) { Write-Host ("[{0}] {1}" -f (Get-Date -Format "HH:mm:ss"), $m) }

if (-not (Test-Path $WorkDir)) { New-Item -ItemType Directory -Path $WorkDir | Out-Null }

# 1) ميتاتريدر
if (-not $Mt5Exe) {
    $candidates = Get-ChildItem -Path "C:\Program Files","C:\Program Files (x86)","C:\" -Filter "terminal64.exe" -Recurse -ErrorAction SilentlyContinue -Depth 4 | Select-Object -ExpandProperty FullName
    $Mt5Exe = $candidates | Select-Object -First 1
}
if (-not $Mt5Exe -or -not (Test-Path $Mt5Exe)) { throw "مش لاقي terminal64.exe. حدده بـ -Mt5Exe" }
Say "MT5: $Mt5Exe"

# 2) بايثون
$py = (Get-Command py -ErrorAction SilentlyContinue)
if (-not $py) {
    Say "بسطّب بايثون 3.12"
    $exe = Join-Path $env:TEMP "python-installer.exe"
    Invoke-WebRequest -Uri "https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe" -OutFile $exe -UseBasicParsing
    Start-Process -FilePath $exe -ArgumentList "/quiet","InstallAllUsers=1","PrependPath=1","Include_pip=1" -Wait
    $env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine")
}
$python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $python) { throw "بايثون مش موجود في PATH بعد التسطيب" }
Say "Python: $python"

# 3) ملفات البوت
$zip = Join-Path $env:TEMP "bot.zip"
Invoke-WebRequest -Uri $RepoZip -OutFile $zip -UseBasicParsing
Expand-Archive -Path $zip -DestinationPath "$WorkDir\tmp" -Force
$src = Get-ChildItem "$WorkDir\tmp" -Directory | Select-Object -First 1
Copy-Item "$($src.FullName)\engine" "$WorkDir\engine" -Recurse -Force
Remove-Item "$WorkDir\tmp" -Recurse -Force
Say "البوت في $WorkDir\engine"

# 4) المكتبات
& $python -m pip install --upgrade pip --quiet
& $python -m pip install --quiet MetaTrader5 requests
Say "المكتبات اتسطبت"

# 5) أول دخول: ميتاتريدر بيحفظ الحساب بعد كده
if (-not (Test-Path $CredsFile)) { throw "مفيش ملف اعتماد في $CredsFile" }
$creds = Get-Content $CredsFile -Raw | ConvertFrom-Json
$args1 = '/login:' + $creds.login + ' /password:' + $creds.password + ' /server:' + $creds.server
Start-Process -FilePath $Mt5Exe -ArgumentList $args1
Start-Sleep -Seconds 25

$env:MT5_CREDS_FILE = $CredsFile
$env:MT5_TERMINAL_PATH = $Mt5Exe
$selftest = & $python "$WorkDir\engine\mt5_exec.py" --selftest
Say "فحص الحساب: $selftest"
if ($selftest -notmatch '"demo":\s*true') { throw "الحساب مش ديمو أو مش متصل — وقفت" }

# 6) المهام المجدولة
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -RunLevel Highest
Register-ScheduledTask -TaskName "MT5 Terminal" -Action (New-ScheduledTaskAction -Execute $Mt5Exe) -Trigger (New-ScheduledTaskTrigger -AtStartup) -Principal $principal -Force | Out-Null

$botArgs = '"' + $WorkDir + '\engine\engine.py"'
$action2 = New-ScheduledTaskAction -Execute $python -Argument $botArgs -WorkingDirectory (Join-Path $WorkDir "engine")
$trigger2 = New-ScheduledTaskTrigger -AtStartup
$trigger2b = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 15)
Register-ScheduledTask -TaskName "MT5 Bot" -Action $action2 -Trigger $trigger2,$trigger2b -Principal $principal -Force | Out-Null

$watchFile = Join-Path $WorkDir "watchdog.ps1"
Set-Content -Path $watchFile -Encoding UTF8 -Value ("if (-not (Get-Process terminal64 -ErrorAction SilentlyContinue)) {{ Start-Process '{0}' }}" -f $Mt5Exe)
$action3 = New-ScheduledTaskAction -Execute "powershell.exe" -Argument ('-NoProfile -WindowStyle Hidden -File "' + $watchFile + '"')
$trigger3 = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) -RepetitionInterval (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName "MT5 Watchdog" -Action $action3 -Trigger $trigger3 -Principal $principal -Force | Out-Null
Say "المهام: MT5 Terminal / MT5 Bot (كل ١٥ دقيقة) / MT5 Watchdog (كل ٥ دقايق)"

# 7) أول دورة
Start-ScheduledTask -TaskName "MT5 Bot"
Start-Sleep -Seconds 20
$positions = & $python "$WorkDir\engine\mt5_exec.py" --positions
Say "الصفقات المفتوحة عند الوسيط: $positions"
Say "خلص. الدليل المطلوب: ticket/position من mt5_exec --positions أو --order"
