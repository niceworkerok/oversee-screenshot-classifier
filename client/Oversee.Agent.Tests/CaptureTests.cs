using Oversee.Agent.Tests.Fakes;
using Oversee.Core.Capture;

namespace Oversee.Agent.Tests;

/// <summary>
/// The capture pipeline, driven headless.
/// </summary>
/// <remarks>
/// Nothing here needs a desktop session, which is the point: CI has no screen,
/// so every one of these runs against <see cref="FakeScreenSource"/>. The two
/// real Windows sources cannot be tested this way and are exercised by hand.
/// </remarks>
public class CaptureTests
{
    private static readonly IImageEncoder Encoder = new WebPEncoder();

    public class EnumeratingDisplays
    {
        [Fact]
        public async Task A_single_display_produces_one_frame()
        {
            var source = new FakeScreenSource(FakeScreenSource.External());

            var displays = source.EnumerateDisplays();
            var frame = await source.CaptureAsync(displays[0], CancellationToken.None);

            Assert.Single(displays);
            Assert.Equal(1920, frame.Width);
            Assert.Equal(1080, frame.Height);
        }

        [Fact]
        public async Task Two_displays_at_mixed_scaling_keep_their_own_physical_sizes()
        {
            // The case a DPI-unaware process gets wrong. A 200% laptop panel
            // next to a 100% external monitor: ask Windows for "the screen
            // size" without per-monitor awareness and one of them comes back
            // in logical units, so the capture is stretched or cropped and the
            // reviewer sees something the person was not looking at.
            var source = new FakeScreenSource(
                FakeScreenSource.Laptop(index: 0, primary: true),
                FakeScreenSource.External(index: 1, primary: false));

            var frames = new List<CapturedFrame>();
            foreach (var display in source.EnumerateDisplays())
            {
                frames.Add(await source.CaptureAsync(display, CancellationToken.None));
            }

            Assert.Equal(2, frames.Count);
            Assert.Equal((3000, 2000), (frames[0].Width, frames[0].Height));
            Assert.Equal((1920, 1080), (frames[1].Width, frames[1].Height));
        }

        [Fact]
        public void A_scaled_display_reports_a_logical_size_that_differs()
        {
            // The diagnostic that tells an operator DPI awareness is working.
            // If these two were ever equal on a scaled monitor, the process is
            // being lied to about the screen.
            var laptop = FakeScreenSource.Laptop();

            Assert.Equal((1500, 1000), laptop.LogicalSize);
            Assert.NotEqual((laptop.Width, laptop.Height), laptop.LogicalSize);
        }

        [Fact]
        public void An_unscaled_display_reports_the_same_size_either_way()
        {
            var external = FakeScreenSource.External();

            Assert.Equal((external.Width, external.Height), external.LogicalSize);
        }

        [Fact]
        public async Task A_frame_records_which_source_produced_it()
        {
            // So a fleet that silently fell back from the modern capture path
            // to the legacy one is visible rather than guessed at.
            var source = new FakeScreenSource();

            var frame = await source.CaptureAsync(
                source.EnumerateDisplays()[0],
                CancellationToken.None);

            Assert.Equal("fake", frame.SourceName);
        }

        [Fact]
        public async Task A_display_that_cannot_be_captured_raises_a_typed_failure()
        {
            // A monitor unplugged mid-capture is not a bug in the agent, so
            // the caller gets something it can treat as an expected outcome.
            var source = new FakeScreenSource(
                FakeScreenSource.External(0),
                FakeScreenSource.External(1, primary: false));
            source.FailingDisplays.Add(1);

            var displays = source.EnumerateDisplays();
            var first = await source.CaptureAsync(displays[0], CancellationToken.None);

            await Assert.ThrowsAsync<ScreenCaptureException>(
                () => source.CaptureAsync(displays[1], CancellationToken.None));
            Assert.Equal(1920, first.Width);
        }

        [Fact]
        public async Task Cancelling_stops_a_capture()
        {
            var source = new FakeScreenSource();
            using var cancelled = new CancellationTokenSource();
            await cancelled.CancelAsync();

            await Assert.ThrowsAnyAsync<OperationCanceledException>(
                () => source.CaptureAsync(source.EnumerateDisplays()[0], cancelled.Token));
        }
    }

