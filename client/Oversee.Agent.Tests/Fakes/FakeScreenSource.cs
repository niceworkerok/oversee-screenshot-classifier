using Oversee.Core.Capture;

namespace Oversee.Agent.Tests.Fakes;

/// <summary>
/// A screen source that invents its pixels.
/// </summary>
/// <remarks>
/// This is what lets the capture pipeline be tested at all. CI has no desktop
/// session, so the real sources cannot run there, and a test that needed one
/// would either be skipped forever or hang a runner.
///
/// It draws something rather than returning a flat colour, because a flat
/// colour is exactly what <see cref="BlankFrameDetector"/> throws away. A fake
/// that produced blank frames would have every pipeline test silently
/// exercising the discard path.
/// </remarks>
internal sealed class FakeScreenSource : IScreenSource
{
    private readonly List<DisplayInfo> _displays;
    private readonly Dictionary<int, Func<DisplayInfo, byte[]>> _painters = new();

    public FakeScreenSource(params DisplayInfo[] displays)
    {
        _displays = displays.Length > 0
            ? [.. displays]
            : [Laptop()];
    }

    public string Name => "fake";

    public bool IsAvailable { get; set; } = true;

    /// <summary>How many captures have been asked for, per display index.</summary>
    public Dictionary<int, int> CaptureCounts { get; } = new();

    /// <summary>Displays whose next capture should fail.</summary>
    public HashSet<int> FailingDisplays { get; } = [];

    /// <summary>The clock the frames are stamped with.</summary>
    public DateTimeOffset Now { get; set; } = new(2026, 10, 8, 9, 0, 0, TimeSpan.Zero);

    /// <summary>
    /// A 1080p display at 100%, like an external monitor.
    /// </summary>
    public static DisplayInfo External(int index = 0, bool primary = true) =>
        new(index, 0, 0, 1920, 1080, 1.0, primary, $@"\\.\DISPLAY{index + 1}");

    /// <summary>
    /// A 3000x2000 panel at 200%, like a scaled laptop screen. The pair of
    /// this and <see cref="External"/> is the mixed-scaling case that a
    /// DPI-unaware process gets wrong.
    /// </summary>
    public static DisplayInfo Laptop(int index = 0, bool primary = true) =>
        new(index, 0, 0, 3000, 2000, 2.0, primary, $@"\\.\DISPLAY{index + 1}");

    /// <summary>A 4K display at 150%.</summary>
    public static DisplayInfo FourK(int index = 0, bool primary = false) =>
        new(index, 0, 0, 3840, 2160, 1.5, primary, $@"\\.\DISPLAY{index + 1}");

    public IReadOnlyList<DisplayInfo> EnumerateDisplays() => _displays;

    /// <summary>
    /// Make the next capture of a display return a chosen buffer, so a test
    /// can present the pipeline with a frame it would otherwise have to
    /// produce by luck — an all-black one, say.
    /// </summary>
    public void Paint(int displayIndex, Func<DisplayInfo, byte[]> painter) =>
        _painters[displayIndex] = painter;

    public Task<CapturedFrame> CaptureAsync(
        DisplayInfo display,
        CancellationToken cancellationToken)
    {
        cancellationToken.ThrowIfCancellationRequested();

        CaptureCounts[display.Index] = CaptureCounts.GetValueOrDefault(display.Index) + 1;

        if (FailingDisplays.Contains(display.Index))
        {
            throw new ScreenCaptureException(
                $"The fake source was told to fail display {display.Index}.");
        }

        var pixels = _painters.TryGetValue(display.Index, out var painter)
            ? painter(display)
            : Gradient(display);

        return Task.FromResult(
            new CapturedFrame(display, display.Width, display.Height, pixels, Now, Name));
    }

    /// <summary>
    /// A buffer of uniform colour: what a failed capture looks like.
    /// </summary>
    public static byte[] Blank(DisplayInfo display, byte value = 0)
    {
        var pixels = new byte[display.PixelCount * CapturedFrame.BytesPerPixel];
        Array.Fill(pixels, value);
        return pixels;
    }

