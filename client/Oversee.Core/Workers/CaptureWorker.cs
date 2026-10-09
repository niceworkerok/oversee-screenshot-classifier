using Microsoft.Extensions.Logging;

namespace Oversee.Core.Workers;

/// <summary>
/// Takes screenshots and writes them to the local spool.
/// </summary>
/// <remarks>
/// Consumes triggers from the activity worker, enforces the minimum gap
/// between captures, grabs every display, encodes to WebP, hashes for
/// duplicate detection, and spools to disk before any network call (FR-P1,
/// FR-P7, FR-U1). Single-threaded by design: two overlapping captures would
/// race on the same display.
///
/// Captures nothing until the monitored person has acknowledged the
/// disclosure (FR-C1) and while monitoring is paused (FR-C5).
/// </remarks>
internal sealed class CaptureWorker(ILogger<CaptureWorker> logger) : AgentWorker(logger)
{
    protected override string WorkerName => nameof(CaptureWorker);
}
