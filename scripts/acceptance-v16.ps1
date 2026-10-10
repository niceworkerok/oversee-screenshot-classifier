<#
.SYNOPSIS
    Milestone B acceptance test: a Windows agent enrols, consents, uploads a
    screenshot, and it is visible in the database under the right device.

.DESCRIPTION
    Runs the whole product end to end on one machine, with nothing stubbed. It
    starts a real Django server on loopback, issues a real enrolment code,
    launches the real WPF agent, drives the two windows a person would click
    through, waits for a screenshot of this screen to reach the server, and
    then reads it back out of the database.

    The agent is driven through Windows UI Automation rather than through a
    test hook, because the two dialogs are part of what is being tested. The
    notice has to be accepted before the first capture, and a code path that
    skipped the window would not prove that.

    Server state is isolated: its own SQLite file and media directory under
    the run directory, so this never touches the development database.

    The agent's own state is not isolated — it keeps its credentials and spool
    in %ProgramData%\Oversee\Agent by design — so by default this DELETES that
    directory to get a clean enrolment. Pass -KeepAgentData to leave it alone,
    in which case an already-enrolled agent will skip the setup window.

.EXAMPLE
    pwsh -File scripts/acceptance-v16.ps1
#>

[CmdletBinding()]
param(
    [int] $Port = 8765,
    [int] $TimeoutSeconds = 240,
    [switch] $KeepAgentData
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$repo = Split-Path -Parent $PSScriptRoot
$server = Join-Path $repo 'server'
$client = Join-Path $repo 'client'
$run = Join-Path $env:TEMP ('oversee-acceptance-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
$agentData = Join-Path $env:ProgramData 'Oversee\Agent'
$baseUrl = "http://127.0.0.1:$Port"

New-Item -ItemType Directory -Path $run -Force | Out-Null

# uv is installed per-user and is not always on PATH in a non-login shell.
$env:PATH = (Join-Path $env:USERPROFILE ".local\bin") + ";" + $env:PATH

$env:DJANGO_SETTINGS_MODULE = 'oversee.settings.dev'
$env:OVERSEE_DB_PATH = Join-Path $run 'acceptance.sqlite3'
$env:OVERSEE_MEDIA_ROOT = Join-Path $run 'media'
$env:OVERSEE_LOG_FORMAT = 'console'
# The agent checks in, reports intervals and polls policy on its own schedule;
# the defaults are fine, but the enrolment endpoint is rate limited per address
# and a repeated run would trip it.
$env:OVERSEE_ENROLLMENT_RATE = '100/min'

$serverProcess = $null
$agentProcess = $null
$foregroundApp = $null

function Step([string] $message) {
    Write-Host ''
    Write-Host "== $message" -ForegroundColor Cyan
}

function Fail([string] $message) {
    Write-Host ''
    Write-Host "FAILED: $message" -ForegroundColor Red
    exit 1
}

<#
    Run a native command without Windows PowerShell turning its stderr into a
    fatal error.

    Needed rather than tidy. Under $ErrorActionPreference = 'Stop', Windows
    PowerShell wraps every stderr line from an executable in an ErrorRecord and
    stops the script — so Django writing one informational line to stderr at
    startup killed this script before it did anything. Exit codes are checked
    explicitly instead, which is the thing that actually says whether a command
    worked.
#>
function Invoke-Native([scriptblock] $action) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $action
    }
    finally {
        $ErrorActionPreference = $previous
    }
}

<#
    Run a block of Python inside the Django project and return its output.

    The code goes via a file and a one-line exec rather than down the shell's
    standard input, because `manage.py shell` reading piped input still behaves
    interactively: it echoes prompts and the printed result does not come back
    reliably. A file also means the exact script that ran is left in the run
    directory for anybody reading a failure afterwards.
#>
function Invoke-Django([string] $code, [string] $name) {
    $path = Join-Path $run "$name.py"
    Set-Content -Path $path -Value $code -Encoding utf8

    Push-Location $server
    try {
        # Standard error goes to a log rather than the console: this is called
        # every few seconds while waiting for a capture, and Django's startup
        # logging would bury the one line that matters.
        $log = Join-Path $run 'django-shell.err.log'
        # utf-8-sig, because Windows PowerShell's Set-Content writes a
        # byte-order mark and Python reads it as an invalid character on the
        # first line.
        $script = "exec(open(r'$path', encoding='utf-8-sig').read())"
        $output = Invoke-Native {
            & uv run python manage.py shell -c $script 2>>$log
        }

        if ($LASTEXITCODE -ne 0) {
            Write-Host ($output | Out-String)
            Get-Content $log -Tail 30 -ErrorAction SilentlyContinue | Write-Host
            Fail "the Django shell returned an error"
        }

        return ($output | Out-String)
    }
    finally {
        Pop-Location
    }
}