    public class FrameIntegrity
    {
        [Fact]
        public void A_buffer_of_the_wrong_length_is_refused()
        {
            // Checked rather than trusted. A short buffer from a capture API
            // that half failed would otherwise be read past its end by the
            // encoder, which crashes the agent instead of dropping one image.
            var display = FakeScreenSource.External();

            var tooShort = Assert.Throws<ArgumentException>(
                () => new CapturedFrame(
                    display,
                    display.Width,
                    display.Height,
                    new byte[100],
                    DateTimeOffset.UtcNow,
                    "test"));

            Assert.Contains("needs", tooShort.Message, StringComparison.Ordinal);
        }

        [Fact]
        public void A_frame_with_no_size_is_refused()
        {
            var display = FakeScreenSource.External();

            Assert.Throws<ArgumentOutOfRangeException>(
                () => new CapturedFrame(display, 0, 0, [], DateTimeOffset.UtcNow, "test"));
        }

        [Fact]
        public void A_correctly_sized_buffer_is_accepted()
        {
            var display = FakeScreenSource.External();
            var pixels = FakeScreenSource.Gradient(display);

            var frame = new CapturedFrame(
                display,
                display.Width,
                display.Height,
                pixels,
                DateTimeOffset.UtcNow,
                "test");

            Assert.Equal(1920 * 1080 * 4, frame.ByteSize);
        }
    }

    public class DiscardingBlankFrames
    {
        [Fact]
        public void An_all_black_frame_is_blank()
        {
            // What a powered-down display, a mode change mid-capture, or a GPU
            // refusing a protected surface produces. Uploading it is worse than
            // uploading nothing: a reviewer cannot tell it from a person
            // looking at a black screen.
            var display = FakeScreenSource.External();

            Assert.True(BlankFrameDetector.IsBlank(FakeScreenSource.Blank(display), display.Width, display.Height));
        }

        [Fact]
        public void An_all_white_frame_is_blank()
        {
            var display = FakeScreenSource.External();

            Assert.True(BlankFrameDetector.IsBlank(
                FakeScreenSource.Blank(display, 255),
                display.Width,
                display.Height));
        }

        [Fact]
        public async Task A_frame_with_content_is_not_blank()
        {
            var source = new FakeScreenSource();

            var frame = await source.CaptureAsync(
                source.EnumerateDisplays()[0],
                CancellationToken.None);

            Assert.False(BlankFrameDetector.IsBlank(frame));
        }

        [Fact]
        public void A_very_dark_frame_with_variation_is_not_blank()
        {
            // The test that matters most. A developer in a dark-themed editor
            // at two in the morning produces an almost-black frame that is
            // entirely legitimate, and a "too dark" rule would discard exactly
            // the captures the measured person cares about being accurate.
            var display = FakeScreenSource.External();
            var pixels = FakeScreenSource.Blank(display);
            var litPixel = (display.PixelCount / 2) * CapturedFrame.BytesPerPixel;
            pixels[litPixel] = 12;
            pixels[litPixel + 1] = 14;
            pixels[litPixel + 2] = 18;

            // Place the variation where the sampler will see it.
            var stride = Math.Max(1, display.PixelCount / BlankFrameDetector.TargetSamples);
            var sampled = (display.PixelCount / 2 / stride) * stride * CapturedFrame.BytesPerPixel;
            pixels[sampled] = 12;
            pixels[sampled + 1] = 14;
            pixels[sampled + 2] = 18;

            Assert.False(BlankFrameDetector.IsBlank(pixels, display.Width, display.Height));
        }

        [Fact]
        public void Transparency_alone_does_not_decide_blankness()
        {
            // The legacy capture path leaves alpha at zero and the modern one
            // sets it to 255. Comparing alpha would make the answer depend on
            // which source happened to run.
            var display = FakeScreenSource.External();
            var opaque = FakeScreenSource.Gradient(display);
            var transparent = FakeScreenSource.Gradient(display);
            for (var offset = 3; offset < transparent.Length; offset += 4)
            {
                transparent[offset] = 0;
            }

            Assert.Equal(
                BlankFrameDetector.IsBlank(opaque, display.Width, display.Height),
                BlankFrameDetector.IsBlank(transparent, display.Width, display.Height));
        }

        [Theory]
        [InlineData(1920, 1080)]
        [InlineData(3840, 2160)]
        [InlineData(7680, 4320)]
        public void The_check_stays_cheap_as_displays_grow(int width, int height)
        {
            // This runs for every display on every capture, so it must not
            // scale with pixel count. An 8K frame is 33 million pixels.
            var samples = BlankFrameDetector.SampleCountFor(width, height);

            Assert.InRange(samples, 1, BlankFrameDetector.TargetSamples * 2);
        }

