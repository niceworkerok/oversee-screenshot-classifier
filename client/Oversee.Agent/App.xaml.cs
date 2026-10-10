using System.IO;
using System.Windows;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Logging.Abstractions;
using Oversee.Agent.Tray;
using Oversee.Agent.Views;
using Oversee.Core.Policy;
using Oversee.Core.Time;
using Oversee.Core.Transparency;

namespace Oversee.Agent;

/// <summary>
/// The desktop shell. Owns the tray icon and the windows; owns no capture
/// logic.
/// </summary>
/// <remarks>
/// Everything that captures, spools or uploads lives in Oversee.Core so it can
/// be tested headless, and an architecture test keeps it that way. This class
/// shows the person what is happening and gives them the controls the product
/// promises.
///
/// The indicator comes up before anything else, and the agent shuts down if it
/// cannot be shown. That ordering is the point rather than a detail: there is
/// no moment in this agent's life where it is running without a visible sign
/// of it (specs/constitution.md P1).
///
/// The capture and upload workers are not wired in yet — that is V16. What
/// runs today is the whole visible surface: enrol, read the notice, accept or
/// decline, see what is monitored, pause.
/// </remarks>
public partial class App : Application
{
    private readonly IClock _clock = new SystemClock();

    private TrayIconController? _tray;
    private MonitoringGate? _gate;
    private PolicyClient? _policy;
    private PauseController? _pauses;

    protected override void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);

        var data = AgentPaths.DataDirectory();
        var logger = NullLoggerFactory.Instance;

        _policy = new PolicyClient(
            new UnconfiguredPolicySource(),
            new DpapiPolicyCache(data),
            _clock,
            logger.CreateLogger<PolicyClient>());

        _tray = new TrayIconController(
            showDisclosure: ShowDisclosure,
            showWhatIsMonitored: ShowWhatIsMonitored,
            showPause: ShowPause,
            canPause: CanPause);

        _gate = new MonitoringGate(_tray, _policy, _clock, logger.CreateLogger<MonitoringGate>());

        _pauses = new PauseController(
            new DpapiPauseLedger(data),
            _policy,
            _gate,
            _clock,
            logger.CreateLogger<PauseController>());

        try
        {
            // Before anything else. An agent that cannot show its indicator
            // must not reach the point of capturing, and the only honest
            // response is to stop.
            _tray.Show(
                _policy.HasPolicy ? IndicatorState.AwaitingConsent : IndicatorState.Stopped);
        }
        catch (IndicatorUnavailableException unavailable)
        {
            MessageBox.Show(
                unavailable.Message,
                "Oversee cannot start",
                MessageBoxButton.OK,
                MessageBoxImage.Error);
            Shutdown(1);
            return;
        }

        ShowFirstRunIfNeeded();
    }

    /// <summary>
    /// Enrol, then show the notice, in that order.
    /// </summary>
    /// <remarks>
    /// Enrolment has to come first because the disclosure wording is the
    /// administrator's and arrives with the policy. Showing a generic notice
    /// and swapping it afterwards would mean the person acknowledged something
    /// other than what was recorded.
    /// </remarks>
    private void ShowFirstRunIfNeeded()
    {
        if (!_policy!.HasPolicy)
        {
            var enrolment = new EnrollmentWindow(
                defaultServerUrl: "https://",
                enrolAsync: (_, _, _) =>
                    Task.FromResult(new EnrolmentOutcome(Succeeded: false, Code: "unreachable")));

            enrolment.ShowDialog();

            if (!enrolment.Enrolled)
            {
                // Left running and visibly stopped, rather than exiting. An
                // agent that vanished when setup was cancelled would look like
                // one that had been removed.
                _tray!.Show(IndicatorState.Stopped);
                return;
            }
        }

        ShowDisclosure();
    }

    private void ShowDisclosure()
    {
        if (!_policy!.HasPolicy)
        {
            MessageBox.Show(
                "This computer has not been set up yet, so there is no monitoring notice to "
                + "show. Ask your administrator for an enrolment code.",
                "Oversee",
                MessageBoxButton.OK,
                MessageBoxImage.Information);
            return;
        }

        var window = new DisclosureWindow(
            _policy.Current,
            acceptAsync: _ => Task.CompletedTask);

        window.ShowDialog();

        if (window.Accepted)
        {
            _gate!.ConsentGiven();
        }

        Refresh();
    }

    private void ShowWhatIsMonitored()
    {
        if (!_policy!.HasPolicy)
        {
            MessageBox.Show(
                "This computer has not been set up yet, so nothing is being monitored.",
                "Oversee",
                MessageBoxButton.OK,
                MessageBoxImage.Information);
            return;
        }

        new WhatIsMonitoredWindow(_policy.Current, _policy.IsStale, _policy.ConfirmedAt)
            .ShowDialog();
    }

    private void ShowPause()
    {
        if (!_policy!.HasPolicy)
        {
            return;
        }

        new PauseWindow(_pauses!).ShowDialog();
        Refresh();
    }

    private bool CanPause() =>
        _policy!.HasPolicy && _pauses!.RemainingBudget() > TimeSpan.Zero;

    /// <summary>
    /// Put the indicator in whatever state the gate says it should be.
    /// </summary>
    /// <remarks>
    /// Driven by the gate rather than set at each call site, so the icon cannot
    /// disagree with whether capture is actually happening. An icon saying
    /// "recording" while nothing is captured would be a lie in the one place
    /// the person can see.
    /// </remarks>
    private void Refresh()
    {
        var decision = _gate!.MayCapture();

        try
        {
            _tray!.Show(decision.Indicator);
            _tray.RefreshMenu();
        }
        catch (IndicatorUnavailableException)
        {
            Shutdown(1);
        }
    }

    protected override void OnExit(ExitEventArgs e)
    {
        _tray?.Dispose();
        base.OnExit(e);
    }
}

/// <summary>Where the agent keeps its files.</summary>
internal static class AgentPaths
{
    /// <summary>
    /// Under ProgramData rather than the user's profile.
    /// </summary>
    /// <remarks>
    /// The credential store protects its files with machine-scope DPAPI and an
    /// ACL allowing only SYSTEM and Administrators, which only works somewhere
    /// the agent can set that ACL. It also means the spool and credentials
    /// survive a profile being reset.
    /// </remarks>
    public static string DataDirectory()
    {
        var root = Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData);
        var directory = Path.Combine(root, "Oversee", "Agent");
        Directory.CreateDirectory(directory);
        return directory;
    }
}

/// <summary>
/// A policy source that cannot reach anything, used until V16 wires the HTTP
/// client in.
/// </summary>
/// <remarks>
/// Deliberately explicit rather than a null object that pretends to succeed.
/// With this in place the agent starts, shows its indicator as stopped, and
/// says it has not been set up — which is the truth. A stub returning an
/// invented policy would have the agent describing rules nobody approved, which
/// is the one thing the policy client exists to prevent.
/// </remarks>
internal sealed class UnconfiguredPolicySource : IPolicySource
{
    public Task<PolicyFetch?> FetchAsync(string? etag, CancellationToken cancellationToken) =>
        throw new PolicyUnavailableException(
            "This build of the agent cannot reach a server yet.");
}
