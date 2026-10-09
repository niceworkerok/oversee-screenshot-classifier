using System.Runtime.InteropServices;

namespace Oversee.Core.Capture;

/// <summary>
/// Captures the screen with GDI, the way screenshots have always worked.
/// </summary>
/// <remarks>
/// The fallback path, and the one that always works. It reads the composited
/// desktop out of the screen device context, so it needs no graphics device, no
/// WinRT, and no particular Windows version. On a machine where the modern
/// capture API is unavailable — an older build, some remote session types, a
/// VM with no GPU — this is what runs.
///
/// Two known limits, both of which the pipeline above already handles. Content
/// a player has marked protected comes back black, and so does a display that
/// is powered down; the blank-frame check discards both rather than uploading a
/// black rectangle a reviewer cannot interpret. And it is slower than the
/// modern path, which does not matter at one capture a minute.
///
/// Every handle this takes from Windows is released in a finally block. A
/// leaked device context or bitmap is not a slow leak here: the agent runs for
/// weeks, so a handle lost per capture per display is tens of thousands of
/// handles, and the process dies.
/// </remarks>
public sealed class BitBltScreenSource : IScreenSource
{
    public BitBltScreenSource()
    {
        // Before any device context is taken, so the sizes Windows reports are
        // physical pixels rather than a compatibility fiction.
        DpiAwareness.Ensure();
    }

    public string Name => "bitblt";

    /// <summary>
    /// Always. This is the path that has no requirements, which is what makes
    /// it the fallback.
    /// </summary>
    public bool IsAvailable => true;

    public IReadOnlyList<DisplayInfo> EnumerateDisplays()
    {
        var monitors = new List<IntPtr>();

        var collected = EnumDisplayMonitors(
            IntPtr.Zero,
            IntPtr.Zero,
            (monitor, _, _, _) =>
            {
                monitors.Add(monitor);
                return true;
            },
            IntPtr.Zero);

        if (!collected || monitors.Count == 0)
        {
            throw new ScreenCaptureException(
                "Windows reported no displays. "
                + $"EnumDisplayMonitors returned {collected} with {monitors.Count} monitors.");
        }

        var displays = new List<DisplayInfo>(monitors.Count);
        var index = 0;

        foreach (var monitor in monitors)
        {
            var info = MonitorInfoEx.Create();
            if (!GetMonitorInfo(monitor, ref info))
            {
                // One unreadable monitor must not lose the others: a reviewer
                // seeing one display of two is better than seeing none.
                continue;
            }

            var bounds = info.Monitor;
            displays.Add(new DisplayInfo(
                Index: index++,
                Left: bounds.Left,
                Top: bounds.Top,
                Width: bounds.Right - bounds.Left,
                Height: bounds.Bottom - bounds.Top,
                ScaleFactor: ScaleFactorOf(monitor),
                IsPrimary: (info.Flags & MonitorinfoPrimary) != 0,
                DeviceName: info.DeviceName));
        }

        if (displays.Count == 0)
        {
            throw new ScreenCaptureException(
                $"Windows listed {monitors.Count} displays but described none of them.");
        }

        // Primary first, then left to right. Stable, so display_index means
        // the same thing from one capture to the next.
        return [.. displays
            .OrderByDescending(display => display.IsPrimary)
            .ThenBy(display => display.Left)
            .Select((display, position) => display with { Index = position })];
    }

    public Task<CapturedFrame> CaptureAsync(
        DisplayInfo display,
        CancellationToken cancellationToken)
    {
        ArgumentNullException.ThrowIfNull(display);
        cancellationToken.ThrowIfCancellationRequested();

        // Synchronous work, reported as a completed task. Pretending otherwise
        // with Task.Run would move a few milliseconds of GDI onto a thread-pool
        // thread and buy nothing at one capture a minute.
        return Task.FromResult(Capture(display));
    }

    private CapturedFrame Capture(DisplayInfo display)
    {
        var capturedAt = DateTimeOffset.UtcNow;

        var screenDc = GetDC(IntPtr.Zero);
        if (screenDc == IntPtr.Zero)
        {
            throw new ScreenCaptureException(
                "Could not open the screen device context. There may be no desktop session.");
        }

        var memoryDc = IntPtr.Zero;
        var bitmap = IntPtr.Zero;
        var previous = IntPtr.Zero;

        try
        {
            memoryDc = CreateCompatibleDC(screenDc);
            if (memoryDc == IntPtr.Zero)
            {
                throw new ScreenCaptureException("Could not create a memory device context.");
            }

            // A top-down 32-bit DIB, so the rows arrive in the order the
            // encoder wants and the pixels are already BGRA. The alternative,
            // CreateCompatibleBitmap plus GetDIBits, copies twice.
            var header = BitmapInfoHeader.ForTopDownBgra(display.Width, display.Height);
            bitmap = CreateDIBSection(
                screenDc,
                ref header,
                DibRgbColors,
                out var pixelAddress,
                IntPtr.Zero,
                0);

            if (bitmap == IntPtr.Zero || pixelAddress == IntPtr.Zero)
            {
                throw new ScreenCaptureException(
                    $"Could not allocate a {display.Width}x{display.Height} capture buffer.");
            }

            previous = SelectObject(memoryDc, bitmap);

            // CAPTUREBLT includes layered windows, which is where menus,
            // tooltips and some overlays live. Without it those are missing
            // from the screenshot, and a reviewer would see a dropdown that
            // the person had open as simply absent.
            var copied = BitBlt(
                memoryDc,
                0,
                0,
                display.Width,
                display.Height,
                screenDc,
                display.Left,
                display.Top,
                SrcCopy | CaptureBlt);

            if (!copied)
            {
                throw new ScreenCaptureException(
                    $"BitBlt failed for {display} with Win32 error "
                    + $"{Marshal.GetLastWin32Error()}.");
            }

            var byteCount = checked(display.Width * display.Height * CapturedFrame.BytesPerPixel);
            var pixels = new byte[byteCount];
            Marshal.Copy(pixelAddress, pixels, 0, byteCount);

            MakeOpaque(pixels);

            return new CapturedFrame(
                display,
                display.Width,
                display.Height,
                pixels,
                capturedAt,
                Name);
        }
        finally
        {
            if (previous != IntPtr.Zero)
            {
                SelectObject(memoryDc, previous);
            }

            if (bitmap != IntPtr.Zero)
            {
                DeleteObject(bitmap);
            }

            if (memoryDc != IntPtr.Zero)
            {
                DeleteDC(memoryDc);
            }

            ReleaseDC(IntPtr.Zero, screenDc);
        }
    }

