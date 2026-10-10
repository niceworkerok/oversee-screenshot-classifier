using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Interop;

namespace Oversee.Agent.Views;

/// <summary>
/// Removes the close button from a window's title bar.
/// </summary>
/// <remarks>
/// WPF has no property for this. <c>ResizeMode="NoResize"</c> hides minimise
/// and maximise but leaves close, and <c>WindowStyle="None"</c> throws away the
/// whole title bar — which would make the disclosure look like a pop-up advert
/// rather than something official, exactly the wrong impression for the one
/// screen that has to be taken seriously.
///
/// So the button is removed from the system menu instead, which leaves a normal
/// window that simply has nothing to close. The keyboard paths are blocked
/// separately in the window itself, because removing the button does not
/// disable Alt+F4.
/// </remarks>
internal static class WindowChrome
{
    private const int GwlStyle = -16;
    private const int WsSysMenu = 0x80000;

    public static void RemoveCloseButton(Window window)
    {
        ArgumentNullException.ThrowIfNull(window);

        var handle = new WindowInteropHelper(window).Handle;
        if (handle == IntPtr.Zero)
        {
            // Called before the window has a handle. Not worth throwing over:
            // the keyboard and closing guards still hold, so the worst case is
            // a close button that does nothing.
            return;
        }

        var style = GetWindowLong(handle, GwlStyle);
        SetWindowLong(handle, GwlStyle, style & ~WsSysMenu);
    }

    [DllImport("user32.dll", EntryPoint = "GetWindowLongPtrW", SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern int GetWindowLong(IntPtr window, int index);

    [DllImport("user32.dll", EntryPoint = "SetWindowLongPtrW", SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern int SetWindowLong(IntPtr window, int index, int value);
}
