using System.Security.Cryptography;
using SixLabors.ImageSharp;
using SixLabors.ImageSharp.Formats.Webp;
using SixLabors.ImageSharp.PixelFormats;
using SixLabors.ImageSharp.Processing;

namespace Oversee.Core.Capture;

/// <summary>
/// Encodes captured pixels as lossy WebP.
/// </summary>
/// <remarks>
/// WebP because of what these images are. A 1080p screenshot of an editor is
/// mostly flat colour and text, which WebP handles at roughly half the size of
/// a JPEG of comparable readability, and without the ringing JPEG puts around
/// glyphs — a reviewer is reading code in these, so artefacts around text are
/// the one kind of damage that matters. Ten workstations at a capture a minute
/// is around five thousand images a day, so the difference between 150 KB and
/// 300 KB is roughly 20 GB a month of retained storage.
///
/// This class only ever ENCODES. It wraps a buffer that came from the screen
/// and writes a file; it never parses one. That is not an incidental detail:
/// the five ImageSharp advisories this project suppresses are all reachable
/// only through a decoder, and Directory.Build.props says so in writing.
/// ArchitectureTests enforces it, so the claim cannot quietly stop being true.
/// </remarks>
public sealed class WebPEncoder : IImageEncoder
{
    /// <summary>
    /// Lossy, not lossless. Lossless WebP on a screenshot is two to three
    /// times larger for a difference nobody reviewing a day's work can see.
    /// </summary>
    private const WebpFileFormatType FileFormat = WebpFileFormatType.Lossy;

    public string Format => "webp";

    public EncodedImage Encode(CapturedFrame frame, int longEdgePixels, int quality)
    {
        ArgumentNullException.ThrowIfNull(frame);
        ArgumentOutOfRangeException.ThrowIfLessThan(longEdgePixels, 1);
        ArgumentOutOfRangeException.ThrowIfLessThan(quality, 1);
        ArgumentOutOfRangeException.ThrowIfGreaterThan(quality, 100);

        // Wrap the captured buffer rather than copy it. BGRA is what both
        // Windows capture paths produce, so there is a pixel format here that
        // matches exactly and no conversion is needed.
        using var wrapped = Image.WrapMemory<Bgra32>(
            frame.Pixels.AsMemory(),
            frame.Width,
            frame.Height);

        var (width, height) = FitWithin(frame.Width, frame.Height, longEdgePixels);
        var resizing = width != frame.Width || height != frame.Height;

        // A wrapped-memory image cannot be resized in place: ImageSharp's
        // resize swaps the pixel buffer for a new one, and it is not allowed to
        // swap away memory it does not own. So clone when resizing, and encode
        // the wrapped buffer directly when not.
        //
        // This costs nothing in practice. The resize allocates a destination
        // buffer either way, and the no-resize path — a 1080p display under a
        // 1920 limit, which is most of a fleet — stays zero-copy.
        // Lanczos3 rather than a cheaper filter. The subject is text, and a box
        // or bilinear downscale turns small type into mush, which would defeat
        // the point of keeping the screenshot at all.
        using var resized = resizing
            ? wrapped.Clone(context => context.Resize(width, height, KnownResamplers.Lanczos3))
            : null;

        // Each of the two is disposed exactly once, which a single `using` over
        // a conditional would not manage.
        var image = resized ?? wrapped;

        using var buffer = new MemoryStream();
        image.Save(buffer, new WebpEncoder
        {
            FileFormat = FileFormat,
            Quality = quality,
            // Favour compression over encode speed. A capture a minute leaves
            // the agent idle in between, and bytes on the wire and on disk are
            // the scarce resource rather than CPU.
            Method = WebpEncodingMethod.Level4,
        });

        var bytes = buffer.ToArray();
        return new EncodedImage(
            bytes,
            width,
            height,
            Format,
            Convert.ToHexStringLower(SHA256.HashData(bytes)));
    }

    /// <summary>
    /// The largest size within a long-edge limit that keeps the aspect ratio.
    /// </summary>
    /// <remarks>
    /// Never upscales. A frame already inside the limit is returned unchanged,
    /// because enlarging it would invent detail and cost bytes to store the
    /// invention.
    /// </remarks>
    internal static (int Width, int Height) FitWithin(int width, int height, int longEdgePixels)
    {
        var longest = Math.Max(width, height);
        if (longest <= longEdgePixels)
        {
            return (width, height);
        }

        var scale = (double)longEdgePixels / longest;

        // At least one pixel each way: a very wide, very short window scaled
        // hard would otherwise round its short side to zero, and an encoder
        // asked for a zero-height image throws.
        return (
            Math.Max(1, (int)Math.Round(width * scale)),
            Math.Max(1, (int)Math.Round(height * scale)));
    }
}
