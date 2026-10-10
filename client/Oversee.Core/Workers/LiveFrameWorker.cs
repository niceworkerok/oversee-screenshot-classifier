using Microsoft.Extensions.Logging;
using Oversee.Core.Capture;
using Oversee.Core.Policy;
using Oversee.Core.Time;
using Oversee.Core.Transparency;
using Oversee.Core.Upload;

namespace Oversee.Core.Workers;

/// <summary>
/// Sends the small preview frame behind the supervisor's live wall.
/// </summary>
/// <remarks>
/// The one part of the agent that does not use the spool, and that is the
/// whole design rather than an omission. A live frame is only worth anything
/// while it is current: a frame that failed to send and was queued would
/// arrive minutes later and show the live wall something that stopped being
/// true. So a failure is dropped and the next frame takes its place
/// (<c>specs/plan.md</c> §3.3).
///
/// It also means a device with no network costs nothing here — no disk, no
/// growing queue — while the retained captures it genuinely must not lose are
/// spooled as usual.
///
/// Smaller and more often than a retained capture: one primary display at a
/// lower resolution and quality, so the stream is cheap enough to run every
/// few seconds without touching the storage budget.
/// </remarks>
internal sealed class LiveFrameWorker(
    IScreenSource screens,
    IImageEncoder encoder,
    MonitoringGate gate,
    PolicyClient policy,
    IOverseeServer server,
    IClock clock,
    ILogger<LiveFrameWorker> logger) : AgentWorker(logger)
{
    /// <summary>
    /// How often a preview is sent.
    /// </summary>
    /// <remarks>
    /// Fifteen seconds, from <c>specs/plan.md</c> §3.3. Not a policy field
    /// yet: the two streams are described there rather than configured per
    /// organization, and adding a knob nobody has asked to turn would be a
    /// field to maintain for no decision.
    /// </remarks>
    private static readonly TimeSpan SendEvery = TimeSpan.FromSeconds(15);

    /// <summary>Long edge of a preview frame.</summary>
    private const int PreviewLongEdge = 960;

    /// <summary>Quality of a preview frame. Low: it is a thumbnail of a moment.</summary>
    private const int PreviewQuality = 45;

    protected override string WorkerName => nameof(LiveFrameWorker);

    internal int FramesSent { get; private set; }

    internal int FramesDropped { get; private set; }

    protected override async Task RunAsync(CancellationToken stoppingToken)
    {
        while (!stoppingToken.IsCancellationRequested)
        {
            await clock.Delay(SendEvery, stoppingToken).ConfigureAwait(false);
            await SendOnceAsync(stoppingToken).ConfigureAwait(false);
        }
    }

    internal async Task SendOnceAsync(CancellationToken cancellationToken)
    {
        // The same gate as a retained capture. A preview is still a picture of
        // somebody's screen, so consent, pause and the indicator all apply.
        if (!gate.MayCapture().IsAllowed || !policy.HasPolicy)
        {
            return;
        }

        try
        {
            var primary = screens.EnumerateDisplays().FirstOrDefault(d => d.IsPrimary)
                ?? screens.EnumerateDisplays().FirstOrDefault();

            if (primary is null)
            {
                return;
            }

            var frame = await screens.CaptureAsync(primary, cancellationToken).ConfigureAwait(false);
            if (BlankFrameDetector.IsBlank(frame))
            {
                // Nothing useful to show. Sending it would put a black tile on
                // the live wall that a supervisor cannot interpret.
                return;
            }

            var encoded = encoder.Encode(frame, PreviewLongEdge, PreviewQuality);
            await server
                .SendLiveFrameAsync(encoded, frame.CapturedAt, cancellationToken)
                .ConfigureAwait(false);

            FramesSent++;
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
        {
            throw;
        }
        catch (Exception exception)
        {
            // Dropped, not queued, and logged at a low level because a device
            // offline for an afternoon would otherwise fill the log with
            // hundreds of identical lines about a frame nobody will ever want.
            FramesDropped++;
            Logger.LogTrace(exception, "A live frame was dropped");
        }
    }
}
