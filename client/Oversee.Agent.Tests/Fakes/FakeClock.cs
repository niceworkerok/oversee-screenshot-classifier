using Oversee.Core.Time;

namespace Oversee.Agent.Tests.Fakes;

/// <summary>
/// A clock the test controls completely.
/// </summary>
/// <remarks>
/// Lives in the test project rather than in Oversee.Core on purpose. A test
/// double shipped inside the production assembly is a double that can end up
/// wired in by accident, and the agent has no business carrying code whose
/// only job is to make time stand still.
///
/// <see cref="Advance"/> moves time forward and releases any wait whose
/// deadline has passed, so a test can exercise a thirty-minute keyframe
/// interval in microseconds.
/// </remarks>
public sealed class FakeClock : IClock
{
    private readonly object _gate = new();
    private readonly List<Waiter> _waiters = [];

    public FakeClock(DateTimeOffset? start = null) =>
        UtcNow = start ?? new DateTimeOffset(2026, 1, 1, 9, 0, 0, TimeSpan.Zero);

    public DateTimeOffset UtcNow { get; private set; }

    /// <summary>How many waits are currently outstanding. Useful in assertions.</summary>
    public int PendingWaits
    {
        get
        {
            lock (_gate)
            {
                return _waiters.Count;
            }
        }
    }

    public Task Delay(TimeSpan duration, CancellationToken cancellationToken = default)
    {
        if (cancellationToken.IsCancellationRequested)
        {
            return Task.FromCanceled(cancellationToken);
        }

        // A non-positive delay is already due, which mirrors Task.Delay.
        if (duration <= TimeSpan.Zero)
        {
            return Task.CompletedTask;
        }

        var waiter = new Waiter(UtcNow + duration);

        lock (_gate)
        {
            _waiters.Add(waiter);
        }

        if (cancellationToken.CanBeCanceled)
        {
            // Cancelling removes the waiter, so a cancelled delay does not leak
            // and does not later get completed by Advance.
            var registration = cancellationToken.Register(() =>
            {
                lock (_gate)
                {
                    _waiters.Remove(waiter);
                }

                waiter.Completion.TrySetCanceled(cancellationToken);
            });

            _ = waiter.Completion.Task.ContinueWith(
                _ => registration.Dispose(),
                CancellationToken.None,
                TaskContinuationOptions.ExecuteSynchronously,
                TaskScheduler.Default);
        }

        return waiter.Completion.Task;
    }

    /// <summary>Moves time forward and completes every wait now due.</summary>
    public void Advance(TimeSpan by)
    {
        if (by < TimeSpan.Zero)
        {
            throw new ArgumentOutOfRangeException(nameof(by), "Time does not run backwards.");
        }

        List<Waiter> due;
        lock (_gate)
        {
            UtcNow += by;
            due = _waiters.Where(w => w.DueAt <= UtcNow).ToList();
            foreach (var waiter in due)
            {
                _waiters.Remove(waiter);
            }
        }

        foreach (var waiter in due)
        {
            waiter.Completion.TrySetResult();
        }
    }

    private sealed class Waiter(DateTimeOffset dueAt)
    {
        public DateTimeOffset DueAt { get; } = dueAt;

        public TaskCompletionSource Completion { get; } =
            new(TaskCreationOptions.RunContinuationsAsynchronously);
    }
}
