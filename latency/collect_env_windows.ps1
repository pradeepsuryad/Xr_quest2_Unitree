# Windows-side hardware/software for a latency run. Called by collect_env.sh.
# Wi-Fi SSID/BSSID and MAC addresses are intentionally not printed.
$ErrorActionPreference = 'SilentlyContinue'

"## CPU"
Get-CimInstance Win32_Processor | Format-List Name, NumberOfCores, NumberOfLogicalProcessors, MaxClockSpeed
"## GPU"
Get-CimInstance Win32_VideoController | Format-List Name, DriverVersion
"## RAM (GB)"
[math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB, 1)
"## OS"
Get-CimInstance Win32_OperatingSystem | Format-List Caption, Version, BuildNumber
"## Power plan"
powercfg /getactivescheme
"## WSL"
$env:WSL_UTF8 = 1
wsl.exe --version
"## .wslconfig"
Get-Content "$env:USERPROFILE\.wslconfig"
"## Network adapters that are up"
Get-NetAdapter | Where-Object Status -eq 'Up' | Format-Table Name, InterfaceDescription, LinkSpeed, MediaType -AutoSize
"## Wi-Fi link (if any)"
netsh wlan show interfaces | Select-String -Pattern '^\s+(Description|State|Radio type|Band|Channel|Receive rate|Transmit rate|Signal)\s'
