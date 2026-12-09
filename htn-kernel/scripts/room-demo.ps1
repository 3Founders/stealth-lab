# One execution room, end to end, against this server's own store.
#
#   powershell -File scripts/room-demo.ps1              # enqueue, park on a person, approve, verify
#   powershell -File scripts/room-demo.ps1 -Keep        # leave the server up and print the canvas URL
#   powershell -File scripts/room-demo.ps1 -Workers 0   # no background pool; the room stays QUEUED
#
# What it proves: POST returns 202 without running anything, a worker claims the room and
# releases the lease when it parks on the person, the callback wakes it, and the terminal state
# writes non-PRIVATE outputs back to the room row.

param(
    [string]$Bin = "target\release\htn-server.exe",
    [string]$Database = "",
    [int]$Workers = 4,
    [switch]$Keep
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Test-Path $Bin)) {
    Write-Host "building $Bin ..."
    cargo build --release -p htn-server | Out-Null
}

if (-not $Database) { $Database = Join-Path $env:TEMP "htn-room-demo.sqlite" }
$out = Join-Path $env:TEMP "htn-room-demo.out"
$err = Join-Path $env:TEMP "htn-room-demo.err"
Remove-Item $Database, $out, $err -ErrorAction SilentlyContinue

$env:HTN_DATABASE = $Database
$env:HTN_WORKERS = "$Workers"
$proc = Start-Process -FilePath $Bin -PassThru -NoNewWindow `
    -RedirectStandardOutput $out -RedirectStandardError $err

$base = $null
for ($i = 0; $i -lt 150; $i++) {
    Start-Sleep -Milliseconds 100
    if (Test-Path $out) {
        $line = Get-Content $out | Select-String -Pattern 'listening on (http://\S+)' | Select-Object -First 1
        if ($line) { $base = $line.Matches[0].Groups[1].Value; break }
    }
}
if (-not $base) {
    Get-Content $err -ErrorAction SilentlyContinue
    if (-not $Keep) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue }
    throw "the server did not start"
}
Write-Host "server    $base  (workers=$Workers, db=$Database)"

function Wait-Status([string]$roomId, [string]$want, [int]$tries = 300) {
    $state = $null
    for ($i = 0; $i -lt $tries; $i++) {
        Start-Sleep -Milliseconds 100
        $state = Invoke-RestMethod "$base/api/rooms/$roomId"
        if ($state.room_status -eq $want) { return $state }
        if ($state.room_status -in @("VERIFIED", "ROLLED_BACK", "FAILED") -and $want -ne $state.room_status) {
            return $state
        }
    }
    return $state
}

$procedure = @'
---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 10
---
# Approve one invoice

## Steps

1. [Approve the payout](htn://human/approve)
   - trust: SessionSandbox
   - max_cost_inr: 1
   - outputs: { approved: $.approved, decided_by: $.decided_by }
'@

$created = Invoke-RestMethod -Method Post -Uri "$base/api/rooms" -ContentType 'application/json' `
    -Body (@{ procedure = $procedure; owner_id = "alice"; tenant_id = "tenant-a" } | ConvertTo-Json)
Write-Host ("202       room={0}  status={1}  url={2}" -f $created.room_id, $created.status, $created.room_url)
$roomId = $created.room_id

if ($Workers -eq 0) {
    $queued = Invoke-RestMethod "$base/api/rooms/$roomId"
    Write-Host ("no pool   room_status={0}  attempt_count={1}" -f $queued.room_status, $queued.attempt_count)
} else {
    $parked = Wait-Status $roomId "SUSPENDED"
    Write-Host ("parked    room_status={0}  attempt_count={1}  step={2}" -f $parked.room_status, $parked.attempt_count, $parked.suspended[0].coord)
    Write-Host ("          lease released while it waits: status column = {0}" -f $parked.status)

    $token = $parked.suspended[0].callback_id
    $answer = @{ callback_id = $token; payload = @{ approved = $true; decided_by = "alice" } } | ConvertTo-Json -Depth 4
    $null = Invoke-RestMethod -Method Post -Uri "$base/api/rooms/$roomId/steps/1/human-callback" `
        -ContentType 'application/json' -Body $answer
    Write-Host "callback  accepted, room woken"

    $final = Wait-Status $roomId "VERIFIED"
    Write-Host ("final     room_status={0}  document={1}  revision={2}" -f $final.room_status, $final.status, $final.revision)
    Write-Host ("outputs   {0}" -f ($final.outputs_json | ConvertTo-Json -Compress))
}

$canvas = Invoke-WebRequest "$base/rooms/$roomId" -UseBasicParsing
Write-Host ("canvas    GET /rooms/{0} -> {1}, {2} bytes, EventSource={3}" -f `
    $roomId, $canvas.StatusCode, $canvas.Content.Length, $canvas.Content.Contains("EventSource"))

if ($Keep) {
    Write-Host ""
    Write-Host "server left running: $base"
    Write-Host "canvas:              $base/rooms/$roomId"
    Write-Host "stop it with:        Stop-Process -Id $($proc.Id)"
} else {
    Stop-Process -Id $proc.Id -Force
    Write-Host "server stopped"
}
