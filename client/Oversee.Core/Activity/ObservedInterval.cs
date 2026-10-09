namespace Oversee.Core.Activity;

/// <summary>
/// One closed stretch of observed activity, ready to report.
/// </summary>
/// <remarks>
/// Closed before it is sent, which is the server's contract: an interval
/// either arrived whole or did not arrive, and nothing has to be paired up
/// afterwards. The identifier is chosen here so a resent batch is recognised
/// as a replay rather than stored twice.
/// </remarks>
/// <param name="ClientIntervalId">
/// The agent's own identifier. Unique per device, and the same value on a
/// retry.
/// </param>
/// <param name="Kind">What the machine was doing.</param>
/// <param name="StartedAt">When this stretch began, in UTC.</param>
/// <param name="EndedAt">When it ended, in UTC. Always after the start.</param>
/// <param name="ForegroundProcess">
/// Set for a foreground interval, blank otherwise. The server refuses a
/// foreground interval that does not name its application.
/// </param>
/// <param name="ForegroundTitle">The window caption, when there was one.</param>
public sealed record ObservedInterval(
    Guid ClientIntervalId,
    IntervalKind Kind,
    DateTimeOffset StartedAt,
    DateTimeOffset EndedAt,
    string ForegroundProcess,
    string ForegroundTitle)
{
    public TimeSpan Duration => EndedAt - StartedAt;

    public override string ToString() =>
        $"{Kind} {(ForegroundProcess.Length > 0 ? ForegroundProcess + " " : string.Empty)}"
        + $"{StartedAt:HH:mm:ss}-{EndedAt:HH:mm:ss} ({Duration.TotalSeconds:0}s)";
}
