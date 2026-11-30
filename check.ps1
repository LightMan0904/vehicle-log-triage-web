param(
    [string]$BindHost = '127.0.0.1',
    [int]$Port = 8765,
    [int]$TimeoutSec = 5
)
$ErrorActionPreference = 'SilentlyContinue'
$url = "http://{0}:{1}/api/health" -f $BindHost, $Port
try {
    $r = Invoke-RestMethod -Uri $url -TimeoutSec $TimeoutSec
    if ($r -and $r.ok) {
        "OK version={0} storage={1} users={2} cases={3}" -f $r.version, $r.storage, $r.counts.users, $r.counts.cases
        exit 0
    }
    "FAIL: unhealthy response from $url"
    exit 1
} catch {
    "FAIL: $url -> {0}" -f $_.Exception.Message
    exit 1
}
