using Microsoft.Extensions.Logging;
using Oversee.Core.Policy;
using Oversee.Core.Time;

namespace Oversee.Core.Transparency;

/// <summary>Why the agent may or may not capture right now.</summary>
public enum CaptureVerdict
{
    /// <summary>Everything required is in place.</summary>
    Allowed = 0,

    /// <summary>The person has not acknowledged the current notice.</summary>
    AwaitingConsent = 1,

    /// <summary>They paused monitoring, within their allowance.</summary>
    Paused = 2,

    /// <summary>No rules have been approved, so there is nothing to run under.</summary>
    NoPolicy = 3,

    /// <summary>The server withdrew this device.</summary>
    Withdrawn = 4,

    /// <summary>
    /// The indicator is not on screen. Fatal rather than a refusal: the agent
    /// stops.
    /// </summary>
    IndicatorMissing = 5,
}

/// <summary>
/// A decision, with the reason, so a caller never has to guess.
/// </summary>
/// <param name="Verdict">The answer.</param>
/// <param name="Reason">
/// Something that can be shown to a person or written to a log, rather than an
/// enum name.
/// </param>
public sealed record CaptureDecision(CaptureVerdict Verdict, string Reason)
{
    public bool IsAllowed => Verdict == CaptureVerdict.Allowed;

    /// <summary>
    /// Whether this means stop the agent rather than skip this capture.
    /// </summary>
    public bool IsFatal => Verdict is CaptureVerdict.IndicatorMissing;

    /// <summary>
    /// What the indicator should be showing, given this decision.
    /// </summary>
    public IndicatorState Indicator => Verdict switch
    {
        CaptureVerdict.Allowed => IndicatorState.Recording,
        CaptureVerdict.AwaitingConsent => IndicatorState.AwaitingConsent,
        CaptureVerdict.Paused => IndicatorState.Paused,
        _ => IndicatorState.Stopped,
    };

    public override string ToString() => $"{Verdict}: {Reason}";
}

/// <summary>
/// The single place that decides whether a capture may be taken.
/// </summary>
/// <remarks>
/// Every capture path asks this first, and it exists so the answer is in one
/// place rather than spread across the workers where one of them could forget.
///
/// Two of its conditions are the product's integrity rather than features.
///
/// No capture before the monitored person has acknowledged the notice. The
/// server enforces this too — it refuses uploads from an unconsented device —
/// but enforcing it here as well is what stops a screenshot ever reaching the
/// disk of a person who has not been told. A refusal at the server would come
/// after the image already existed locally.
///
/// No capture without a visible indicator, and a missing indicator stops the
/// agent rather than merely skipping the capture. An agent that monitored
/// invisibly, even briefly, would make the product's central claim false; one
/// that retried quietly would do the same for as long as the retrying lasted.
///
/// The gate is asked per capture rather than once at startup, because all of
/// these can change while the agent runs: an administrator revokes the device,
/// the disclosure wording changes, the person pauses, the shell loses its
/// icon.
/// </remarks>
public sealed class MonitoringGate
{
    private readonly IMonitoringIndicator _indicator;
    private readonly PolicyClient _policy;
    private readonly IClock _clock;
    private readonly ILogger<MonitoringGate> _logger;

    private CaptureVerdict _lastVerdict = CaptureVerdict.NoPolicy;

    public MonitoringGate(
        IMonitoringIndicator indicator,
        PolicyClient policy,
        IClock clock,
        ILogger<MonitoringGate> logger)
    {
        _indicator = indicator;
        _policy = policy;
        _clock = clock;
        _logger = logger;
    }

    /// <summary>
    /// Whether the person has acknowledged the wording currently in force.
    /// </summary>
    /// <remarks>
    /// Set from the server's answer, which is keyed on the disclosure digest
    /// rather than the policy version — so changing what people are told
    /// requires a fresh acknowledgement, while changing an interval does not.
    /// </remarks>
    public bool ConsentRecorded { get; private set; }

    /// <summary>Whether the server has withdrawn this device.</summary>
    public bool Withdrawn { get; private set; }

    /// <summary>When the current pause ends, if there is one.</summary>
    public DateTimeOffset? PausedUntil { get; private set; }

    /// <summary>
    /// Record that the person acknowledged the current notice.
    /// </summary>
    public void ConsentGiven()
    {
        ConsentRecorded = true;
        _logger.LogInformation("The monitoring notice was acknowledged; capture may begin");
    }

    /// <summary>
    /// Record that acknowledgement is needed again, because the wording
    /// changed or the server said so.
    /// </summary>
    public void ConsentWithdrawn(string reason)
    {
        ConsentRecorded = false;
        _logger.LogInformation("Capture suspended until the notice is acknowledged: {Reason}", reason);
    }

    /// <summary>The server withdrew the device: stop and purge.</summary>
    public void DeviceWithdrawn(string reason)
    {
        Withdrawn = true;
        _logger.LogWarning("This device has been withdrawn: {Reason}", reason);
    }

    /// <summary>Begin a pause the person asked for and the budget allowed.</summary>
    public void PauseUntil(DateTimeOffset until) => PausedUntil = until;

    /// <summary>End a pause early.</summary>
    public void Resume() => PausedUntil = null;

    /// <summary>
    /// May a capture be taken at this instant?
    /// </summary>
    /// <remarks>
    /// The order of the checks is deliberate, because the first failing one is
    /// what gets reported and shown. The indicator comes first: it is the only
    /// condition that stops the agent rather than skipping a capture, so it
    /// should not be masked by a refusal that merely means "not now".
    /// Withdrawal comes next because it is terminal, then consent, which is
    /// the condition that must never be skipped past, then the merely
    /// temporary ones.
    /// </remarks>
    public CaptureDecision MayCapture()
    {
        var decision = Decide();

        if (decision.Verdict != _lastVerdict)
        {
            // Logged on change rather than per capture. At a capture a minute
            // for weeks, logging every refusal would bury everything else.
            _logger.Log(
                decision.IsFatal ? LogLevel.Error : LogLevel.Information,
                "Capture state is now {Decision}",
                decision);
            _lastVerdict = decision.Verdict;
        }

        return decision;
    }

    private CaptureDecision Decide()
    {
        if (!_indicator.IsVisible)
        {
            return new CaptureDecision(
                CaptureVerdict.IndicatorMissing,
                "The monitoring indicator is not on screen. The agent will stop rather than "
                + "monitor invisibly.");
        }

        if (Withdrawn)
        {
            return new CaptureDecision(
                CaptureVerdict.Withdrawn,
                "This device has been withdrawn by an administrator.");
        }

        if (!_policy.HasPolicy)
        {
            return new CaptureDecision(
                CaptureVerdict.NoPolicy,
                "No capture policy has been approved for this device yet.");
        }

        if (!ConsentRecorded || _policy.ConsentRequired)
        {
            return new CaptureDecision(
                CaptureVerdict.AwaitingConsent,
                "The monitoring notice has not been acknowledged on this workstation.");
        }

        if (PausedUntil is { } until && _clock.UtcNow < until)
        {
            var remaining = until - _clock.UtcNow;
            return new CaptureDecision(
                CaptureVerdict.Paused,
                $"Monitoring is paused for another {remaining.TotalMinutes:0} minutes.");
        }

        if (PausedUntil is not null)
        {
            // The pause ran out. Cleared here so the state does not linger and
            // make a later report say "paused" about a person who is working.
            PausedUntil = null;
        }

        return new CaptureDecision(CaptureVerdict.Allowed, "Monitoring is running.");
    }
}
