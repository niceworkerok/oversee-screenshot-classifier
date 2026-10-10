using System.ComponentModel;
using System.Windows;
using System.Windows.Input;
using Oversee.Core.Policy;
using Oversee.Core.Transparency;

namespace Oversee.Agent.Views;

/// <summary>
/// The notice a person must read before anything is captured.
/// </summary>
/// <remarks>
/// Shows two things: the administrator's wording, served by the server and
/// acknowledged by its digest, and the agent's own account of what it does,
/// derived from the policy. Both on purpose — the person can check one against
/// the other, and if they disagree that is worth knowing.
///
/// Non-dismissable, and that needs care to get right rather than just setting
/// a flag. The close button is removed, Escape and Alt+F4 are swallowed, and
/// closing is refused unless the window itself decided to close. The point is
/// not to trap anybody: "Not now" is a real answer that leaves the agent idle.
/// It is that a notice which can be flicked away without a decision leaves the
/// person unsure whether monitoring started, and that uncertainty is the thing
/// this product cannot afford.
/// </remarks>
public partial class DisclosureWindow : Window
{
    private readonly Func<CancellationToken, Task> _acceptAsync;
    private bool _closing;

    /// <param name="policy">The rules in force, which the notice describes.</param>
    /// <param name="acceptAsync">
    /// Posts the acknowledgement to the server. Taken as a callback so this
    /// window knows nothing about HTTP, and so a failure to record consent
    /// keeps the window open rather than letting capture begin on an
    /// acknowledgement the server never received.
    /// </param>
    public DisclosureWindow(AgentPolicy policy, Func<CancellationToken, Task> acceptAsync)
    {
        ArgumentNullException.ThrowIfNull(policy);

        _acceptAsync = acceptAsync;
        InitializeComponent();

        DisclosureText.Text = policy.DisclosureText;
        CollectedFacts.ItemsSource = WhatIsMonitored.Collected(policy);
        NotCollectedFacts.ItemsSource = WhatIsMonitored.NotCollected;
    }

    /// <summary>Whether the person accepted and the server recorded it.</summary>
    public bool Accepted { get; private set; }

    protected override void OnSourceInitialized(EventArgs e)
    {
        base.OnSourceInitialized(e);
        WindowChrome.RemoveCloseButton(this);
    }

    protected override void OnPreviewKeyDown(KeyEventArgs e)
    {
        // Escape and Alt+F4 both close a window by default. Swallowed, because
        // a decision is being asked for and a reflex is not one.
        if (e.Key is Key.Escape
            || (e.Key is Key.System && e.SystemKey is Key.F4))
        {
            e.Handled = true;
            return;
        }

        base.OnPreviewKeyDown(e);
    }

    protected override void OnClosing(CancelEventArgs e)
    {
        // Refused unless this window decided to close. Covers the paths the
        // key handler does not: the taskbar's close command, and anything that
        // calls Close from outside.
        e.Cancel = !_closing;
        base.OnClosing(e);
    }

    private async void OnAccept(object sender, RoutedEventArgs e)
    {
        AcceptButton.IsEnabled = false;
        DeclineButton.IsEnabled = false;
        Status.Text = string.Empty;

        try
        {
            await _acceptAsync(CancellationToken.None).ConfigureAwait(true);
            Accepted = true;
            Finish();
        }
        catch (Exception exception)
        {
            // Kept open deliberately. If the server did not record the
            // acknowledgement then capture must not begin, and closing here
            // would leave the agent believing it had consent it cannot prove.
            Status.Text = "Could not record your acceptance. Please try again.";
            AcceptButton.IsEnabled = true;
            DeclineButton.IsEnabled = true;

            System.Diagnostics.Debug.WriteLine(exception);
        }
    }

    private void OnDecline(object sender, RoutedEventArgs e)
    {
        // A real choice. The agent stays idle, the indicator keeps saying it is
        // waiting, and the notice can be reopened from the tray menu. A notice
        // that can only be agreed to is not consent.
        Accepted = false;
        Finish();
    }

    private void Finish()
    {
        _closing = true;
        Close();
    }
}