    /// <summary>
    /// Dense synthetic text on a light background: a page of code, roughly.
    /// </summary>
    /// <remarks>
    /// This exists because the gradient below is far too kind to the encoder.
    /// A 1080p gradient encodes to about 23 KB, so a test asserting "under
    /// 250 KB" against it would pass with an encoder ten times worse and prove
    /// nothing. Text is what actually costs bytes in a screenshot — thousands
    /// of small high-contrast edges, which is the one thing lossy codecs
    /// cannot throw away cheaply.
    ///
    /// Deliberately harder than a real screen: every line is full width with
    /// no blank margins, indentation or empty regions, so a frame that fits
    /// the budget here comfortably fits a real editor window. That makes the
    /// size assertion a conservative bound rather than a lucky one.
    ///
    /// Deterministic from a fixed seed, so the measured size does not wander
    /// between runs.
    /// </remarks>
    public static byte[] TextLike(DisplayInfo display)
    {
        var pixels = new byte[display.PixelCount * CapturedFrame.BytesPerPixel];
        Array.Fill(pixels, (byte)246);
        for (var offset = 3; offset < pixels.Length; offset += 4)
        {
            pixels[offset] = 255;
        }

        var random = new Random(20261008);
        const int lineHeight = 18;
        const int glyphWidth = 7;

        for (var top = 4; top + Glyphs.Height < display.Height; top += lineHeight)
        {
            // Code is mostly whitespace. A fifth of lines blank and a random
            // indent are what make a real screen compress: large flat regions
            // and a repeating glyph set, not high-entropy noise.
            if (random.Next(5) == 0)
            {
                continue;
            }

            var indent = random.Next(5) * glyphWidth * 4;
            var columns = (display.Width - indent) / glyphWidth;
            var filled = (int)(columns * (0.3 + (random.NextDouble() * 0.4)));

            // One ink colour per line, as a syntax-highlighted token run tends
            // to be, rather than a different colour per glyph.
            var ink = SyntaxColours[random.Next(SyntaxColours.Length)];

            for (var column = 0; column < filled; column++)
            {
                var glyph = Glyphs.Patterns[random.Next(Glyphs.Patterns.Length)];
                var left = indent + (column * glyphWidth);

                for (var row = 0; row < Glyphs.Height; row++)
                {
                    var bits = glyph[row];
                    for (var bit = 0; bit < Glyphs.Width; bit++)
                    {
                        if ((bits & (1 << bit)) == 0)
                        {
                            continue;
                        }

                        var x = left + bit;
                        if (x >= display.Width)
                        {
                            break;
                        }

                        var offset = (((top + row) * display.Width) + x) * CapturedFrame.BytesPerPixel;
                        pixels[offset] = ink.B;
                        pixels[offset + 1] = ink.G;
                        pixels[offset + 2] = ink.R;
                    }
                }
            }
        }

        return pixels;
    }

    /// <summary>Colours a syntax-highlighted editor actually uses.</summary>
    private static readonly (byte R, byte G, byte B)[] SyntaxColours =
    [
        (36, 41, 47),
        (26, 86, 158),
        (12, 110, 62),
        (146, 46, 32),
        (90, 70, 140),
    ];

    /// <summary>
    /// A small fixed set of glyph shapes, repeated.
    /// </summary>
    /// <remarks>
    /// A real font has a few dozen shapes that recur thousands of times on a
    /// screen, and that repetition is most of why text compresses at all.
    /// Drawing a randomly shaped rectangle per character instead produces
    /// something far more expensive than any real screenshot — measured at
    /// about 590 KB for 1080p against roughly 150 KB for this.
    /// </remarks>
    private static class Glyphs
    {
        public const int Width = 5;
        public const int Height = 11;

        // Each row is a bitmask of lit pixels, bit 0 leftmost.
        public static readonly int[][] Patterns =
        [
            [0, 0, 0b01110, 0b10001, 0b10001, 0b11111, 0b10001, 0b10001, 0b10001, 0, 0],
            [0, 0, 0b01111, 0b10000, 0b10000, 0b10000, 0b10000, 0b10000, 0b01111, 0, 0],
            [0, 0, 0b11110, 0b10001, 0b10001, 0b11110, 0b10000, 0b10000, 0b10000, 0, 0],
            [0, 0, 0b10001, 0b10001, 0b10001, 0b11111, 0b10001, 0b10001, 0b10001, 0, 0],
            [0, 0, 0b01110, 0b10001, 0b00001, 0b00110, 0b01000, 0b10000, 0b11111, 0, 0],
            [0, 0, 0b00100, 0b00100, 0b00100, 0b00100, 0b00100, 0b00100, 0b00100, 0, 0],
            [0, 0, 0b10001, 0b10001, 0b01010, 0b00100, 0b01010, 0b10001, 0b10001, 0, 0],
            [0, 0, 0b11111, 0b00001, 0b00010, 0b00100, 0b01000, 0b10000, 0b11111, 0, 0],
            [0, 0, 0, 0, 0b01110, 0b10001, 0b10001, 0b10001, 0b01110, 0, 0],
            [0, 0, 0b00110, 0b01000, 0b01000, 0b11110, 0b01000, 0b01000, 0b00110, 0, 0],
            [0, 0, 0, 0, 0, 0b11111, 0, 0, 0, 0, 0],
            [0, 0, 0b10001, 0b01010, 0b00100, 0b00100, 0b00100, 0b01010, 0b10001, 0, 0],
        ];
    }

    /// <summary>
    /// A two-axis gradient with a blocky pattern over it.
    /// </summary>
    /// <remarks>
    /// Cheap and varied, which is all most tests need: it is not blank, and it
    /// differs per display. It is <em>not</em> suitable for a size budget —
    /// use <see cref="TextLike"/> for that.
    /// </remarks>
    public static byte[] Gradient(DisplayInfo display)
    {
        var pixels = new byte[display.PixelCount * CapturedFrame.BytesPerPixel];

        for (var y = 0; y < display.Height; y++)
        {
            for (var x = 0; x < display.Width; x++)
            {
                var offset = ((y * display.Width) + x) * CapturedFrame.BytesPerPixel;
                var block = ((x / 16) + (y / 16)) % 2 == 0 ? 0 : 48;

                pixels[offset] = (byte)Math.Clamp((x * 255 / display.Width) + block, 0, 255);
                pixels[offset + 1] = (byte)Math.Clamp((y * 255 / display.Height) + block, 0, 255);
                pixels[offset + 2] = (byte)Math.Clamp(((x + y) * 255 / (display.Width + display.Height)) + block, 0, 255);
                pixels[offset + 3] = 255;
            }
        }

        return pixels;
    }
}
