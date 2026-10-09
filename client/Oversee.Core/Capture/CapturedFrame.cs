namespace Oversee.Core.Capture;

/// <summary>
/// Raw pixels from one display, before any encoding.
/// </summary>
/// <remarks>
/// BGRA, eight bits per channel, rows top to bottom with no padding. That is
/// what both Windows capture paths hand back, so converting here would mean
/// converting twice: once from whatever the source produced and once again in
/// the encoder. The encoder is the only thing that interprets these bytes.
///
/// The buffer is owned by this instance and is not copied. A 4K frame is 33 MB,
/// and at one capture a minute across several displays, copying it for
/// tidiness would be the agent's largest source of garbage.
/// </remarks>
public sealed class CapturedFrame
{
    /// <summary>Four bytes per pixel: blue, green, red, alpha.</summary>
    public const int BytesPerPixel = 4;

    public CapturedFrame(
        DisplayInfo display,
        int width,
        int height,
        byte[] pixels,
        DateTimeOffset capturedAt,
        string sourceName)
    {
        ArgumentNullException.ThrowIfNull(display);
        ArgumentNullException.ThrowIfNull(pixels);

        var expected = (long)width * height * BytesPerPixel;
        if (width <= 0 || height <= 0)
        {
            throw new ArgumentOutOfRangeException(
                nameof(width),
                $"A frame must have a positive size; got {width}x{height}.");
        }

        if (pixels.LongLength != expected)
        {
            // Checked rather than trusted. A short buffer from a capture API
            // that partially failed would otherwise be read past its end by
            // the encoder, which is a crash in the agent rather than a
            // dropped capture.
            throw new ArgumentException(
                $"A {width}x{height} BGRA frame needs {expected} bytes; got {pixels.LongLength}.",
                nameof(pixels));
        }

        Display = display;
        Width = width;
        Height = height;
        Pixels = pixels;
        CapturedAt = capturedAt;
        SourceName = sourceName;
    }

    public DisplayInfo Display { get; }

    public int Width { get; }

    public int Height { get; }

    /// <summary>BGRA pixels, row-major, top row first.</summary>
    public byte[] Pixels { get; }

    /// <summary>
    /// When the pixels were taken, from the agent's clock. The server records
    /// its own receipt time separately so a wrong workstation clock stays
    /// visible rather than being believed.
    /// </summary>
    public DateTimeOffset CapturedAt { get; }

    /// <summary>
    /// Which capture implementation produced this, for diagnostics. Worth
    /// keeping: a fleet that silently fell back from the modern path to the
    /// legacy one is a thing an operator needs to be able to see.
    /// </summary>
    public string SourceName { get; }

    public int ByteSize => Pixels.Length;

    public override string ToString() =>
        $"{Width}x{Height} frame from {Display} via {SourceName} at {CapturedAt:HH:mm:ss}";
}
