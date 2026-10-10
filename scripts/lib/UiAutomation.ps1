<#
    Enough UI Automation to click through the agent's two first-run windows.

    Why this rather than a test hook in the agent: the windows are part of what
    the acceptance test is checking. The notice must be accepted before the
    first capture, and a code path that set a flag instead of showing the window
    would prove nothing about that.

    WPF gives each named element an AutomationId equal to its x:Name, which is
    what these functions look for.
#>

Set-StrictMode -Version Latest

function Wait-ForWindow {
    <#
        Wait for a top-level window of a given process whose title matches a
        pattern.

        A wildcard pattern rather than the exact title, and the reason is a
        trap worth naming: the agent's window titles contain an em dash, and
        Windows PowerShell reads a UTF-8 script file with no byte-order mark as
        ANSI, so an exact title written into this script became mojibake and
        matched nothing. The window appeared on screen and the script reported
        that it never did. Matching on an ASCII fragment cannot go wrong that
        way.

        Polled rather than event-driven on purpose: a WPF window can exist
        before it is interactable, and polling is less prone to a race than
        subscribing to a structure-changed event.
    #>
    param(
        [Parameter(Mandatory)] [int] $ProcessId,
        [Parameter(Mandatory)] [string] $TitleLike,
        [int] $TimeoutSeconds = 30
    )

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    $root = [System.Windows.Automation.AutomationElement]::RootElement

    while ((Get-Date) -lt $deadline) {
        $condition = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $ProcessId)

        $windows = $root.FindAll(
            [System.Windows.Automation.TreeScope]::Children, $condition)

        foreach ($window in $windows) {
            if ($window.Current.Name -like $TitleLike) { return $window }
        }

        Start-Sleep -Milliseconds 400
    }

    return $null
}

function Find-Element {
    param(
        [Parameter(Mandatory)] $Window,
        [Parameter(Mandatory)] [string] $AutomationId,
        [int] $TimeoutSeconds = 10
    )

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)

    while ((Get-Date) -lt $deadline) {
        $condition = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $AutomationId)

        $element = $Window.FindFirst(
            [System.Windows.Automation.TreeScope]::Descendants, $condition)

        if ($element) { return $element }

        Start-Sleep -Milliseconds 300
    }

    throw "No element with AutomationId '$AutomationId' appeared in '$($Window.Current.Name)'."
}

function Set-TextBox {
    <#
        Type into a text box.

        SetValue rather than synthesised keystrokes, with one deliberate extra
        step: the agent enables its button from a TextChanged handler, and a
        ValuePattern.SetValue does raise that. Verified by checking the button
        afterwards rather than assumed.
    #>
    param(
        [Parameter(Mandatory)] $Window,
        [Parameter(Mandatory)] [string] $AutomationId,
        [Parameter(Mandatory)] [string] $Value
    )

    $element = Find-Element -Window $Window -AutomationId $AutomationId
    $pattern = $element.GetCurrentPattern(
        [System.Windows.Automation.ValuePattern]::Pattern)
    $pattern.SetValue($Value)
}

function Get-TextOf {
    param(
        [Parameter(Mandatory)] $Window,
        [Parameter(Mandatory)] [string] $AutomationId,
        [int] $MaxLength = 120
    )

    $element = Find-Element -Window $Window -AutomationId $AutomationId
    $text = $element.Current.Name

    if ($text.Length -gt $MaxLength) { return $text.Substring(0, $MaxLength) + '…' }
    return $text
}

