namespace Oversee.Core.Capture;

/// <summary>
/// Recognises a capture that came back empty.
/// </summary>
/// <remarks>
/// Both Windows capture paths can succeed and return nothing useful: a frame
/// of solid black while a display is powered down, mid-mode-change, or on a
/// GPU that refused to hand over a protected surface. Uploading that is worse
/// than uploading nothing, because a reviewer cannot tell a black screenshot
/// from a person who was staring at a black screen.
///
/// The test is uniformity, not darkness. A developer in a dark-themed editor
/// at two in the morning produces a very dark frame that is entirely
/// legitimate, and "too dark" would discard exactly the captures that matter
/// most to the person being measured. A frame is blank only when every pixel
/// sampled is the same colour.
///
/// Sampling rather than scanning: a 4K frame is eight million pixels, and this
/// runs for every display on every capture. A grid of a few thousand samples
/// is enough — a frame with any real content has variation somewhere in a grid
/// that coarse, and the one thing a grid can miss is a frame whose only
/// content happens to fall exactly between sample points, which would have to
/// be a handful of pixels on an otherwise uniform screen.
/// </remarks>
public static class BlankFrameDetector
{
    /// <summary>
    /// Roughly how many pixels to look at. The real count lands near this
    /// after the stride is rounded to a whole number of pixels.
    /// </summary>
    public const int TargetSamples = 4096;

    /// <summary>
    /// Whether this frame carries no information.
    /// </summary>
    public static bool IsBlank(CapturedFrame frame)
    {
        ArgumentNullException.ThrowIfNull(frame);
        return IsBlank(frame.Pixels, frame.Width, frame.Height);
    }

    /// <summary>
    /// Whether a BGRA buffer carries no information.
    /// </summary>
    public static bool IsBlank(ReadOnlySpan<byte> pixels, int width, int height)
    {
        var pixelCount = width * height;
        if (pixelCount <= 0)
        {
            return true;
        }

        // Step in whole pixels so samples land on channel boundaries. At least
        // one, or a small frame would sample the first pixel forever.
        var stride = Math.Max(1, pixelCount / TargetSamples);

        var firstOffset = 0;
        var blue = pixels[firstOffset];
        var green = pixels[firstOffset + 1];
        var red = pixels[firstOffset + 2];

        for (var pixel = stride; pixel < pixelCount; pixel += stride)
        {
            var offset = pixel * CapturedFrame.BytesPerPixel;

            // Alpha is deliberately ignored. The legacy capture path leaves it
            // zero and the modern one sets it to 255, so comparing it would
            // make the answer depend on which source ran.
            if (pixels[offset] != blue
                || pixels[offset + 1] != green
                || pixels[offset + 2] != red)
            {
                return false;
            }
        }

        return true;
    }

    /// <summary>
    /// How many pixels <see cref="IsBlank(ReadOnlySpan{byte}, int, int)"/>
    /// would look at for a frame of this size. Exposed so a test can show the
    /// cost is bounded rather than assume it.
    /// </summary>
    public static int SampleCountFor(int width, int height)
    {
        var pixelCount = width * height;
        if (pixelCount <= 0)
        {
            return 0;
        }

        var stride = Math.Max(1, pixelCount / TargetSamples);
        return ((pixelCount - 1) / stride) + 1;
    }
}
