using System.Globalization;
using System.Windows;
using Oversee.Core.Policy;
using Oversee.Core.Transparency;

namespace Oversee.Agent.Views;

/// <summary>
/// The agent's own account of what it does, available at any time.
/// </summary>
/// <remarks>
/// Separate from the disclosure on purpose. The disclosure is the
/// administrator's wording, shown once and acknowledged; this is the agent
/// describing its actual behaviour, reachable from the tray whenever somebody
/// wonders. The two exist together so a person can hold one against the other.
/// </remarks>
public partial class WhatIsMonitoredWindow : Window
{
    public WhatIsMonitoredWindow(AgentPolicy policy, bool policyIsStale, DateTimeOffset? confirmedAt)
    {
        ArgumentNullException.ThrowIfNull(policy);

        InitializeComponent();

        Subtitle.Text =
            "These are the rules in force on this computer right now. They come from your "
            + "organisation's settings, not from this program, and this page is built from "
            + "them — so it cannot tell you something different from what is actually "
            + "happening.";

        CollectedFacts.ItemsSource = WhatIsMonitored.Collected(policy);
        NotCollectedFacts.ItemsSource = WhatIsMonitored.NotCollected;

        PolicyFooter.Text = Footer(policy, policyIsStale, confirmedAt);
    }

    /// <summary>
    /// Says which version of the rules this is, and when they were last
    /// confirmed.
    /// </summary>
    /// <remarks>
    /// Staleness is shown rather than hidden. An agent that has been offline
    /// is running under rules that were approved but may no longer be current,
    /// and a person reading this page is entitled to know that what they are
    /// reading is a day old rather than being told it as though it were
    /// certain.
    /// </remarks>
    private static string Footer(
        AgentPolicy policy,
        bool policyIsStale,
        DateTimeOffset? confirmedAt)
    {
        var version = string.Create(
            CultureInfo.InvariantCulture,
            $"Settings version {policy.PolicyVersion}.");

        if (confirmedAt is null)
        {
            return version + " Not yet confirmed with the server.";
        }

        var when = confirmedAt.Value.ToLocalTime().ToString("f", CultureInfo.CurrentCulture);

        return policyIsStale
            ? version
              + $" Last confirmed with the server on {when}. This computer has not been able "
              + "to reach the server since, so these settings may have changed."
            : version + $" Confirmed with the server on {when}.";
    }
}