function Invoke-Button {
    param(
        [Parameter(Mandatory)] $Window,
        [Parameter(Mandatory)] [string] $AutomationId,
        [int] $TimeoutSeconds = 15
    )

    $element = Find-Element -Window $Window -AutomationId $AutomationId

    # Waited for rather than clicked blind. The enrol button is disabled until
    # the typed code is the right length, and invoking a disabled button throws
    # a less useful error than saying it never became available.
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while (-not $element.Current.IsEnabled -and (Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 300
    }

    if (-not $element.Current.IsEnabled) {
        throw "The button '$AutomationId' never became enabled."
    }

    $pattern = $element.GetCurrentPattern(
        [System.Windows.Automation.InvokePattern]::Pattern)
    $pattern.Invoke()
}

<#
    Generate one real mouse movement, so Windows records recent input.

    Needed because of something the first end-to-end run showed: UI Automation
    drives a window without generating input, so the workstation looked idle
    the whole time and the agent correctly declined to capture. That is the
    designed behaviour — nobody's idle time should be photographed — so a test
    that wants a real screenshot has to look like a person actually working.

    SendInput and not SetCursorPos. Moving the pointer programmatically does
    not update the last-input time, which the first attempt at this got wrong:
    the pointer twitched, the agent still saw an idle machine, and the run
    failed in the same way. SendInput is injected input and does count.

    A relative move of one pixel and back: the smallest thing that counts,
    leaving the pointer where it was.
#>
function Send-InputNudge {
    if (-not ('Oversee.Nudge' -as [type])) {
        Add-Type -Namespace Oversee -Name Nudge -MemberDefinition @'
[System.Runtime.InteropServices.StructLayout(System.Runtime.InteropServices.LayoutKind.Sequential)]
public struct MouseInput {
    public int dx;
    public int dy;
    public uint mouseData;
    public uint dwFlags;
    public uint time;
    public System.IntPtr dwExtraInfo;
}

[System.Runtime.InteropServices.StructLayout(System.Runtime.InteropServices.LayoutKind.Sequential)]
public struct Input {
    public uint type;
    public MouseInput mi;
}

[System.Runtime.InteropServices.DllImport("user32.dll", SetLastError = true)]
public static extern uint SendInput(uint count, Input[] inputs, int size);

public static uint Move(int dx, int dy) {
    var input = new Input();
    input.type = 0;              // INPUT_MOUSE
    input.mi.dx = dx;
    input.mi.dy = dy;
    input.mi.dwFlags = 0x0001;   // MOUSEEVENTF_MOVE, relative
    return SendInput(1, new[] { input }, System.Runtime.InteropServices.Marshal.SizeOf(typeof(Input)));
}
'@
    }

    [Oversee.Nudge]::Move(1, 0) | Out-Null
    Start-Sleep -Milliseconds 60
    [Oversee.Nudge]::Move(-1, 0) | Out-Null
}

<#
    The foreground application's name, asked the way the agent asks it.

    Used to check that the harness actually did what it says. The agent calls
    GetForegroundWindow and declines to capture when there is nothing there, so
    the only honest confirmation is the same question and the same answer.
#>
function Initialize-ForegroundInterop {
    if (-not ("Oversee.Foreground" -as [type])) {
        Add-Type -Namespace Oversee -Name Foreground -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("user32.dll")]
public static extern System.IntPtr GetForegroundWindow();

[System.Runtime.InteropServices.DllImport("user32.dll")]
public static extern uint GetWindowThreadProcessId(System.IntPtr window, out uint processId);

public static uint ForegroundProcessId() {
    var window = GetForegroundWindow();
    if (window == System.IntPtr.Zero) { return 0; }
    uint pid;
    GetWindowThreadProcessId(window, out pid);
    return pid;
}
'@
    }
}

function Get-ForegroundProcessName {
    Initialize-ForegroundInterop

    $pid_ = [Oversee.Foreground]::ForegroundProcessId()
    if ($pid_ -eq 0) { return $null }

    $process = Get-Process -Id $pid_ -ErrorAction SilentlyContinue
    if (-not $process) { return $null }

    return $process.ProcessName
}

