using System.Drawing;
using System.Drawing.Drawing2D;
using Oversee.Core.Transparency;

namespace Oversee.Agent.Tray;

/// <summary>
/// The icons the notification area shows, drawn rather than shipped.
/// </summary>
/// <remarks>
/// Drawn in code for two reasons. It keeps binary assets out of the
/// repository, where a 16x16 .ico is a thing nobody can review in a pull
/// request. And it means the icon cannot go missing: a tray icon that failed
/// to load from a file would leave the agent with no way to show itself, and
/// this product stops rather than monitor invisibly — so removing a file as a
/// cause of that is worth a few lines of drawing.
///
/// A filled circle, coloured by state, with a dark ring so it stays visible on
/// both light and dark taskbars. Deliberately not a logo: the person needs to
/// recognise "monitoring is on" at a glance, and a brand mark reads as
/// decoration.
/// </remarks>
internal static class StateIcons
{
    // Chosen to be distinguishable without relying on colour alone being
    // understood: recording is the familiar red of a record light, paused is
    // amber, and anything not capturing is grey.
    private static readonly Color Recording = Color.FromArgb(214, 48, 49);
    private static readonly Color Paused = Color.FromArgb(225, 160, 32);
    private static readonly Color Waiting = Color.FromArgb(120, 128, 136);

    /// <summary>
    /// An icon for a state. The caller owns disposing it.
    /// </summary>
    public static Icon For(IndicatorState state) => Draw(state switch
    {
        IndicatorState.Recording => Recording,
        IndicatorState.Paused => Paused,
        _ => Waiting,
    });

    /// <summary>
    /// What the tooltip says, which is the part a person actually reads.
    /// </summary>
    /// <remarks>
    /// Says what is happening in words, because the colour alone is not an
    /// answer — and somebody who cannot distinguish red from amber is exactly
    /// the person who most needs this to be legible.
    /// </remarks>
    public static string TooltipFor(IndicatorState state) => state switch
    {
        IndicatorState.Recording => "Oversee: monitoring is on",
        IndicatorState.Paused => "Oversee: monitoring is paused",
        IndicatorState.AwaitingConsent => "Oversee: waiting for you to read the notice",
        IndicatorState.Stopped => "Oversee: not monitoring",
        _ => "Oversee",
    };

    private static Icon Draw(Color fill)
    {
        // 32 pixels, then let Windows scale down. Drawing at 16 and letting it
        // scale up gives a visibly rough icon on a high-DPI display, which is
        // most of the laptops this runs on.
        using var bitmap = new Bitmap(32, 32);
        using (var canvas = Graphics.FromImage(bitmap))
        {
            canvas.SmoothingMode = SmoothingMode.AntiAlias;
            canvas.Clear(Color.Transparent);

            using var body = new SolidBrush(fill);
            using var ring = new Pen(Color.FromArgb(200, 20, 20, 24), 2.5f);
            var circle = new Rectangle(3, 3, 26, 26);

            canvas.FillEllipse(body, circle);
            canvas.DrawEllipse(ring, circle);
        }

        // Icon.FromHandle does not own the handle, so the bitmap's icon handle
        // has to be cloned before the bitmap goes away. Without the clone the
        // icon is a dangling handle and the tray shows nothing — which, for
        // this agent, means stopping.
        var handle = bitmap.GetHicon();
        try
        {
            using var borrowed = Icon.FromHandle(handle);
            return (Icon)borrowed.Clone();
        }
        finally
        {
            NativeMethods.DestroyIcon(handle);
        }
    }
}