try {
    # ---- the agent under test ------------------------------------------
    Step 'Building the agent (Release)'
    Push-Location $client
    try {
        Invoke-Native { & dotnet build -c Release -v q --nologo }
        if ($LASTEXITCODE -ne 0) { Fail 'the client build failed' }
    }
    finally {
        Pop-Location
    }

    $exe = Join-Path $client 'Oversee.Agent\bin\Release\net10.0-windows\Oversee.Agent.exe'
    if (-not (Test-Path $exe)) { Fail "the agent executable is missing: $exe" }

    if (-not $KeepAgentData) {
        Step "Clearing the agent's local state"
        # Deliberate and announced. A previously enrolled agent would skip the
        # setup window, and then this script would not be testing enrolment.
        if (Test-Path $agentData) {
            Remove-Item -Recurse -Force $agentData
            Write-Host "Deleted $agentData"
        }
        else {
            Write-Host "Nothing to clear at $agentData"
        }
    }

    # ---- the server ------------------------------------------------------
    Step 'Preparing the server'
    Push-Location $server
    try {
        $log = Join-Path $run 'migrate.err.log'
        Invoke-Native { & uv run python manage.py migrate --no-input 2>>$log } | Out-Null
        if ($LASTEXITCODE -ne 0) {
            Get-Content $log -Tail 30 -ErrorAction SilentlyContinue | Write-Host
            Fail 'migrations failed'
        }
    }
    finally {
        Pop-Location
    }

    $setup = @'
from datetime import timedelta
from apps.org.models import Organization
from apps.org.services import create_policy
from apps.devices.services import issue_enrollment_token

org = Organization.objects.create(name="Acceptance", slug="acceptance")
policy = create_policy(
    org,
    disclosure_text=(
        "This computer is monitored by Oversee during working hours. Screenshots are "
        "taken periodically and kept for 30 days. Your supervisor can see them, and "
        "every time one is opened it is recorded."
    ),
    activate=True,
    capture_interval_seconds=30,
    interval_jitter_pct=0,
    heartbeat_interval_seconds=30,
    policy_poll_interval_seconds=60,
    retention_days=30,
)
issued = issue_enrollment_token(org, policy, note="acceptance test", lifetime=timedelta(minutes=30))
print("ENROLMENT_CODE=" + issued.plaintext)
'@

    $output = Invoke-Django $setup "setup"
    $code = $null
    if ($output -match '(?m)^ENROLMENT_CODE=(.+)$') { $code = $Matches[1].Trim() }
    if (-not $code) {
        Write-Host $output
        Fail 'no enrolment code was issued'
    }
    Write-Host "Enrolment code: $code"

    Step "Starting the server on $baseUrl"
    Push-Location $server
    try {
        $serverProcess = Start-Process -FilePath 'uv' `
            -ArgumentList @('run', 'python', 'manage.py', 'runserver', "127.0.0.1:$Port", '--noreload') `
            -PassThru -WindowStyle Hidden `
            -RedirectStandardOutput (Join-Path $run 'server.out.log') `
            -RedirectStandardError (Join-Path $run 'server.err.log')
    }
    finally {
        Pop-Location
    }

    $ready = $false
    foreach ($attempt in 1..40) {
        try {
            Invoke-WebRequest -Uri "$baseUrl/healthz" -UseBasicParsing -TimeoutSec 2 | Out-Null
            $ready = $true
            break
        }
        catch {
            Start-Sleep -Milliseconds 500
        }
    }
    if (-not $ready) {
        Get-Content (Join-Path $run 'server.err.log') -ErrorAction SilentlyContinue | Write-Host
        Fail 'the server did not come up'
    }
    Write-Host 'Server is answering.'

    # ---- the agent, driven as a person would ----------------------------
    Step 'Launching the agent'
    Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
    $agentProcess = Start-Process -FilePath $exe -PassThru

    . (Join-Path $PSScriptRoot 'lib\UiAutomation.ps1')

    Step 'Setting up this computer'
    $setupWindow = Wait-ForWindow -ProcessId $agentProcess.Id -TitleLike '*set up this computer*' -TimeoutSeconds 30
    if (-not $setupWindow) { Fail 'the setup window never appeared' }

    Set-TextBox -Window $setupWindow -AutomationId 'ServerText' -Value $baseUrl
    Set-TextBox -Window $setupWindow -AutomationId 'CodeText' -Value $code
    Invoke-Button -Window $setupWindow -AutomationId 'EnrolButton'
    Write-Host "Entered the code against $baseUrl."

    Step 'Accepting the monitoring notice'
    $noticeWindow = Wait-ForWindow -ProcessId $agentProcess.Id -TitleLike '*monitoring notice*' -TimeoutSeconds 60
    if (-not $noticeWindow) { Fail 'the monitoring notice never appeared' }

    $notice = Get-TextOf -Window $noticeWindow -AutomationId 'DisclosureText'
    Write-Host "The notice says: $notice"

    Invoke-Button -Window $noticeWindow -AutomationId 'AcceptButton'
    Write-Host 'Accepted.'

    Step 'Opening an application, as a person at this machine would have'
    # Without something focused the agent cannot see what is in front, so it
    # declines to capture and records the moment as the secure desktop. That is
    # the right behaviour and it is tested; it just means this run would never
    # produce a screenshot.
    $foregroundApp = Start-ForegroundApp
    Write-Host "Notepad is in the foreground (pid $($foregroundApp.Id))."

    # ---- what reached the server ----------------------------------------
    Step "Waiting for a screenshot (capture interval is 30s, timeout ${TimeoutSeconds}s)"

    $check = @'
import json
from django.db.models import Count

from apps.captures.models import CaptureGroup, LiveFrame, Screenshot
from apps.devices.models import ConsentRecord, Device

shot = Screenshot.objects.select_related("device", "asset", "group").order_by("captured_at").first()
print("RESULT=" + json.dumps({
    "devices": Device.objects.count(),
    "consents": ConsentRecord.objects.count(),
    "screenshots": Screenshot.objects.count(),
    "groups": CaptureGroup.objects.count(),
    "suppressed": dict(
        CaptureGroup.objects.exclude(suppressed="").exclude(suppressed=None)
        .values_list("suppressed")
        .annotate(n=Count("suppressed"))
    ),
    "live_frames": LiveFrame.objects.count(),
    "shot": None if shot is None else {
        "id": str(shot.id),
        "device": shot.device.hostname,
        "device_id": str(shot.device.id),
        "device_status": shot.device.status,
        "captured_at": shot.captured_at.isoformat(),
        "display_index": shot.display_index,
        "reason": shot.group.reason,
        "suppressed": shot.group.suppressed,
        "foreground": shot.group.foreground_process,
        "width": shot.asset.width,
        "height": shot.asset.height,
        "bytes": shot.asset.byte_size,
        "sha256": shot.asset.sha256[:16],
        "format": shot.asset.image_format,
    },
}))
'@

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    $result = $null
    while ((Get-Date) -lt $deadline) {
        # Look like somebody is at the keyboard. Without this the workstation
        # is idle, the agent declines to capture, and the acceptance test
        # measures the agent's idle handling instead of its uploads.
        Send-InputNudge

        $output = Invoke-Django $check "check"
        if ($output -match '(?m)^RESULT=(.+)$') {
            $result = $Matches[1] | ConvertFrom-Json
            if ($result.screenshots -gt 0) { break }
            Write-Host ("  devices={0} consents={1} groups={2} suppressed={3} screenshots={4} live={5}" -f `
                    $result.devices, $result.consents, $result.groups, ($result.suppressed | ConvertTo-Json -Compress), `
                    $result.screenshots, $result.live_frames)
        }
        Start-Sleep -Seconds 10
    }

    if (-not $result) { Fail 'the database could not be read' }
    if ($result.screenshots -eq 0) {
        Fail "no screenshot arrived within ${TimeoutSeconds}s (devices=$($result.devices), consents=$($result.consents))"
    }

    Step 'Acceptance'
    if ($result.consents -eq 0) { Fail "a screenshot arrived with no consent on record" }

    $result.shot | Format-List | Out-String | Write-Host
    Write-Host 'A Windows agent enrolled, consented, uploaded a screenshot of this screen,' -ForegroundColor Green
    Write-Host 'and it is in the database under the right device.' -ForegroundColor Green
    Write-Host ''
    Write-Host "Run directory (database, media, server logs): $run"
}
finally {
    if ($foregroundApp -and -not $foregroundApp.HasExited) {
        Stop-Process -Id $foregroundApp.Id -Force -ErrorAction SilentlyContinue
    }

    if ($agentProcess -and -not $agentProcess.HasExited) {
        $agentProcess.CloseMainWindow() | Out-Null
        Start-Sleep -Seconds 2
        if (-not $agentProcess.HasExited) { Stop-Process -Id $agentProcess.Id -Force }
    }

    if ($serverProcess -and -not $serverProcess.HasExited) {
        # The whole tree, not just the top process. `uv run` launches uv, which
        # launches another uv, which launches python; stopping only the first
        # leaves python alive holding the redirected output handles, and this
        # script then never finishes because its own console pipeline stays
        # open. Found exactly that way.
        Invoke-Native { & taskkill /T /F /PID $serverProcess.Id } | Out-Null
    }
}
