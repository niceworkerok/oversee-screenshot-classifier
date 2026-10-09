namespace Oversee.Core.Capture;

/// <summary>
/// Turns raw pixels into bytes the server will accept.
/// </summary>
/// <remarks>
/// A seam for the same reason <see cref="IScreenSource"/> is one: the workers
/// above it should be testable without paying for real compression, and the
/// choice of codec should be replaceable without touching them.
/// </remarks>
public interface IImageEncoder
{
    /// <summary>Lowercase format name, as the server names it.</summary>
    string Format { get; }

    /// <summary>
    /// Encode one frame, resized so neither side exceeds
    /// <paramref name="longEdgePixels"/>.
    /// </summary>
    /// <remarks>
    /// Both the size limit and the quality come from the server's policy
    /// rather than from a constant here. An agent that chose its own would be
    /// monitoring on terms nobody approved, and would also quietly change what
    /// a month of storage costs.
    /// </remarks>
    /// <param name="frame">The pixels to encode.</param>
    /// <param name="longEdgePixels">
    /// Maximum length of the longer side. A frame already within it is not
    /// resized, because upscaling would invent detail.
    /// </param>
    /// <param name="quality">Codec quality, 1 to 100.</param>
    EncodedImage Encode(CapturedFrame frame, int longEdgePixels, int quality);
}
