[CmdletBinding()]
param(
    [ValidateRange(1, 1000000)]
    [int]$MaxSlices = 1000000,
    [ValidateRange(0, 60)]
    [int]$PauseSeconds = 1,
    # A manifest-backed slice may outlive the old three-minute HTTP limit. The
    # gateway safely serializes it after disconnect, but the client must remain
    # attached long enough to persist the resulting cursor checkpoint.
    [ValidateRange(180, 86400)]
    [int]$RequestTimeoutSeconds = 21600
)

$ErrorActionPreference = 'Stop'

# Resumable manifest indexer.  It makes only loopback requests to the running
# gateway.  The gateway owns all manifest validation and never follows a path
# outside the C/E manifest lists.  State is append-only enough for an operator
# to resume after a reboot without trusting a stale cursor.
$gateway = 'http://127.0.0.1:8077/v1/local-retrieval/refresh'
$state = Join-Path (Split-Path -Parent $PSScriptRoot) 'state\local_retrieval_refresh.json'
$offset = 0
if (Test-Path -LiteralPath $state) {
    try {
        $saved = Get-Content -LiteralPath $state -Raw | ConvertFrom-Json
        if ($null -ne $saved.next_offset -and [int]$saved.next_offset -ge 0) { $offset = [int]$saved.next_offset }
    } catch { $offset = 0 }
}
for ($slice = 1; $slice -le $MaxSlices; $slice++) {
    $receipt = Invoke-RestMethod -Method Post -Uri $gateway -ContentType 'application/json' `
        -Body (@{ offset = $offset; max_paths = 5000 } | ConvertTo-Json -Compress) -TimeoutSec $RequestTimeoutSeconds -ErrorAction Stop
    $required = @('indexed', 'denied', 'generation', 'next_offset')
    $missing = @($required | Where-Object { $receipt.PSObject.Properties.Name -notcontains $_ })
    if ($missing.Count -gt 0) {
        throw "refresh response is missing required fields: $($missing -join ', ')"
    }
    if ($null -eq $receipt.indexed -or $receipt.indexed -notmatch '^\d+$' -or
        $null -eq $receipt.denied -or $receipt.denied -notmatch '^\d+$' -or
        [string]::IsNullOrWhiteSpace([string]$receipt.generation) -or
        ($null -ne $receipt.next_offset -and $receipt.next_offset -notmatch '^\d+$')) {
        throw 'refresh response has invalid field values'
    }
    $record = [ordered]@{ updated_at = (Get-Date).ToUniversalTime().ToString('o'); offset = $offset; next_offset = $receipt.next_offset; indexed = $receipt.indexed; denied = $receipt.denied; generation = $receipt.generation }
    $record | ConvertTo-Json | Set-Content -LiteralPath $state -Encoding utf8
    Write-Host ("slice {0}: offset={1}; indexed={2}; denied={3}; next={4}" -f $slice, $offset, $receipt.indexed, $receipt.denied, $receipt.next_offset)
    if ($null -eq $receipt.next_offset) { exit 0 }
    $offset = [int]$receipt.next_offset
    if ($PauseSeconds -gt 0) { Start-Sleep -Seconds $PauseSeconds }
}
# A bounded scheduled slice is a successful checkpoint, not a task failure.
# The saved non-null cursor is the authoritative signal that more work remains.
exit 0
