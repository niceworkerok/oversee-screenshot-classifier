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

    /// <summary>
    /// Ask Windows to draw this window's title bar dark.
    /// </summary>
    /// <remarks>
    /// WPF has no property for this either. Without it a dark window sits
    /// under a white caption strip, which reads as unfinished rather than as
    /// a choice.
    ///
    /// Best effort by design: the attribute is ignored on builds of Windows
    /// 10 older than 1809, and a title bar that stays light is a cosmetic
    /// disappointment rather than a reason to fail opening the window.
    /// </remarks>
    public static void UseDarkTitleBar(Window window)
    {
        ArgumentNullException.ThrowIfNull(window);

        var handle = new WindowInteropHelper(window).Handle;
        if (handle == IntPtr.Zero)
        {
            return;
        }

        var dark = 1;
        _ = DwmSetWindowAttribute(handle, DwmUseImmersiveDarkMode, ref dark, sizeof(int));
    }

    private const int DwmUseImmersiveDarkMode = 20;

    [DllImport("dwmapi.dll", SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern int DwmSetWindowAttribute(
        IntPtr window, int attribute, ref int value, int size);

    [DllImport("user32.dll", EntryPoint = "GetWindowLongPtrW", SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern int GetWindowLong(IntPtr window, int index);

    [DllImport("user32.dll", EntryPoint = "SetWindowLongPtrW", SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern int SetWindowLong(IntPtr window, int index, int value);
}
