using System.Runtime.InteropServices;

namespace Oversee.Agent.Tray;

/// <summary>Win32 calls the tray shell needs.</summary>
internal static class NativeMethods
{
    /// <summary>
    /// Releases an icon handle produced by <c>Bitmap.GetHicon</c>.
    /// </summary>
    /// <remarks>
    /// GetHicon hands back a handle the caller owns, and the garbage collector
    /// knows nothing about it. The agent redraws its icon on every state change
    /// and runs for weeks, so a handle leaked per change is a process that
    /// eventually cannot create another one — and an agent that cannot show its
    /// indicator stops.
    ///
    /// Plain DllImport rather than the source-generated LibraryImport, which
    /// requires AllowUnsafeBlocks across the whole project. Turning unsafe code
    /// on for the UI shell to save one marshalling stub is the wrong trade.
    /// </remarks>
    [DllImport("user32.dll", SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    internal static extern bool DestroyIcon(IntPtr icon);
}