        [Fact]
        public void A_tiny_frame_is_still_checked()
        {
            // The stride must not round to zero and loop forever.
            var display = new DisplayInfo(0, 0, 0, 2, 2, 1.0, true, "tiny");

            Assert.True(BlankFrameDetector.IsBlank(
                FakeScreenSource.Blank(display),
                display.Width,
                display.Height));
            Assert.Equal(4, BlankFrameDetector.SampleCountFor(2, 2));
        }
    }

    public class Encoding
    {
        /// <summary>
        /// A frame of synthetic code, which is what a size budget has to be
        /// measured against. The gradient the other tests use encodes to about
        /// 23 KB at 1080p, so a budget assertion against it would pass with an
        /// encoder ten times worse.
        /// </summary>
        private static async Task<CapturedFrame> PageOfCodeAsync(DisplayInfo display)
        {
            var source = new FakeScreenSource(display);
            source.Paint(display.Index, FakeScreenSource.TextLike);
            return await source.CaptureAsync(display, CancellationToken.None);
        }

        [Fact]
        public async Task A_1080p_frame_encodes_under_250_kilobytes()
        {
            // The budget the storage estimate rests on. Ten workstations at a
            // capture a minute is about five thousand images a day, so 250 KB
            // each is roughly 1.2 GB a day and 37 GB under a 30-day retention.
            // Measured at about 196 KB, so this has headroom but would catch a
            // real regression.
            var frame = await PageOfCodeAsync(FakeScreenSource.External());

            var encoded = Encoder.Encode(frame, longEdgePixels: 1920, quality: 70);

            Assert.InRange(encoded.ByteSize, 100 * 1024, 250 * 1024);
        }

        [Fact]
        public async Task A_4k_frame_resized_to_1920_also_fits_the_budget()
        {
            var frame = await PageOfCodeAsync(FakeScreenSource.FourK());

            var encoded = Encoder.Encode(frame, longEdgePixels: 1920, quality: 70);

            Assert.Equal(1920, encoded.Width);
            Assert.Equal(1080, encoded.Height);
            Assert.InRange(encoded.ByteSize, 1, 250 * 1024);
        }

        [Fact]
        public async Task A_three_by_two_panel_exceeds_the_250_kilobyte_estimate()
        {
            // Recorded rather than asserted away. A 3000x2000 laptop panel fits
            // a 1920 long edge as 1920x1280, which is 2.46 megapixels against
            // 1080p's 2.07 — nineteen percent more pixels and so more bytes.
            // Measured at about 264 KB, over the plan's per-image estimate.
            //
            // The estimate assumed 16:9. Capping the long edge does not cap
            // area, so a fleet of tall panels costs more storage than
            // specs/plan.md section 3.3 predicts.
            var frame = await PageOfCodeAsync(FakeScreenSource.Laptop());

            var encoded = Encoder.Encode(frame, longEdgePixels: 1920, quality: 70);

            Assert.Equal((1920, 1280), (encoded.Width, encoded.Height));
            Assert.InRange(encoded.ByteSize, 250 * 1024, 320 * 1024);
        }

        [Fact]
        public async Task The_output_is_really_a_webp_file()
        {
            // Checked on the bytes, not on the format name this class reports.
            // The server refuses anything it cannot identify, and a wrong
            // answer here would surface as a rejected upload on a workstation.
            var source = new FakeScreenSource();
            var frame = await source.CaptureAsync(
                source.EnumerateDisplays()[0],
                CancellationToken.None);

            var encoded = Encoder.Encode(frame, 1920, 70);

            Assert.Equal("RIFF"u8.ToArray(), encoded.Bytes[..4]);
            Assert.Equal("WEBP"u8.ToArray(), encoded.Bytes[8..12]);
            Assert.Equal("webp", encoded.Format);
        }

        [Fact]
        public async Task The_digest_matches_the_bytes()
        {
            // The server verifies this, and the spool stores the image before
            // anything uploads it, so hashing at encode time means the bytes
            // are hashed once while already in memory.
            var source = new FakeScreenSource();
            var frame = await source.CaptureAsync(
                source.EnumerateDisplays()[0],
                CancellationToken.None);

            var encoded = Encoder.Encode(frame, 1920, 70);

            var expected = Convert.ToHexStringLower(
                System.Security.Cryptography.SHA256.HashData(encoded.Bytes));
            Assert.Equal(expected, encoded.Sha256);
            Assert.Equal(64, encoded.Sha256.Length);
        }

