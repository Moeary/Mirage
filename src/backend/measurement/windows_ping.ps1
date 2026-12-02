param(
  [Parameter(Mandatory=$true)][string]$TargetIP,
  [int]$Count = 4,
  [int]$TimeoutMs = 1500
)
$ErrorActionPreference = 'Stop'
$mirageAddress = [System.Net.IPAddress]::Parse($TargetIP)
$miragePing = [System.Net.NetworkInformation.Ping]::new()
$mirageSamples = @()
$mirageRoute = $null
try {
  if (Get-Command Find-NetRoute -ErrorAction SilentlyContinue) {
    $mirageRoute = @(Find-NetRoute -RemoteIPAddress $TargetIP -ErrorAction SilentlyContinue | Select-Object InterfaceAlias,IPAddress,NextHop)
  }
  for ($mirageIndex = 0; $mirageIndex -lt $Count; $mirageIndex++) {
    try {
      $mirageReply = $miragePing.Send($mirageAddress, $TimeoutMs)
      $mirageSuccess = $mirageReply.Status -eq [System.Net.NetworkInformation.IPStatus]::Success
      $mirageSamples += [ordered]@{
        sequence = $mirageIndex + 1
        status = $mirageReply.Status.ToString()
        rtt_ms = $(if ($mirageSuccess) { [double]$mirageReply.RoundtripTime } else { $null })
        rtt_upper_ms = $(if ($mirageSuccess) { [double]$mirageReply.RoundtripTime + 1.0 } else { $null })
        resolution_ms = 1.0
        reply_ip = $(if ($mirageSuccess) { $mirageReply.Address.ToString() } else { $null })
      }
    } catch {
      $mirageSamples += [ordered]@{ sequence = $mirageIndex + 1; status = 'Error'; rtt_ms = $null; rtt_upper_ms = $null; error = $_.Exception.Message }
    }
    if ($mirageIndex -lt $Count - 1) { Start-Sleep -Milliseconds 300 }
  }
} finally { $miragePing.Dispose() }
[ordered]@{ samples = $mirageSamples; local_route = $mirageRoute } | ConvertTo-Json -Depth 5 -Compress
