using System.Runtime.InteropServices;

namespace Oversee.Core.Capture;

/// <summary>
/// Makes this process see monitors at their real resolution.
/// </summary>
/// <remarks>
/// Without this, Windows lies to the process for compatibility. A 3000x2000
/// panel at 200% scaling is reported as 1500x1000, and a capture taken against
/// those numbers is either cropped to a quarter of the screen or stretched by
/// the system on the way out. Either way a reviewer is shown something the
/// person was not looking at, which is the one thing a monitoring tool cannot
/// get wrong.
///
/// Per-monitor awareness specifically, not just "system aware". System
/// awareness takes the primary display's scaling and applies it everywhere, so
/// a laptop at 200% docked to an external monitor at 100% gets one of the two
/// wrong — and that pair is the common case for the developers this watches.
///
/// An application manifest is the better place for this, because the manifest
/// takes effect before any code runs and so cannot be beaten by something that
/// touches a window first. That belongs with packaging; this call exists so the
/// pipeline is correct when run from a test host or a console harness that has
/// no manifest of its own.
/// </remarks>
public static class DpiAwareness
{
    // -4. Per-monitor v2: child windows and non-client areas scale too, and
    // dialogs inherit it. v1 left the window frame at the wrong scale.
    private static readonly IntPtr PerMonitorAwareV2 = new(-4);

    private static int _state;

    /// <summary>
    /// What happened the first time <see cref="Ensure"/> was called.
    /// </summary>
    public enum Outcome
    {
        /// <summary>Not attempted yet.</summary>
        Unknown = 0,

        /// <summary>This call set per-monitor v2 awareness.</summary>
        Applied = 1,

        /// <summary>
        /// Already set, by a manifest or an earlier call. Reported rather than
        /// treated as failure: a manifest having got there first is the
        /// outcome we want.
        /// </summary>
        AlreadySet = 2,

        /// <summary>
        /// The API is absent. Only on Windows older than 1703, which this
        /// product does not support, so it is recorded rather than handled.
        /// </summary>
        Unsupported = 3,
    }

    /// <summary>
    /// Ask for per-monitor DPI awareness. Safe to call repeatedly; only the
    /// first call does anything.
    /// </summary>
    public static Outcome Ensure()
    {
        // Interlocked rather than a lock: several workers start at once, and
        // the only thing that matters is that exactly one of them calls into
        // Windows.
        var existing = Interlocked.CompareExchange(ref _state, (int)Outcome.Unknown, (int)Outcome.Unknown);
        if (existing != (int)Outcome.Unknown)
        {
            return (Outcome)existing;
        }

        var result = Apply();
        Interlocked.CompareExchange(ref _state, (int)result, (int)Outcome.Unknown);
        return (Outcome)_state;
    }

    /// <summary>The outcome of the first <see cref="Ensure"/> call.</summary>
    public static Outcome Current => (Outcome)Volatile.Read(ref _state);

    private static Outcome Apply()
    {
        try
        {
            if (SetProcessDpiAwarenessContext(PerMonitorAwareV2))
            {
                return Outcome.Applied;
            }

            // ERROR_ACCESS_DENIED is what Windows returns when awareness has
            // already been set, which a manifest does. That is success for our
            // purposes, so it is told apart from a real failure.
            const int ErrorAccessDenied = 5;
            return Marshal.GetLastWin32Error() == ErrorAccessDenied
                ? Outcome.AlreadySet
                : Outcome.Unsupported;
        }
        catch (EntryPointNotFoundException)
        {
            return Outcome.Unsupported;
        }
        catch (DllNotFoundException)
        {
            return Outcome.Unsupported;
        }
    }

    [DllImport("user32.dll", SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern bool SetProcessDpiAwarenessContext(IntPtr value);
}
