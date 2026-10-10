using Microsoft.Extensions.Logging;
using Oversee.Core.Policy;
using Oversee.Core.Spool;
using Oversee.Core.Time;
using Oversee.Core.Transparency;
using Oversee.Core.Upload;

namespace Oversee.Core.Workers;

/// <summary>
/// Checks in, reports activity intervals, and acts on what the server says.
/// </summary>
/// <remarks>
/// The heartbeat is how a supervisor tells a quiet machine from a broken one,
/// and it carries the things that only the workstation knows: how much is
/// queued, how far its clock has drifted, and which stretches of time it had
/// to destroy to stay inside its disk allowance.
///
/// It is also the agent's instruction channel. The server answers with
/// commands, and acting on them here means a revoked device stops within one
/// heartbeat rather than when its next upload happens to fail — which, on a
/// machine that is offline, could be days.
/// </remarks>
internal sealed class TelemetryWorker(
    SpoolStore spool,
    IOverseeServer server,
    MonitoringGate gate,
    PolicyClient policy,
    IClock clock,
    ILogger<TelemetryWorker> logger) : AgentWorker(logger)
{
    private TimeSpan _interval = TimeSpan.FromSeconds(60);

    protected override string WorkerName => nameof(TelemetryWorker);

    internal int Heartbeats { get; private set; }

    protected override async Task RunAsync(CancellationToken stoppingToken)
    {
        while (!stoppingToken.IsCancellationRequested)
        {
            await clock.Delay(_interval, stoppingToken).ConfigureAwait(false);

            try
            {
                await ReportIntervalsAsync(stoppingToken).ConfigureAwait(false);
                await BeatAsync(stoppingToken).ConfigureAwait(false);
            }
            catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested)
            {
                throw;
            }
            catch (Exception exception)
            {
                // A failed check-in is not a reason to stop checking in. The
                // server will see the silence and mark the device offline,
                // which is the correct outcome.
                Logger.LogDebug(exception, "A heartbeat failed; will try again");
            }
        }
    }

    /// <summary>
    /// Send queued intervals and clear the ones the server now holds.
    /// </summary>
    /// <remarks>
    /// Before the heartbeat rather than after, so a device coming back online
    /// reports what somebody actually did before it reports how it is feeling.
    /// </remarks>
    internal async Task ReportIntervalsAsync(CancellationToken cancellationToken)
    {
        var due = spool.DueIntervals();
        if (due.Count == 0)
        {
            return;
        }

        var accepted = await server
            .ReportIntervalsAsync([.. due.Select(entry => entry.Interval)], cancellationToken)
            .ConfigureAwait(false);

        // Stored and duplicate both mean the server has it. Only a rejection
        // stays behind, and it keeps its place in the queue rather than
        // blocking the rest.
        spool.MarkSent(accepted);
        spool.Sweep();

        Logger.LogDebug("Reported {Count} activity intervals", accepted.Count);
    }

    internal async Task BeatAsync(CancellationToken cancellationToken)
    {
        var drops = spool.UnreportedDrops();

        var result = await server
            .SendHeartbeatAsync(
                spool.PendingCaptureCount(),
                spool.PendingByteSize(),
                gate.PausedUntil,
                drops,
                cancellationToken)
            .ConfigureAwait(false);

        Heartbeats++;

        if (drops.Count > 0 && result.DroppedCapturesRecorded > 0)
        {
            // Only once the server has them. Clearing on send would lose the
            // explanation for a gap if the response never arrived.
            spool.MarkDropsReported();
        }

        // The server decides the cadence, so an administrator can slow a
        // chatty fleet without redeploying anything.
        if (result.NextHeartbeat > TimeSpan.Zero)
        {
            _interval = result.NextHeartbeat;
        }

        await ActOnAsync(result.Commands, cancellationToken).ConfigureAwait(false);
    }

    private async Task ActOnAsync(
        IReadOnlyList<string> commands,
        CancellationToken cancellationToken)
    {
        foreach (var command in commands)
        {
            switch (command)
            {
                case "consent_required":
                    // Capture stops immediately. The shell shows the notice
                    // again; until it is acknowledged the gate refuses.
                    gate.ConsentWithdrawn("the server says the notice must be acknowledged again");
                    break;

                case "policy_changed":
                    // Fetched now rather than at the next poll, because the
                    // change may be the blocklist and an agent running old
                    // rules is capturing things it should not.
                    await policy.RefreshAsync(cancellationToken).ConfigureAwait(false);
                    break;

                case "clock_skewed":
                    // Reported rather than corrected. The agent has no
                    // business setting the system clock, and the server
                    // already records its own receipt time so the capture
                    // timestamps stay interpretable.
                    Logger.LogWarning(
                        "This workstation's clock is far enough out that capture times are "
                        + "unreliable. Ask an administrator to check time synchronisation.");
                    break;

                default:
                    // A newer server may send something this build does not
                    // know. Ignored rather than treated as an error.
                    Logger.LogDebug("Ignoring unrecognised command {Command}", command);
                    break;
            }
        }
    }
}
