using Microsoft.Extensions.Logging;
using Oversee.Core.Spool;
using Oversee.Core.Time;
using Oversee.Core.Transparency;
using Oversee.Core.Upload;

namespace Oversee.Core.Workers;

/// <summary>
/// Drains the spool to the server, oldest first.
/// </summary>
/// <remarks>
/// The only thing in the agent that sends captures. Keeping it separate from
/// the capture worker is what makes an outage harmless: capture keeps writing
/// to disk at its own pace while this retries at its own, and neither blocks
/// the other.
///
/// Oldest first, so a backlog drains in the order it happened and a reviewer's
/// timeline fills in rather than appearing scattered.
///
/// A spool entry is cleared only after the server has accepted it. The
/// ordering is deliberate and the reverse would be a silent data loss: delete
/// first and a failure between the delete and the response takes a screenshot
/// with it.
/// </remarks>
internal sealed class UploadWorker(
    SpoolStore spool,
    IOverseeServer server,
    MonitoringGate gate,
    BackoffPolicy backoff,
    IClock clock,
    ILogger<UploadWorker> logger) : AgentWorker(logger)
{
    /// <summary>
    /// How long to wait when there is nothing to send.
    /// </summary>
    /// <remarks>
    /// Short, because the cost of asking an empty spool is a database read and
    /// the cost of waiting too long is a screenshot sitting on disk while the
    /// supervisor's live view shows nothing.
    /// </remarks>
    private static readonly TimeSpan IdlePause = TimeSpan.FromSeconds(10);

    protected override string WorkerName => nameof(UploadWorker);

    /// <summary>How many captures this worker has got the server to accept.</summary>
    internal int Uploaded { get; private set; }

    protected override async Task RunAsync(CancellationToken stoppingToken)
    {
        while (!stoppingToken.IsCancellationRequested)
        {
            var sent = 0;

            try
            {
                sent = await DrainOnceAsync(stoppingToken).ConfigureAwait(false);
            }
            catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested)
            {
                throw;
            }
            catch (Exception exception)
            {
                // One bad pass must not end the loop. A locked spool file, a
                // disk hiccup, an unexpected shape from the server: none of
                // them is a reason to stop uploading for the rest of the day,
                // and an unhandled exception here stops the whole host.
                Logger.LogWarning(exception, "An upload pass failed; continuing");
            }

            // Only idle when there was nothing to do. A backlog drains without
            // pausing between items.
            if (sent == 0)
            {
                await clock.Delay(IdlePause, stoppingToken).ConfigureAwait(false);
            }
        }
    }

    /// <summary>
    /// Send what is due. Returns how many the server accepted.
    /// </summary>
    internal async Task<int> DrainOnceAsync(CancellationToken cancellationToken)
    {
        var due = spool.DueCaptures();
        var sent = 0;

        foreach (var capture in due)
        {
            cancellationToken.ThrowIfCancellationRequested();

            if (await SendAsync(capture, cancellationToken).ConfigureAwait(false))
            {
                sent++;
                Uploaded++;
            }
        }

        if (sent > 0)
        {
            // Cleared here rather than per item, so a crash mid-drain leaves
            // rows marked sent that the next sweep tidies, instead of
            // interleaving deletes with uploads.
            spool.Sweep();
        }

        return sent;
    }

    private async Task<bool> SendAsync(SpooledCapture capture, CancellationToken cancellationToken)
    {
        byte[]? image = null;

        try
        {
            if (capture.HasImage)
            {
                image = spool.ReadImage(capture);
            }
        }
        catch (FileNotFoundException)
        {
            // The row survived but the file did not — something outside the
            // agent removed it. Abandoned with its reason rather than retried
            // forever against a file that will never come back.
            spool.Abandon(capture, "the image file is missing from the spool");
            Logger.LogWarning("Abandoned {Capture}: its image file is gone", capture);
            return false;
        }

        try
        {
            await server.UploadCaptureAsync(capture, image, cancellationToken).ConfigureAwait(false);
            spool.MarkSent(capture);
            return true;
        }
        catch (ServerRefusedException refusal)
        {
            Handle(capture, refusal);
            return false;
        }
    }

    /// <summary>
    /// Act on a refusal according to what the server's code means.
    /// </summary>
    private void Handle(SpooledCapture capture, ServerRefusedException refusal)
    {
        switch (refusal.Response)
        {
            case RefusalResponse.StopAgent:
                // Withdrawn. Capture stops and the local data goes; the host
                // acts on the gate's state.
                gate.DeviceWithdrawn(refusal.Message);
                Logger.LogWarning("This device has been withdrawn: {Refusal}", refusal);
                break;

            case RefusalResponse.ShowDisclosure:
                // The capture is fine and will be accepted once the notice has
                // been acknowledged, so it stays queued. Only the gate changes.
                gate.ConsentWithdrawn(refusal.Message);
                spool.MarkFailed(
                    capture, refusal.Message, backoff.NextAttemptAt(clock.UtcNow, capture.Attempts + 1));
                break;

            case RefusalResponse.AbandonItem:
                // Keeping it would mean retrying forever and blocking
                // everything queued behind it. The reason is kept.
                spool.Abandon(capture, refusal.ToString());
                Logger.LogWarning("Abandoned {Capture}: {Refusal}", capture, refusal);
                break;

            default:
                // Retry and reauthenticate both come back here: the HTTP layer
                // already retried the token once, so a refusal arriving at this
                // point means waiting is the remaining option.
                var retryAt = backoff.NextAttemptAt(clock.UtcNow, capture.Attempts + 1);
                spool.MarkFailed(capture, refusal.Message, retryAt);
                Logger.LogDebug(
                    "{Capture} will be retried at {RetryAt:HH:mm:ss}: {Refusal}",
                    capture, retryAt, refusal);
                break;
        }
    }
}
