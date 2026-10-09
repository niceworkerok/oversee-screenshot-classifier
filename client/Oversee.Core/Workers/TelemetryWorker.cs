using Microsoft.Extensions.Logging;

namespace Oversee.Core.Workers;

/// <summary>
/// Reports that the agent is alive and flushes queued activity events.
/// </summary>
/// <remarks>
/// Sends a heartbeat carrying agent version, spool depth and pause state, so
/// a silent device shows as offline in the review roster rather than as a
/// person who did no work (FR-U8). Batches activity events (FR-U7) and
/// measures clock offset against the server, so a capture's timestamp can be
/// trusted or flagged.
/// </remarks>
internal sealed class TelemetryWorker(ILogger<TelemetryWorker> logger) : AgentWorker(logger)
{
    protected override string WorkerName => nameof(TelemetryWorker);
}