        [Fact]
        public async Task A_frame_already_within_the_limit_is_not_resized()
        {
            // Upscaling would invent detail and cost bytes to store the
            // invention.
            var source = new FakeScreenSource(FakeScreenSource.External());
            var frame = await source.CaptureAsync(
                source.EnumerateDisplays()[0],
                CancellationToken.None);

            var encoded = Encoder.Encode(frame, longEdgePixels: 4000, quality: 70);

            Assert.Equal(1920, encoded.Width);
            Assert.Equal(1080, encoded.Height);
        }

        [Theory]
        [InlineData(3000, 2000, 1920, 1920, 1280)]
        [InlineData(3840, 2160, 1920, 1920, 1080)]
        [InlineData(1920, 1080, 1920, 1920, 1080)]
        [InlineData(1280, 720, 1920, 1280, 720)]
        [InlineData(2000, 3000, 1920, 1280, 1920)]
        public void Resizing_keeps_the_aspect_ratio(
            int width,
            int height,
            int limit,
            int expectedWidth,
            int expectedHeight)
        {
            var fitted = WebPEncoder.FitWithin(width, height, limit);

            Assert.Equal((expectedWidth, expectedHeight), fitted);
        }

        [Fact]
        public void An_extreme_aspect_ratio_keeps_at_least_one_pixel()
        {
            // A very wide, very short window scaled hard would otherwise round
            // its short side to zero, and an encoder asked for a zero-height
            // image throws.
            var fitted = WebPEncoder.FitWithin(10000, 3, 100);

            Assert.Equal(100, fitted.Width);
            Assert.Equal(1, fitted.Height);
        }

        [Fact]
        public async Task Lower_quality_produces_fewer_bytes()
        {
            // The policy sets quality, so it has to actually do something.
            var source = new FakeScreenSource();
            var frame = await source.CaptureAsync(
                source.EnumerateDisplays()[0],
                CancellationToken.None);

            var coarse = Encoder.Encode(frame, 1920, quality: 30);
            var fine = Encoder.Encode(frame, 1920, quality: 95);

            Assert.True(
                coarse.ByteSize < fine.ByteSize,
                $"quality 30 gave {coarse.ByteSize} bytes, quality 95 gave {fine.ByteSize}");
        }

        [Theory]
        [InlineData(0)]
        [InlineData(101)]
        public async Task An_impossible_quality_is_refused(int quality)
        {
            var source = new FakeScreenSource();
            var frame = await source.CaptureAsync(
                source.EnumerateDisplays()[0],
                CancellationToken.None);

            Assert.Throws<ArgumentOutOfRangeException>(
                () => Encoder.Encode(frame, 1920, quality));
        }

        [Fact]
        public async Task An_impossible_size_limit_is_refused()
        {
            var source = new FakeScreenSource();
            var frame = await source.CaptureAsync(
                source.EnumerateDisplays()[0],
                CancellationToken.None);

            Assert.Throws<ArgumentOutOfRangeException>(() => Encoder.Encode(frame, 0, 70));
        }

        [Fact]
        public async Task Encoding_does_not_disturb_the_captured_buffer()
        {
            // The encoder wraps the capture buffer rather than copying it, so
            // it must not mutate it in place: the blank check and the digest
            // both read the same bytes, and a pipeline that reordered them
            // would otherwise change its answer.
            var source = new FakeScreenSource(FakeScreenSource.External());
            var frame = await source.CaptureAsync(
                source.EnumerateDisplays()[0],
                CancellationToken.None);
            var before = frame.Pixels.ToArray();

            Encoder.Encode(frame, longEdgePixels: 800, quality: 70);

            Assert.Equal(before, frame.Pixels);
        }
    }

    public class ChoosingASource
    {
        private sealed class Unavailable : IScreenSource
        {
            public string Name => "unavailable";

            public bool IsAvailable => false;

            public IReadOnlyList<DisplayInfo> EnumerateDisplays() => [];

            public Task<CapturedFrame> CaptureAsync(DisplayInfo display, CancellationToken token) =>
                throw new ScreenCaptureException("not available");
        }

        [Fact]
        public void The_most_preferred_available_source_wins()
        {
            var selector = new ScreenSourceSelector(new FakeScreenSource(), new Unavailable());

            Assert.Equal("fake", selector.Resolve().Name);
            Assert.Empty(selector.SkippedInFavourOfFallback());
        }

        [Fact]
        public void An_unavailable_source_is_skipped_quietly()
        {
            // "Too old for the modern path" is a normal condition on a mixed
            // fleet, not an error to log on every capture.
            var selector = new ScreenSourceSelector(new Unavailable(), new FakeScreenSource());

            Assert.Equal("fake", selector.Resolve().Name);
        }

