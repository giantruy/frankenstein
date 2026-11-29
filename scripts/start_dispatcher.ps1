# Dispatcher + job board on the coordinator laptop (Windows).
# Binds 0.0.0.0:8700 so the second laptop can reach it. Prints the LAN URLs to give the other laptop.
param([int]$Port = 8700)
Set-Location (Split-Path $PSScriptRoot -Parent)
Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254*' } |
  ForEach-Object { Write-Host "Workers on other laptops: --dispatcher http://$($_.IPAddress):$Port   ($($_.InterfaceAlias))" }
Write-Host "Job board: http://127.0.0.1:$Port/"
py -m frankenstein.dispatcher --host 0.0.0.0 --port $Port