<#
    Put a window on screen with the keyboard focus, and say whether it worked.

    The acceptance test needs this because of what the agent does when it
    cannot see what is in front: it declines to capture and records the moment
    as the secure desktop. That is right — a UAC prompt or a session with
    nothing focused must not be photographed — but it means a run with no
    focused window produces only suppressed rows and never a screenshot.

    A window this script owns, rather than Notepad, and both halves of that
    were learned the hard way. Windows 11 Notepad is single-instance: launching
    it hands off to an existing window and the process you started exits, so
    the handle came back null, focus was never set, and the harness reported
    "Notepad is in the foreground" while every capture in that run came back as
    the secure desktop. And killing Notepad afterwards would have closed
    whatever tabs the person had open in it, which is not a thing a test should
    do to somebody's machine.

    So: a plain WPF window in a process of our own, which cannot collide with
    anything the person is using and is safe to close. Topmost and
    self-activating, because a process can bring its own window forward where
    an outside caller is often refused.
#>
function Start-ForegroundApp {
    param(
        [string] $Text = 'Oversee acceptance test. This window is here so the agent has something to photograph.'
    )

    Initialize-ForegroundInterop

    $window = @"
Add-Type -AssemblyName PresentationFramework
`$window = New-Object System.Windows.Window
`$window.Title = 'Oversee acceptance test'
`$window.Width = 1000
`$window.Height = 560
`$window.WindowStartupLocation = 'CenterScreen'
`$window.Topmost = `$true
`$text = New-Object System.Windows.Controls.TextBlock
`$text.Text = '$($Text -replace "'", "''")'
`$text.FontSize = 30
`$text.Margin = '48'
`$text.TextWrapping = 'Wrap'
`$window.Content = `$text
`$window.Add_ContentRendered({ `$window.Activate() | Out-Null })
`$window.ShowDialog() | Out-Null
"@

    $app = Start-Process -FilePath 'powershell.exe' `
        -ArgumentList @('-NoProfile', '-STA', '-WindowStyle', 'Hidden', '-Command', $window) `
        -PassThru

    # Waited for rather than assumed. The previous version announced success
    # without checking and was wrong for a whole run.
    $deadline = (Get-Date).AddSeconds(20)
    while ((Get-Date) -lt $deadline) {
        if ([Oversee.Foreground]::ForegroundProcessId() -eq $app.Id) { break }
        Start-Sleep -Milliseconds 500
    }

    return $app
}

<#
    Bring our window back to the front if something else took it.

    Called on every poll rather than once. Over several minutes a notification,
    an installer, or the agent's own tray menu can steal focus, and a run that
    lost the foreground halfway through would start recording the secure
    desktop again.
#>
function Set-ForegroundApp {
    param([Parameter(Mandatory)] [int] $ProcessId)

    Initialize-ForegroundInterop

    if ([Oversee.Foreground]::ForegroundProcessId() -eq $ProcessId) { return $true }

    try {
        (New-Object -ComObject WScript.Shell).AppActivate($ProcessId) | Out-Null
    }
    catch {
        # Nothing to be done about a refused activation, and the caller can see
        # the result for itself below.
    }

    Start-Sleep -Milliseconds 300
    return ([Oversee.Foreground]::ForegroundProcessId() -eq $ProcessId)
}

<#
    Whether this workstation is locked.

    Worth asking before a run rather than after. A locked machine has no
    foreground window the agent can identify, so it records every moment as the
    secure desktop and never takes a picture — which is exactly right, and
    which makes an acceptance test that wants a screenshot wait four minutes
    for something that was never going to happen.

    Asked by trying to open the input desktop: on a locked machine that is the
    secure desktop and the call is refused.
#>
function Test-WorkstationLocked {
    if (-not ('Oversee.Desktop' -as [type])) {
        Add-Type -Namespace Oversee -Name Desktop -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("user32.dll", SetLastError = true)]
public static extern System.IntPtr OpenInputDesktop(uint flags, bool inherit, uint access);

[System.Runtime.InteropServices.DllImport("user32.dll", SetLastError = true)]
public static extern bool CloseDesktop(System.IntPtr desktop);

public static bool InputDesktopIsReachable() {
    var desktop = OpenInputDesktop(0, false, 0x0001 /* DESKTOP_READOBJECTS */);
    if (desktop == System.IntPtr.Zero) { return false; }
    CloseDesktop(desktop);
    return true;
}
'@
    }

    return -not [Oversee.Desktop]::InputDesktopIsReachable()
}
