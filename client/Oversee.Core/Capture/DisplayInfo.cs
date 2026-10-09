namespace Oversee.Core.Capture;

/// <summary>
/// One monitor, as the agent sees it.
/// </summary>
/// <remarks>
/// Sizes are in physical pixels, never in the logical units Windows reports to
/// a DPI-unaware process. That distinction is the whole reason this type
/// carries <see cref="ScaleFactor"/> separately: a laptop at 150% scaling and
/// an external monitor at 100% are routine, and a process that asked Windows
/// for "the screen size" without being per-monitor DPI aware gets the logical
/// size for one of them and captures a stretched or cropped image of the
/// other. A reviewer then sees a screenshot that does not match what the
/// person was looking at.
/// </remarks>
/// <param name="Index">
/// Position in the agent's own enumeration, matching the display_index sent
/// with a capture. Stable for as long as the topology does not change.
/// </param>
/// <param name="Left">Left edge in the virtual desktop, physical pixels.</param>
/// <param name="Top">Top edge in the virtual desktop, physical pixels.</param>
/// <param name="Width">Width in physical pixels.</param>
/// <param name="Height">Height in physical pixels.</param>
/// <param name="ScaleFactor">
/// Effective DPI divided by 96. 1.0 at 100%, 1.5 at 150%. Recorded rather than
/// applied, because the capture is taken at full physical resolution and any
/// resizing happens once, in the encoder.
/// </param>
/// <param name="IsPrimary">Whether this is the primary display.</param>
/// <param name="DeviceName">The Windows device name, for diagnostics only.</param>
public sealed record DisplayInfo(
    int Index,
    int Left,
    int Top,
    int Width,
    int Height,
    double ScaleFactor,
    bool IsPrimary,
    string DeviceName)
{
    /// <summary>Pixels in this display. Used to size capture buffers.</summary>
    public int PixelCount => Width * Height;

    /// <summary>
    /// The display's size as a DPI-unaware process would have reported it.
    /// Diagnostic only: if this ever equals the physical size on a scaled
    /// monitor, DPI awareness is not in effect.
    /// </summary>
    public (int Width, int Height) LogicalSize =>
        ((int)Math.Round(Width / ScaleFactor), (int)Math.Round(Height / ScaleFactor));

    public override string ToString() =>
        $"display {Index} {Width}x{Height} @{ScaleFactor:0.##}x{(IsPrimary ? " (primary)" : "")}";
}
