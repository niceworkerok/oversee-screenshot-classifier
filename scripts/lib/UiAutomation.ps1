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
    Put an ordinary application on screen with the keyboard focus.

    The acceptance test needs this because of what the agent does when it
    cannot see what is in front: it declines to capture and records the moment
    as the secure desktop. That is right — a UAC prompt or a session with
    nothing focused must not be photographed — but it means a run with no
    focused window produces only suppressed rows and never a screenshot.

    Notepad, because it is on every Windows machine, is not on any blocklist,
    and whatever is typed into it is visible in the screenshot the test then
    reads back out of the database.
#>
function Start-ForegroundApp {
    param(
        [string] $Text = 'Working on the Oversee acceptance test.'
    )

    $app = Start-Process -FilePath 'notepad.exe' -PassThru
    Start-Sleep -Seconds 2

    Add-Type -Namespace Oversee -Name Focus -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("user32.dll")]
public static extern bool SetForegroundWindow(System.IntPtr handle);
'@ -ErrorAction SilentlyContinue

    $window = Wait-ForWindow -ProcessId $app.Id -TitleLike '*Notepad*' -TimeoutSeconds 15
    if ($window) {
        [Oversee.Focus]::SetForegroundWindow([System.IntPtr] $window.Current.NativeWindowHandle) | Out-Null

        # Typed through the window's own text pattern rather than as
        # keystrokes, because keystrokes go wherever the focus actually is and
        # this is only here to put something legible on screen.
        $edit = $window.FindFirst(
            [System.Windows.Automation.TreeScope]::Descendants,
            (New-Object System.Windows.Automation.PropertyCondition(
                [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
                [System.Windows.Automation.ControlType]::Document)))

        if ($edit) {
            try {
                $edit.GetCurrentPattern(
                    [System.Windows.Automation.ValuePattern]::Pattern).SetValue($Text)
            }
            catch {
                # Some Notepad builds expose the text area without a value
                # pattern. A blank window is still a legible screenshot.
            }
        }
    }

    return $app
}
