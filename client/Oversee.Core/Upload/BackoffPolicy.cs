namespace Oversee.Core.Upload;

/// <summary>
/// How long to wait before trying a failed request again.
/// </summary>
/// <remarks>
/// Exponential, capped, and jittered, and each of the three is doing a
/// specific job.
///
/// Exponential because a server that just refused is usually still refusing a
/// second later, and a fleet retrying every second turns a brief outage into a
/// sustained load that prevents recovery.
///
/// Capped because the agent must not back off into irrelevance. A workstation
/// that doubled its way to a six-hour wait would sit on a full spool long
/// after the server came back, and the person's timeline would have a hole
/// nobody could explain.
///
/// Jittered because ten agents that all lost the network at the same moment
/// will otherwise all return at the same moment, which is exactly the
/// thundering herd the backoff was meant to avoid. The jitter is full-range
/// rather than a small percentage: a narrow band keeps the herd together, just
/// slightly blurred.
/// </remarks>
public sealed class BackoffPolicy
{
    /// <summary>The wait after the first failure, before any doubling.</summary>
    public static readonly TimeSpan BaseDelay = TimeSpan.FromSeconds(5);

    /// <summary>
    /// The longest the agent will ever wait between attempts.
    /// </summary>
    /// <remarks>
    /// Five minutes. Long enough that a dead server is not hammered, short
    /// enough that a recovered one is noticed while somebody is still at their
    /// desk.
    /// </remarks>
    public static readonly TimeSpan MaximumDelay = TimeSpan.FromMinutes(5);

    private readonly Func<double> _nextRandom;

    /// <param name="nextRandom">
    /// Supplies the jitter, as a value in [0,1). Injected so a test can make
    /// the delays predictable; defaults to a shared random source.
    /// </param>
    public BackoffPolicy(Func<double>? nextRandom = null) =>
        _nextRandom = nextRandom ?? Random.Shared.NextDouble;

    /// <summary>
    /// How long to wait after <paramref name="attempts"/> consecutive
    /// failures.
    /// </summary>
    /// <param name="attempts">
    /// How many have already failed. One means the first failure has just
    /// happened.
    /// </param>
    public TimeSpan DelayAfter(int attempts)
    {
        ArgumentOutOfRangeException.ThrowIfNegative(attempts);

        if (attempts == 0)
        {
            return TimeSpan.Zero;
        }

        // Shifted rather than multiplied, and the exponent is clamped before
        // the shift: a device that has been offline for a week reaches an
        // attempt count that would overflow a double on the way to being
        // capped anyway.
        var doublings = Math.Min(attempts - 1, 20);
        var uncapped = BaseDelay * Math.Pow(2, doublings);
        var capped = uncapped > MaximumDelay ? MaximumDelay : uncapped;

        // Full jitter: anywhere from nothing to the capped delay. Keeps a
        // fleet that failed together from returning together.
        return capped * _nextRandom();
    }

    /// <summary>
    /// When to try again, given the current time.
    /// </summary>
    public DateTimeOffset NextAttemptAt(DateTimeOffset now, int attempts) =>
        now + DelayAfter(attempts);
}
