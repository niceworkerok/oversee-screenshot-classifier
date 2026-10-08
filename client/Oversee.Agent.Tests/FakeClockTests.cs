using Oversee.Agent.Tests.Fakes;

namespace Oversee.Agent.Tests;

/// <summary>
/// The fake clock is test infrastructure every later timing test depends on,
/// so it gets tested itself. A fake that quietly misbehaves would make those
/// tests pass while the real behaviour is wrong.
/// </summary>
public class FakeClockTests
{
    [Fact]
    public void Starts_at_the_given_time()
    {
        var start = new DateTimeOffset(2026, 3, 4, 10, 30, 0, TimeSpan.Zero);

        Assert.Equal(start, new FakeClock(start).UtcNow);
    }

    [Fact]
    public void Advance_moves_time_forward()
    {
        var clock = new FakeClock();
        var before = clock.UtcNow;

        clock.Advance(TimeSpan.FromMinutes(3));

        Assert.Equal(before.AddMinutes(3), clock.UtcNow);
    }

    [Fact]
    public async Task Delay_does_not_complete_before_its_deadline()
    {
        var clock = new FakeClock();

        var delay = clock.Delay(TimeSpan.FromMinutes(5));
        clock.Advance(TimeSpan.FromMinutes(4));

        Assert.False(delay.IsCompleted);
        Assert.Equal(1, clock.PendingWaits);
        await Task.Yield();
    }

    [Fact]
    public async Task Delay_completes_once_its_deadline_passes()
    {
        var clock = new FakeClock();

        var delay = clock.Delay(TimeSpan.FromMinutes(5));
        clock.Advance(TimeSpan.FromMinutes(5));

        await delay;
        Assert.Equal(0, clock.PendingWaits);
    }

    [Fact]
    public async Task A_single_advance_releases_every_delay_now_due()
    {
        var clock = new FakeClock();

        var soon = clock.Delay(TimeSpan.FromSeconds(30));
        var later = clock.Delay(TimeSpan.FromMinutes(30));

        clock.Advance(TimeSpan.FromMinutes(31));

        await Task.WhenAll(soon, later);
    }

    [Fact]
    public async Task A_delay_that_is_not_yet_due_stays_pending()
    {
        var clock = new FakeClock();

        var soon = clock.Delay(TimeSpan.FromSeconds(30));
        var later = clock.Delay(TimeSpan.FromMinutes(30));

        clock.Advance(TimeSpan.FromMinutes(1));

        await soon;
        Assert.False(later.IsCompleted);
        Assert.Equal(1, clock.PendingWaits);
    }

    [Fact]
    public async Task A_zero_delay_is_already_due()
    {
        var clock = new FakeClock();

        await clock.Delay(TimeSpan.Zero);

        Assert.Equal(0, clock.PendingWaits);
    }

    [Fact]
    public async Task Cancelling_a_delay_cancels_its_task()
    {
        var clock = new FakeClock();
        using var cts = new CancellationTokenSource();

        var delay = clock.Delay(TimeSpan.FromMinutes(5), cts.Token);
        await cts.CancelAsync();

        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => delay);
    }

    [Fact]
    public async Task A_cancelled_delay_is_not_completed_by_a_later_advance()
    {
        // Otherwise a cancelled wait would leak and could fire long after the
        // work it belonged to was abandoned.
        var clock = new FakeClock();
        using var cts = new CancellationTokenSource();

        var delay = clock.Delay(TimeSpan.FromMinutes(5), cts.Token);
        await cts.CancelAsync();
        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => delay);

        clock.Advance(TimeSpan.FromMinutes(10));

        Assert.Equal(0, clock.PendingWaits);
        Assert.True(delay.IsCanceled);
    }

    [Fact]
    public async Task An_already_cancelled_token_returns_a_cancelled_task()
    {
        var clock = new FakeClock();
        using var cts = new CancellationTokenSource();
        await cts.CancelAsync();

        var delay = clock.Delay(TimeSpan.FromMinutes(5), cts.Token);

        Assert.True(delay.IsCanceled);
    }

    [Fact]
    public void Time_cannot_run_backwards()
    {
        var clock = new FakeClock();

        Assert.Throws<ArgumentOutOfRangeException>(() => clock.Advance(TimeSpan.FromMinutes(-1)));
    }
}
