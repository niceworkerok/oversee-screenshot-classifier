using Microsoft.Extensions.Logging;
using Oversee.Core.Activity;
using Oversee.Core.Policy;
using Oversee.Core.Spool;
using Oversee.Core.Time;
using Oversee.Core.Transparency;

namespace Oversee.Core.Workers;

/// <summary>
/// Samples what the machine is doing and turns it into reported time.
/// </summary>
/// <remarks>
/// Samples far more often than it reports. The interval builder closes a
/// stretch only when the state changes, so a person who spends an hour in one
/// editor produces a handful of rows rather than hundreds — and the frequent
/// sampling is what makes the boundary between stretches accurate to a few
/// seconds rather than to the reporting interval.
///
/// This runs whether or not capture is allowed, with one exception. Idle,
/// locked and paused time is still somebody's day and still has to add up to
/// the elapsed hours, so a paused agent keeps recording that it is paused. It
/// stops entirely only when there is no consent, because time observations are
/// still information about a person.
/// </remarks>
internal sealed class ActivityWorker(
    IForegroundWatcher foreground,
    IIdleDetector idle,
    ISessionWatcher session,
    MonitoringGate gate,
    PolicyClient policy,
    SpoolStore spool,
    IClock clock,
    ILogger<ActivityWorker> logger) : AgentWorker(logger)
{
    /// <summary>
    /// How often the machine is looked at.
    /// </summary>
    /// <remarks>
    /// Ten seconds costs three cheap Win32 calls and bounds how far wrong an
    /// interval boundary can be. Sampling at the capture interval instead
    /// would make every application switch up to five minutes late.
    /// </remarks>
    private static readonly TimeSpan SampleEvery = TimeSpan.FromSeconds(10);

    private IntervalBuilder? _builder;
    private int _idleThresholdSeconds;

    protected override string WorkerName => nameof(ActivityWorker);

    internal int IntervalsSpooled { get; private set; }

    protected override async Task RunAsync(CancellationToken stoppingToken)
    {
        try
        {
            while (!stoppingToken.IsCancellationRequested)
            {
                await clock.Delay(SampleEvery, stoppingToken).ConfigureAwait(false);

                try
                {
                    SampleOnce();
                }
                catch (Exception exception)
                {
                    // One bad sample must not end the loop and take the host
                    // with it. A window that closed between two calls is
                    // ordinary.
                    Logger.LogWarning(exception, "An activity sample failed; continuing");
                }
            }
        }
        finally
        {
            // Close whatever is open on the way out. Without this the last
            // stretch of every working day is lost, and the timeline shows a
            // gap nobody can explain.
            Flush();
        }
    }

    internal void SampleOnce()
    {
        if (!policy.HasPolicy)
        {
            return;
        }

        var decision = gate.MayCapture();

        // Consent gates observation as well as capture: what a person had open
        // is information about them even without a picture of it. The other
        // refusals do not stop the clock, because idle, locked and paused time
        // still has to add up.
        if (decision.Verdict is CaptureVerdict.AwaitingConsent or CaptureVerdict.Withdrawn)
        {
            Flush();
            return;
        }

        var builder = BuilderFor(policy.Current);

        var sample = new ActivitySample(
            clock.UtcNow,
            foreground.Current(),
            idle.IdleFor(),
            session.Current(),
            Paused: decision.Verdict == CaptureVerdict.Paused);

        Store(builder.Observe(sample));
    }

    /// <summary>
    /// The builder, rebuilt when the policy changes the idle threshold.
    /// </summary>
    /// <remarks>
    /// Rebuilt rather than mutated, and the open stretch is closed first. An
    /// interval measured partly under one threshold and partly under another
    /// would be attributable to neither.
    /// </remarks>
    private IntervalBuilder BuilderFor(AgentPolicy rules)
    {
        if (_builder is not null && _idleThresholdSeconds == rules.IdleThresholdSeconds)
        {
            return _builder;
        }

        Flush();
        _idleThresholdSeconds = rules.IdleThresholdSeconds;
        _builder = new IntervalBuilder(rules.IdleThreshold);
        return _builder;
    }

    private void Flush()
    {
        if (_builder is null)
        {
            return;
        }

        Store(_builder.Flush(clock.UtcNow));
    }

    private void Store(IReadOnlyList<ObservedInterval> intervals)
    {
        if (intervals.Count == 0)
        {
            return;
        }

        IntervalsSpooled += spool.Add(intervals);
        Logger.LogDebug("Spooled {Count} activity intervals", intervals.Count);
    }
}
