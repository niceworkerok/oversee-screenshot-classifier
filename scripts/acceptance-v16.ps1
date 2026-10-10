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

    With -Manual it stops driving and lets you do it. The server, the policy
    and the enrolment code are set up as usual and the agent is started, but
    the code is printed for you to type and the notice is yours to read and
    accept. It then watches the database and prints each screenshot as it
    arrives, until you press a key. Nothing fails in this mode — it is for
    looking at the product, not for judging it.

.EXAMPLE
    pwsh -File scripts/acceptance-v16.ps1

.EXAMPLE
    pwsh -File scripts/acceptance-v16.ps1 -Manual
#>

[CmdletBinding()]
param(
    [int] $Port = 8765,
    [int] $TimeoutSeconds = 240,
    [switch] $KeepAgentData,
    [switch] $Manual
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

# A driven run is finished in four minutes; a run you are clicking through
# yourself is not, and a watch that stopped while you were still looking at it
# would be no use. Only when the caller did not say otherwise.
if ($Manual -and -not $PSBoundParameters.ContainsKey('TimeoutSeconds')) {
    $TimeoutSeconds = 900
}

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
    Whether the person watching has pressed a key.

    Wrapped, because reading the console throws when this script's input is
    redirected, which is how it runs from a pipeline. There, a keypress is not
    coming, so the answer is no and the timeout is what ends the watch.
#>
function Test-StopRequested {
    try {
        if (-not [Console]::KeyAvailable) { return $false }
        [Console]::ReadKey($true) | Out-Null
        return $true
    }
    catch {
        return $false
    }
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

    # The agent reads its server address from a file beside the executable
    # rather than from anybody typing it, so the harness writes that file the
    # way an administrator would when installing.
    $configPath = Join-Path (Split-Path $exe) 'oversee.config.json'
    Set-Content -Path $configPath -Encoding utf8 -Value "{ `"serverBaseUrl`": `"$baseUrl`" }"
    Write-Host "Pointed the agent at $baseUrl via $configPath"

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

    # ---- the agent -------------------------------------------------------
    Step 'Launching the agent'
    Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
    $agentProcess = Start-Process -FilePath $exe -PassThru

    . (Join-Path $PSScriptRoot 'lib\UiAutomation.ps1')

    # Said up front, because the alternative is waiting out the whole timeout
    # for something that was never going to happen. A locked machine has no
    # foreground window the agent can identify, so it records every moment as
    # the secure desktop and takes no picture — which is the behaviour this
    # product is supposed to have.
    if (Test-WorkstationLocked) {
        Write-Host ''
        Write-Host 'This workstation is locked. The agent will enrol and check in, but it will' -ForegroundColor Yellow
        Write-Host 'record every moment as the secure desktop rather than photograph a lock' -ForegroundColor Yellow
        Write-Host 'screen, so no screenshot will arrive until somebody signs in.' -ForegroundColor Yellow
    }

    if ($Manual) {
        Write-Host ''
        Write-Host '  ---------------------------------------------------------------'
        Write-Host '   The agent is running and its setup window should be on screen.'
        Write-Host ''
        Write-Host "   Enrolment code:  $code" -ForegroundColor Yellow
        Write-Host ""
        Write-Host "   (the server address is already set to $baseUrl in oversee.config.json)"
        Write-Host ''
        Write-Host '   Type those in, then read the notice and accept it. Monitoring'
        Write-Host '   does not start until you do — that is the point of it.'
        Write-Host '  ---------------------------------------------------------------'
    }
    else {
        Step 'Setting up this computer'
        $setupWindow = Wait-ForWindow -ProcessId $agentProcess.Id -TitleLike '*set up this computer*' -TimeoutSeconds 30
        if (-not $setupWindow) { Fail 'the setup window never appeared' }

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
        # declines to capture and records the moment as the secure desktop. That
        # is the right behaviour and it is tested; it just means this run would
        # never produce a screenshot. Not needed when somebody is really here.
        $foregroundApp = Start-ForegroundApp

        # Checked rather than announced. The previous version printed that the
        # window was in front without asking, and was wrong for a whole run —
        # every capture came back as the secure desktop and the log claimed
        # otherwise.
        if ([Oversee.Foreground]::ForegroundProcessId() -eq $foregroundApp.Id) {
            Write-Host "A window of ours is in the foreground (pid $($foregroundApp.Id))."
        }
        else {
            Write-Host ("Could not take the foreground; it belongs to {0}. Captures will be " +
                "recorded as the secure desktop." -f (Get-ForegroundProcessName)) -ForegroundColor Yellow
        }
    }

    # ---- what reached the server ----------------------------------------
    if ($Manual) {
        Step "Watching the database (capture interval is 30s; press any key to finish)"
    }
    else {
        Step "Waiting for a screenshot (capture interval is 30s, timeout ${TimeoutSeconds}s)"
    }

    $check = @'
import json
from django.db.models import Count

from apps.captures.models import CaptureGroup, LiveFrame, Screenshot
from apps.devices.models import ConsentRecord, Device

def describe(shot):
    return {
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
    }


# Every screenshot rather than only the first, so a run somebody is watching
# can report each one as it lands. Capped, because a long session should not
# reprint its whole history every ten seconds.
shots = list(
    Screenshot.objects.select_related("device", "asset", "group").order_by("captured_at")[:200]
)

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
    "shot": describe(shots[0]) if shots else None,
    "shots": [describe(shot) for shot in shots],
}))
'@

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    $result = $null
    $reported = New-Object 'System.Collections.Generic.HashSet[string]'

    while ((Get-Date) -lt $deadline) {
        if ($Manual) {
            if (Test-StopRequested) { break }
        }
        else {
            # Look like somebody is at the keyboard. Without this the
            # workstation is idle, the agent declines to capture, and the test
            # measures the agent's idle handling instead of its uploads. Not
            # needed when somebody is really here.
            Send-InputNudge

            # And keep our window in front. Over four minutes a notification or
            # an installer can take the foreground, and from that moment the
            # agent would correctly record the secure desktop instead.
            if ($foregroundApp) { Set-ForegroundApp -ProcessId $foregroundApp.Id | Out-Null }
        }

        $output = Invoke-Django $check "check"
        if ($output -match '(?m)^RESULT=(.+)$') {
            $result = $Matches[1] | ConvertFrom-Json

            if (-not $Manual -and $result.screenshots -gt 0) { break }

            Write-Host ("  devices={0} consents={1} groups={2} suppressed={3} screenshots={4} live={5}" -f `
                    $result.devices, $result.consents, $result.groups, ($result.suppressed | ConvertTo-Json -Compress), `
                    $result.screenshots, $result.live_frames)

            if ($Manual) {
                # One line per new screenshot, so the thing you are watching is
                # the product working rather than a counter going up.
                foreach ($shot in $result.shots) {
                    if ($reported.Add($shot.id)) {
                        Write-Host ("    {0}  display {1}  {2}x{3}  {4:n0} bytes  foreground: {5}" -f `
                                $shot.captured_at, $shot.display_index, $shot.width, $shot.height, `
                                $shot.bytes, $shot.foreground) -ForegroundColor Green
                    }
                }
            }
        }

        Start-Sleep -Seconds 10
    }

    if (-not $result) { Fail 'the database could not be read' }

    if ($Manual) {
        # Nothing fails here. This mode is for looking at the product, and a
        # red FAILED because somebody took their time reading the notice would
        # say something untrue.
        Step 'What is on the server'

        Write-Host ("Devices: {0}   consents: {1}   capture moments: {2}   screenshots: {3}   live frames: {4}" -f `
                $result.devices, $result.consents, $result.groups, $result.screenshots, $result.live_frames)

        if ($result.screenshots -gt 0) {
            Write-Host ''
            Write-Host 'The newest screenshot on the server:'
            $result.shots[-1] | Format-List | Out-String | Write-Host

            # There is no page that shows a screenshot yet, and there will not
            # be until V17 — the admin deliberately does not list them, because
            # every view of one has to be logged. So the files are the answer.
            Write-Host "The image files are under $(Join-Path $run 'media\blobs')."
            Write-Host 'Open one in any image viewer; they are WebP.'
        }
        else {
            Write-Host ''
            Write-Host 'No screenshot arrived. The usual reasons, in order of likelihood:'
            Write-Host '  - the notice has not been accepted yet, so monitoring has not started'
            Write-Host '  - nothing was in the foreground, which the agent records as the secure'
            Write-Host '    desktop rather than photographing something it cannot identify'
            Write-Host '  - less than one capture interval has passed'
            Write-Host "Server log: $(Join-Path $run 'server.err.log')"
        }
    }
    else {
        if ($result.screenshots -eq 0) {
            $why = if (Test-WorkstationLocked) {
                'This workstation is locked, so there was nothing the agent was allowed to photograph.'
            }
            elseif ($result.suppressed.PSObject.Properties.Name -contains 'secure_desktop') {
                'Every moment came back as the secure desktop, which means nothing was in the ' +
                'foreground the agent could identify.'
            }
            else {
                "Suppression reasons: $($result.suppressed | ConvertTo-Json -Compress)."
            }

            Fail ("no screenshot arrived within ${TimeoutSeconds}s " +
                "(devices=$($result.devices), consents=$($result.consents)). $why")
        }

        Step 'Acceptance'
        if ($result.consents -eq 0) { Fail "a screenshot arrived with no consent on record" }

        $result.shot | Format-List | Out-String | Write-Host
        Write-Host 'A Windows agent enrolled, consented, uploaded a screenshot of this screen,' -ForegroundColor Green
        Write-Host 'and it is in the database under the right device.' -ForegroundColor Green
    }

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
