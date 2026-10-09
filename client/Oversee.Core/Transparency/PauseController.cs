using Microsoft.Extensions.Logging;
using Oversee.Core.Policy;
using Oversee.Core.Time;

namespace Oversee.Core.Transparency;

/// <summary>
/// The answer to a request to pause monitoring.
/// </summary>
/// <param name="Granted">Whether monitoring is now paused.</param>
/// <param name="Until">When it resumes, if granted.</param>
/// <param name="RemainingBudget">
/// What is left of today's allowance after this request. Returned whether or
/// not the pause was granted, because a refusal has to say how much is left
/// rather than simply "no".
/// </param>
/// <param name="Reason">
/// Something that can be shown to the person. A refusal they cannot
/// understand is a refusal they will assume is a bug.
/// </param>
public sealed record PauseDecision(
    bool Granted,
    DateTimeOffset? Until,
    TimeSpan RemainingBudget,
    string Reason);

/// <summary>
/// Grants pauses within the limits the administrator set.
/// </summary>
/// <remarks>
/// A pause exists because monitoring somebody's screen all day with no way to
/// step out of it is not a product anybody should ship: a person takes a
/// personal call, opens their payslip, helps a colleague with their password.
/// `specs/plan.md` §2.3 lists it among the things that are not deferred.
///
/// Two limits, both from the policy rather than from constants here: how long
/// one pause may last, and how much in total per day. The daily figure is what
/// stops a pause becoming an off switch, and it is counted in the
/// workstation's own timezone, because an allowance for the day means the
/// person's day.
///
/// The ledger is persisted and protected, because restarting the agent or
/// editing a file are the two obvious ways to defeat a budget. Neither is
/// stopped absolutely — see <see cref="DpapiPauseLedger"/> — and the real
/// backstop is that a pause is reported to the server as a `paused` interval.
/// A person who pauses all day has produced a timeline that says so.
/// </remarks>
public sealed class PauseController
{
    private readonly IPauseLedger _ledger;
    private readonly PolicyClient _policy;
    private readonly MonitoringGate _gate;
    private readonly IClock _clock;
    private readonly ILogger<PauseController> _logger;
    private readonly TimeZoneInfo _localZone;

    public PauseController(
        IPauseLedger ledger,
        PolicyClient policy,
        MonitoringGate gate,
        IClock clock,
        ILogger<PauseController> logger,
        TimeZoneInfo? localZone = null)
    {
        _ledger = ledger;
        _policy = policy;
        _gate = gate;
        _clock = clock;
        _logger = logger;
        _localZone = localZone ?? TimeZoneInfo.Local;
    }

    /// <summary>What is left of today's allowance.</summary>
    public TimeSpan RemainingBudget()
    {
        var allowance = TimeSpan.FromMinutes(_policy.Current.PauseDailyBudgetMinutes);
        var used = TimeSpan.FromMinutes(UsedToday());
        return used >= allowance ? TimeSpan.Zero : allowance - used;
    }

    /// <summary>The longest single pause the policy permits.</summary>
    public TimeSpan MaximumSinglePause() =>
        TimeSpan.FromMinutes(_policy.Current.PauseMaxMinutes);

    /// <summary>
    /// Ask to pause for a while.
    /// </summary>
    /// <remarks>
    /// A request longer than either limit is shortened rather than refused.
    /// Somebody asking for thirty minutes with ten left wants to step away, and
    /// giving them ten is more useful than telling them no — and the dialog
    /// shows what was actually granted, so nothing is hidden.
    /// </remarks>
    public PauseDecision Request(TimeSpan requested, string reason)
    {
        if (requested <= TimeSpan.Zero)
        {
            return new PauseDecision(
                false, null, RemainingBudget(), "A pause has to be longer than nothing.");
        }

        var remaining = RemainingBudget();
        if (remaining <= TimeSpan.Zero)
        {
            var allowance = _policy.Current.PauseDailyBudgetMinutes;
            _logger.LogInformation("A pause was requested with no budget left for today");
            return new PauseDecision(
                false,
                null,
                TimeSpan.Zero,
                $"Today's pause allowance of {allowance} minutes is used up. It resets "
                + "tomorrow.");
        }

        var granted = Shortest(requested, remaining, MaximumSinglePause());
        var until = _clock.UtcNow + granted;

        Record(granted);
        _gate.PauseUntil(until);

        _logger.LogInformation(
            "Monitoring paused for {Minutes} minutes: {Reason}",
            granted.TotalMinutes,
            reason);

        return new PauseDecision(
            true,
            until,
            RemainingBudget(),
            granted < requested
                ? $"Paused for {granted.TotalMinutes:0} minutes, which is all that was "
                  + "available."
                : $"Paused for {granted.TotalMinutes:0} minutes.");
    }

    /// <summary>
    /// End the pause early, at the person's request.
    /// </summary>
    /// <remarks>
    /// The unused remainder is not refunded. It was granted and recorded, and
    /// refunding it would make the budget resettable by pausing and resuming
    /// repeatedly. Being plain about that in the dialog is better than a budget
    /// that does not hold.
    /// </remarks>
    public void Resume()
    {
        _gate.Resume();
        _logger.LogInformation("Monitoring resumed at the user's request");
    }

    private int UsedToday()
    {
        var today = Today();
        var usage = _ledger.Load();
        return usage is not null && usage.LocalDate == today ? usage.MinutesUsed : 0;
    }

    private void Record(TimeSpan granted)
    {
        var today = Today();
        var minutes = (int)Math.Ceiling(granted.TotalMinutes);

        // Rounded up, so a succession of thirty-second pauses cannot spend an
        // afternoon while the ledger reads zero.
        _ledger.Save(new PauseUsage(today, UsedToday() + minutes));
    }

    private string Today() =>
        TimeZoneInfo
            .ConvertTime(_clock.UtcNow, _localZone)
            .ToString("yyyy-MM-dd", System.Globalization.CultureInfo.InvariantCulture);

    private static TimeSpan Shortest(TimeSpan a, TimeSpan b, TimeSpan c) =>
        a < b ? (a < c ? a : c) : (b < c ? b : c);
}