    /// <summary>
    /// Force every pixel opaque.
    /// </summary>
    /// <remarks>
    /// BitBlt does not write the alpha channel, so a freshly allocated DIB
    /// comes back with alpha zero everywhere. Encoded as-is, that is a
    /// fully transparent WebP: the file is valid, the upload succeeds, and
    /// the reviewer is shown nothing at all. Found by capturing this
    /// machine's screen and looking at the result rather than by reasoning
    /// about it.
    /// </remarks>
    internal static void MakeOpaque(byte[] pixels)
    {
        for (var offset = 3; offset < pixels.Length; offset += CapturedFrame.BytesPerPixel)
        {
            pixels[offset] = 255;
        }
    }

    private static double ScaleFactorOf(IntPtr monitor)
    {
        try
        {
            // Effective DPI: what the user chose, including any override,
            // rather than the panel's physical dots per inch.
            if (GetDpiForMonitor(monitor, MonitorDpiType.Effective, out var dpiX, out _) == 0)
            {
                return dpiX / 96.0;
            }
        }
        catch (DllNotFoundException)
        {
            // shcore.dll arrived in Windows 8.1. Older than that is not
            // supported, so this falls through to the unscaled assumption
            // rather than failing the capture.
        }
        catch (EntryPointNotFoundException)
        {
        }

        return 1.0;
    }

    // ---- Win32 -----------------------------------------------------------

    private const int DibRgbColors = 0;
    private const int MonitorinfoPrimary = 1;
    private const uint SrcCopy = 0x00CC0020;
    private const uint CaptureBlt = 0x40000000;

    private delegate bool MonitorEnumProc(IntPtr monitor, IntPtr dc, IntPtr rect, IntPtr data);

    private enum MonitorDpiType
    {
        Effective = 0,
        Angular = 1,
        Raw = 2,
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct Rect
    {
        public int Left;
        public int Top;
        public int Right;
        public int Bottom;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct MonitorInfoEx
    {
        public int Size;
        public Rect Monitor;
        public Rect Work;
        public int Flags;

        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)]
        public string DeviceName;

        public static MonitorInfoEx Create() => new()
        {
            Size = Marshal.SizeOf<MonitorInfoEx>(),
            DeviceName = string.Empty,
        };
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct BitmapInfoHeader
    {
        public int Size;
        public int Width;
        public int Height;
        public short Planes;
        public short BitCount;
        public int Compression;
        public int SizeImage;
        public int XPelsPerMeter;
        public int YPelsPerMeter;
        public int ClrUsed;
        public int ClrImportant;

        /// <summary>
        /// A 32-bit uncompressed DIB with rows top to bottom.
        /// </summary>
        /// <remarks>
        /// The negative height is what asks for top-down rows. A positive
        /// height gives the DIB default, bottom-up, and the image arrives
        /// upside down — which is a thing that looks like a capture bug for
        /// half an hour before anyone checks the sign.
        /// </remarks>
        public static BitmapInfoHeader ForTopDownBgra(int width, int height) => new()
        {
            Size = Marshal.SizeOf<BitmapInfoHeader>(),
            Width = width,
            Height = -height,
            Planes = 1,
            BitCount = 32,
            Compression = 0,
        };
    }

    [DllImport("user32.dll", SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern bool EnumDisplayMonitors(
        IntPtr dc,
        IntPtr clip,
        MonitorEnumProc callback,
        IntPtr data);

    [DllImport("user32.dll", SetLastError = true, CharSet = CharSet.Unicode, EntryPoint = "GetMonitorInfoW")]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern bool GetMonitorInfo(IntPtr monitor, ref MonitorInfoEx info);

    [DllImport("user32.dll", SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern IntPtr GetDC(IntPtr window);

    [DllImport("user32.dll")]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern int ReleaseDC(IntPtr window, IntPtr dc);

    [DllImport("gdi32.dll", SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern IntPtr CreateCompatibleDC(IntPtr dc);

    [DllImport("gdi32.dll", SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern IntPtr CreateDIBSection(
        IntPtr dc,
        ref BitmapInfoHeader header,
        int usage,
        out IntPtr bits,
        IntPtr section,
        int offset);

    [DllImport("gdi32.dll", SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern IntPtr SelectObject(IntPtr dc, IntPtr obj);

    [DllImport("gdi32.dll", SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern bool BitBlt(
        IntPtr destination,
        int x,
        int y,
        int width,
        int height,
        IntPtr source,
        int sourceX,
        int sourceY,
        uint operation);

    [DllImport("gdi32.dll", SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern bool DeleteObject(IntPtr obj);

    [DllImport("gdi32.dll", SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern bool DeleteDC(IntPtr dc);

    [DllImport("shcore.dll")]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern int GetDpiForMonitor(
        IntPtr monitor,
        MonitorDpiType type,
        out uint dpiX,
        out uint dpiY);
}