        [Fact]
        public void A_fallback_records_what_it_skipped()
        {
            // For the heartbeat and the device page. A fleet that fell back
            // captures protected content as blank, and that is an explanation
            // an operator wants before having to ask for it.
            var selector = new ScreenSourceSelector(new Unavailable(), new FakeScreenSource());

            Assert.Equal(["unavailable"], selector.SkippedInFavourOfFallback());
        }

        [Fact]
        public void The_choice_is_remembered()
        {
            // Re-deciding per capture would let a machine drift between paths
            // mid-day, and a reviewer comparing two screenshots would have no
            // way to know why they differ.
            var selector = new ScreenSourceSelector(new FakeScreenSource(), new FakeScreenSource());

            Assert.Same(selector.Resolve(), selector.Resolve());
        }

        [Fact]
        public void No_usable_source_is_fatal_and_says_so()
        {
            // An agent that cannot capture must report that. A silent agent
            // and a working one look the same from the dashboard.
            var selector = new ScreenSourceSelector(new Unavailable());

            var failure = Assert.Throws<ScreenCaptureException>(() => selector.Resolve());

            Assert.Contains("unavailable", failure.Message, StringComparison.Ordinal);
        }

        [Fact]
        public void Offering_no_sources_at_all_is_a_programming_error()
        {
            Assert.Throws<ArgumentException>(() => new ScreenSourceSelector());
        }
    }

    public class TheWholePipelineHeadless
    {
        [Fact]
        public async Task Two_displays_become_two_encoded_images_of_one_moment()
        {
            // The shape the uploader needs: one capture instant, one image per
            // display, each with its own digest, and nothing requiring a screen.
            var source = new FakeScreenSource(
                FakeScreenSource.Laptop(0, primary: true),
                FakeScreenSource.External(1, primary: false));

            var encoded = new List<EncodedImage>();
            foreach (var display in source.EnumerateDisplays())
            {
                var frame = await source.CaptureAsync(display, CancellationToken.None);
                if (BlankFrameDetector.IsBlank(frame))
                {
                    continue;
                }

                encoded.Add(Encoder.Encode(frame, 1920, 70));
            }

            Assert.Equal(2, encoded.Count);
            Assert.Equal(2, encoded.Select(image => image.Sha256).Distinct().Count());
            Assert.All(encoded, image => Assert.InRange(image.ByteSize, 1, 250 * 1024));
        }

        [Fact]
        public async Task A_blank_display_is_dropped_and_the_others_are_kept()
        {
            // "Discarded rather than uploaded." The remaining display still
            // produces an image, so one dead monitor does not lose the moment.
            var source = new FakeScreenSource(
                FakeScreenSource.External(0, primary: true),
                FakeScreenSource.External(1, primary: false));
            source.Paint(1, display => FakeScreenSource.Blank(display));

            var kept = new List<EncodedImage>();
            var dropped = new List<int>();
            foreach (var display in source.EnumerateDisplays())
            {
                var frame = await source.CaptureAsync(display, CancellationToken.None);
                if (BlankFrameDetector.IsBlank(frame))
                {
                    dropped.Add(display.Index);
                    continue;
                }

                kept.Add(Encoder.Encode(frame, 1920, 70));
            }

            Assert.Single(kept);
            Assert.Equal([1], dropped);
        }

        [Fact]
        public async Task Every_display_is_captured_once_per_moment()
        {
            var source = new FakeScreenSource(
                FakeScreenSource.External(0),
                FakeScreenSource.External(1, primary: false),
                FakeScreenSource.External(2, primary: false));

            foreach (var display in source.EnumerateDisplays())
            {
                await source.CaptureAsync(display, CancellationToken.None);
            }

            Assert.Equal(new Dictionary<int, int> { [0] = 1, [1] = 1, [2] = 1 }, source.CaptureCounts);
        }

        [Fact]
        public async Task The_captured_time_comes_from_the_agent_clock()
        {
            // Not from the server's. The server records its own receipt time
            // separately, which is what keeps a wrong workstation clock
            // visible rather than believed.
            var source = new FakeScreenSource
            {
                Now = new DateTimeOffset(2026, 10, 8, 14, 30, 0, TimeSpan.Zero),
            };

            var frame = await source.CaptureAsync(
                source.EnumerateDisplays()[0],
                CancellationToken.None);

            Assert.Equal(source.Now, frame.CapturedAt);
        }
    }
}
