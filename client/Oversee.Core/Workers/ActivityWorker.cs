using Microsoft.Extensions.Logging;

namespace Oversee.Core.Workers;

/// <summary>
/// Watches the desktop and decides when something worth capturing happened.
/// </summary>
/// <remarks>
/// Tracks idle time, foreground window changes, session lock and disconnect,
/// and display topology changes. Emits capture triggers (FR-P2) and the
/// activity events that later explain every gap in the review timeline
/// (FR-P3, FR-P5).
/// </remarks>
internal sealed class ActivityWorker(ILogger<ActivityWorker> logger) : AgentWorker(logger)
{
    protected override string WorkerName => nameof(ActivityWorker);
}
