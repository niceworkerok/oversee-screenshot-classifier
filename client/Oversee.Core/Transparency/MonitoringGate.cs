using Microsoft.Extensions.Logging;
using Oversee.Core.Policy;

namespace Oversee.Core.Transparency;

/// <summary>Why the agent may or may not capture right now.</summary>
public enum CaptureVerdict
{
    /// <summary>Everything required is in place.</summary>
    Allowed = 0,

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
/// One of its conditions is the product's integrity rather than a feature.
/// There used to be two: capture was also refused until the monitored person
/// acknowledged the notice, here as well as at the server, so that no
/// screenshot ever reached the disk of somebody who had not been told. The
/// notice was removed on 2026-10-11 (`specs/plan.md` §2.7) and that check
/// went with it.
///
/// No capture without a visible indicator, and a missing indicator stops the
/// agent rather than merely skipping the capture. An agent that monitored
/// invisibly, even briefly, would make the product's central claim false; one
/// that retried quietly would do the same for as long as the retrying lasted.
///
/// The gate is asked per capture rather than once at startup, because all of
/// these can change while the agent runs: an administrator revokes the device,
/// the disclosure wording changes, the shell loses its icon.
/// </remarks>
public sealed class MonitoringGate
{
    private readonly IMonitoringIndicator _indicator;
    private readonly PolicyClient _policy;
    private readonly ILogger<MonitoringGate> _logger;

    private CaptureVerdict _lastVerdict = CaptureVerdict.NoPolicy;

    public MonitoringGate(
        IMonitoringIndicator indicator,
        PolicyClient policy,
        ILogger<MonitoringGate> logger)
    {
        _indicator = indicator;
        _policy = policy;
        _logger = logger;
    }

    /// <summary>Whether the server has withdrawn this device.</summary>
    public bool Withdrawn { get; private set; }

    /// <summary>The server withdrew the device: stop and purge.</summary>
    public void DeviceWithdrawn(string reason)
    {
        Withdrawn = true;
        _logger.LogWarning("This device has been withdrawn: {Reason}", reason);
    }

    /// <summary>Whether the server has stopped recognising this device's token.</summary>
    public bool CredentialsRejected { get; private set; }

    /// <summary>
    /// Raised once, the first time a worker reports a rejected token, so the
    /// shell can enrol again. Raised on the worker's thread.
    /// </summary>
    public event EventHandler? CredentialsRejectedRaised;

    /// <summary>
    /// The server answered as if it had never seen this device.
    /// </summary>
    /// <remarks>
    /// Not a capture verdict. Captures keep going into the spool, which the
    /// next device uploads; only the shell can act on this, by joining again,
    /// and it needs telling once rather than by every worker on every retry
    /// (<c>specs/plan.md</c> F6). A withdrawal is a different answer,
    /// <c>device_revoked</c>, and goes to <see cref="DeviceWithdrawn"/>.
    /// </remarks>
    public void DeviceUnknown(string reason)
    {
        if (CredentialsRejected)
        {
            return;
        }

        CredentialsRejected = true;
        _logger.LogWarning("The server does not recognise this device: {Reason}", reason);
        CredentialsRejectedRaised?.Invoke(this, EventArgs.Empty);
    }

    /// <summary>
    /// May a capture be taken at this instant?
    /// </summary>
    /// <remarks>
    /// The order of the checks is deliberate, because the first failing one is
    /// what gets reported and shown. The indicator comes first: it is the only
    /// condition that stops the agent rather than skipping a capture, so it
    /// should not be masked by a refusal that merely means "not now".
    /// Withdrawal comes next because it is terminal, then the merely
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

        return new CaptureDecision(CaptureVerdict.Allowed, "Monitoring is running.");
    }
}
