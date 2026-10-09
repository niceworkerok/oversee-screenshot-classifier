namespace Oversee.Core.Time;

/// <summary>
/// The agent's source of time and of waiting.
/// </summary>
/// <remarks>
/// Everything the agent does is scheduled: capture every few minutes with
/// jitter, suppress after an idle threshold, back off after a failed upload,
/// force a keyframe every half hour. None of that can be tested honestly
/// against the real clock, because the tests would have to wait out the real
/// intervals, and a test that sleeps is a test nobody runs.
///
/// Production code must take an <see cref="IClock"/> rather than calling
/// <see cref="DateTimeOffset.UtcNow"/> or <see cref="Task.Delay(TimeSpan)"/>
/// directly. A single direct call makes the surrounding logic untestable.
/// </remarks>
public interface IClock
{
    /// <summary>Current time, always UTC. Captures record local time separately.</summary>
    DateTimeOffset UtcNow { get; }

    /// <summary>Waits for the given duration, or until cancelled.</summary>
    Task Delay(TimeSpan duration, CancellationToken cancellationToken = default);
}
