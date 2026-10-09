using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;

namespace Oversee.Core.Activity;

/// <summary>
/// Reads the focused window from Windows.
/// </summary>
/// <remarks>
/// Polled rather than hooked. A <c>WinEventHook</c> on
/// <c>EVENT_SYSTEM_FOREGROUND</c> would deliver changes the instant they
/// happen, but it needs a message loop, which means this type could no longer
/// live in a library with no UI, and it puts the agent's callback inside every
/// focus change on the machine. Polling at a few seconds costs one API call and
/// cannot wedge another application. The cost is that a window focused and
/// abandoned between two samples is never seen, which does not matter for
/// measuring how somebody spent an hour.
/// </remarks>
public sealed class Win32ForegroundWatcher : IForegroundWatcher
{
    /// <summary>
    /// Windows captions are capped well below this. Oversized so a long
    /// document title is read whole rather than silently cut, since the title
    /// is what categorisation rules match on.
    /// </summary>
    private const int MaxTitleLength = 1024;

    public ForegroundWindow? Current()
    {
        var window = GetForegroundWindow();
        if (window == IntPtr.Zero)
        {
            // No foreground window at all. Happens during a secure desktop and
            // briefly while the shell is starting.
            return null;
        }

        if (GetWindowThreadProcessId(window, out var processId) == 0 || processId == 0)
        {
            return null;
        }

        var process = ProcessNameOf(processId);
        if (process is null)
        {
            return null;
        }

        return new ForegroundWindow(process, TitleOf(window));
    }

    private static string? ProcessNameOf(uint processId)
    {
        try
        {
            using var process = Process.GetProcessById((int)processId);

            // ProcessName has no extension; the server's rules are written
            // against executable names, so the extension is put back. An
            // administrator writing a rule reads "Code.exe" off the dashboard,
            // not "Code".
            return process.ProcessName + ".exe";
        }
        catch (ArgumentException)
        {
            // Exited between the two calls. Normal, not an error.
            return null;
        }
        catch (InvalidOperationException)
        {
            return null;
        }
    }

    private static string TitleOf(IntPtr window)
    {
        var length = GetWindowTextLength(window);
        if (length <= 0)
        {
            // A window with no caption is still a window. The process name
            // carries the attribution on its own.
            return string.Empty;
        }

        var buffer = new StringBuilder(Math.Min(length, MaxTitleLength) + 1);
        var copied = GetWindowText(window, buffer, buffer.Capacity);
        return copied > 0 ? buffer.ToString() : string.Empty;
    }

    [DllImport("user32.dll")]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll", SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern uint GetWindowThreadProcessId(IntPtr window, out uint processId);

    [DllImport("user32.dll", CharSet = CharSet.Unicode, EntryPoint = "GetWindowTextW")]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern int GetWindowText(IntPtr window, StringBuilder text, int count);

    [DllImport("user32.dll", CharSet = CharSet.Unicode, EntryPoint = "GetWindowTextLengthW")]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern int GetWindowTextLength(IntPtr window);
}

/// <summary>
/// Reads how long since the last keyboard or mouse input.
/// </summary>
/// <remarks>
/// <c>GetLastInputInfo</c> reports system-wide input in tick counts since
/// boot. Two consequences worth knowing.
///
/// It measures input, not attention. Somebody reading a long document without
/// touching anything is counted idle, and somebody who left a script moving
/// the mouse is counted active. That is a limit of what a workstation can
/// observe, and it is why idle time is reported as its own kind rather than
/// subtracted from anything — a reviewer is shown "idle", not "not working",
/// and can draw their own conclusion.
///
/// It does not see input into another session, so on a machine with a switched
/// user this reports idleness for the session the agent runs in, which is the
/// one it is meant to describe.
/// </remarks>
public sealed class Win32IdleDetector : IIdleDetector
{
    public TimeSpan IdleFor()
    {
        var info = LastInputInfo.Create();
        if (!GetLastInputInfo(ref info))
        {
            // Reported as no idleness rather than as an error. Guessing "idle"
            // would invent an empty chair; guessing "active" at worst leaves a
            // stretch attributed to the window that was in front, which is the
            // same thing that happens for a sub-threshold pause.
            return TimeSpan.Zero;
        }

        // Both are 32-bit tick counts that wrap about every 49.7 days. Unsigned
        // subtraction wraps the same way, so the difference stays correct
        // across the boundary — a machine up for two months would otherwise
        // report a negative or enormous idle time, and an enormous one would
        // mark somebody idle for weeks.
        var elapsed = unchecked((uint)Environment.TickCount - info.LastInputTick);
        return TimeSpan.FromMilliseconds(elapsed);
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct LastInputInfo
    {
        public uint Size;
        public uint LastInputTick;

        public static LastInputInfo Create() =>
            new() { Size = (uint)Marshal.SizeOf<LastInputInfo>() };
    }

    [DllImport("user32.dll", SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern bool GetLastInputInfo(ref LastInputInfo info);
}

/// <summary>
/// Reads whether anybody can see the screen.
/// </summary>
/// <remarks>
/// Asked rather than subscribed to. <c>WTSRegisterSessionNotification</c>
/// delivers lock and unlock as window messages, which again needs a message
/// loop; this reads the state on demand, which is all the sampling loop
/// wants. A lock and unlock entirely between two samples is missed, and that
/// is a stretch too short to matter.
///
/// Locked state has no direct query, so it is inferred from whether the
/// current desktop can be opened for reading. While the lock screen is up, the
/// input desktop belongs to the Winlogon secure desktop and this process
/// cannot open it. The same is true during a UAC prompt, which is why a UAC
/// prompt and a lock screen are not distinguished here: both mean the agent
/// cannot see the user's desktop, and the builder reports the stretch rather
/// than leaving a gap.
/// </remarks>
public sealed class Win32SessionWatcher : ISessionWatcher
{
    private const uint DesktopSwitchDesktop = 0x0100;

    public SessionState Current()
    {
        if (IsRemoteSessionDisconnected())
        {
            return SessionState.Disconnected;
        }

        return IsDesktopReadable() ? SessionState.Active : SessionState.Locked;
    }

    private static bool IsDesktopReadable()
    {
        var desktop = OpenInputDesktop(0, false, DesktopSwitchDesktop);
        if (desktop == IntPtr.Zero)
        {
            return false;
        }

        CloseDesktop(desktop);
        return true;
    }

    private static bool IsRemoteSessionDisconnected()
    {
        // WTS_CONNECTSTATE_CLASS: 0 is active, 4 is disconnected.
        const int ConnectStateClass = 14;
        const int Disconnected = 4;

        if (!WTSQuerySessionInformation(
                IntPtr.Zero,
                CurrentSession,
                ConnectStateClass,
                out var buffer,
                out var returned)
            || buffer == IntPtr.Zero)
        {
            return false;
        }

        try
        {
            return returned >= sizeof(int) && Marshal.ReadInt32(buffer) == Disconnected;
        }
        finally
        {
            WTSFreeMemory(buffer);
        }
    }

    private const int CurrentSession = -1;

    [DllImport("user32.dll", SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern IntPtr OpenInputDesktop(uint flags, bool inherit, uint access);

    [DllImport("user32.dll", SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern bool CloseDesktop(IntPtr desktop);

    [DllImport("wtsapi32.dll", SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern bool WTSQuerySessionInformation(
        IntPtr server,
        int sessionId,
        int infoClass,
        out IntPtr buffer,
        out int bytesReturned);

    [DllImport("wtsapi32.dll")]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern void WTSFreeMemory(IntPtr memory);
}
