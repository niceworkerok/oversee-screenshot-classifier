using System.Drawing;
using System.Runtime.InteropServices;
using System.Windows.Forms;
using Oversee.Core.Transparency;

namespace Oversee.Agent.Tray;

/// <summary>
/// The monitoring indicator, as an icon in the notification area.
/// </summary>
/// <remarks>
/// The visible half of the product's central promise. The gate in
/// <c>Oversee.Core</c> asks <see cref="IsVisible"/> before every capture and
/// stops the agent when the answer is no, so what this class reports has to be
/// the truth rather than what the agent intended.
///
/// WinForms' NotifyIcon rather than hand-rolled Shell_NotifyIcon, for one
/// specific reason: when Explorer restarts it takes the whole notification
/// area with it, and NotifyIcon re-registers itself when that happens. Rolling
/// it by hand means handling TaskbarCreated correctly, and getting that wrong
/// leaves the agent believing it is visible while showing nothing — the exact
/// failure this is meant to prevent.
///
/// What this cannot do is worth stating plainly. Windows lets a person move a
/// tray icon into the overflow flyout, and there is no supported way to detect
/// that or prevent it. So "visible" here means registered with the shell and
/// not hidden by the agent — not that the icon is in the person's line of
/// sight. The other transparency surfaces exist partly because of that gap:
/// the disclosure must be accepted before the first capture, the menu always
/// offers "What is monitored?", and every view of a screenshot is logged
/// server-side.
/// </remarks>
internal sealed class TrayIconController : IMonitoringIndicator, IDisposable
{
    private readonly NotifyIcon _icon;
    private readonly Action _showDisclosure;
    private readonly Action _showWhatIsMonitored;
    private readonly Action _showPause;
    private readonly Func<bool> _canPause;

    private Icon? _current;
    private bool _disposed;

    public TrayIconController(
        Action showDisclosure,
        Action showWhatIsMonitored,
        Action showPause,
        Func<bool> canPause)
    {
        _showDisclosure = showDisclosure;
        _showWhatIsMonitored = showWhatIsMonitored;
        _showPause = showPause;
        _canPause = canPause;

        _icon = new NotifyIcon
        {
            Text = StateIcons.TooltipFor(IndicatorState.Hidden),
            ContextMenuStrip = BuildMenu(),
        };

        // Double-clicking the icon opens the explanation rather than a settings
        // window, because the question a monitored person has is "what is this
        // doing?" and they should not have to find a menu to ask it.
        _icon.DoubleClick += (_, _) => _showWhatIsMonitored();
    }

    public bool IsVisible => !_disposed && _icon.Visible;

    public IndicatorState State { get; private set; } = IndicatorState.Hidden;

    public void Show(IndicatorState state)
    {
        ObjectDisposedException.ThrowIf(_disposed, this);

        try
        {
            var replacement = StateIcons.For(state);

            // Assigned before the old one is disposed, so the tray is never
            // momentarily pointed at a destroyed icon.
            _icon.Icon = replacement;
            _icon.Text = StateIcons.TooltipFor(state);
            _icon.Visible = true;

            _current?.Dispose();
            _current = replacement;
            State = state;
        }
        catch (Exception exception) when (exception is InvalidOperationException
                                              or ExternalException
                                              or ArgumentException)
        {
            // Turned into the typed failure the gate understands, which stops
            // the agent. Carrying on would mean monitoring with nothing on
            // screen.
            throw new IndicatorUnavailableException(
                "The monitoring indicator could not be shown in the notification area. "
                + "The agent will stop rather than monitor without it.",
                exception);
        }

        if (!_icon.Visible)
        {
            // Belt and braces. NotifyIcon can decline silently on a session
            // with no shell, and a silent decline is indistinguishable from
            // working until somebody looks at the taskbar.
            throw new IndicatorUnavailableException(
                "The notification area accepted the indicator but is not showing it. "
                + "The agent will stop rather than monitor without it.");
        }
    }

    public void Hide()
    {
        if (_disposed)
        {
            return;
        }

        _icon.Visible = false;
        State = IndicatorState.Hidden;
    }

    /// <summary>
    /// Rebuild the menu, so "Pause" reflects whether a pause is available.
    /// </summary>
    public void RefreshMenu() => _icon.ContextMenuStrip = BuildMenu();

    private ContextMenuStrip BuildMenu()
    {
        var menu = new ContextMenuStrip();

        // First, and always present. The whole point of the menu is that the
        // person can find out what is happening to them without asking
        // anybody.
        menu.Items.Add("What is monitored?", null, (_, _) => _showWhatIsMonitored());
        menu.Items.Add("Show the monitoring notice", null, (_, _) => _showDisclosure());
        menu.Items.Add(new ToolStripSeparator());

        var pause = new ToolStripMenuItem("Pause monitoring…", null, (_, _) => _showPause())
        {
            Enabled = _canPause(),
        };
        if (!pause.Enabled)
        {
            pause.ToolTipText = "No pause allowance is left today.";
        }

        menu.Items.Add(pause);

        // Deliberately no "Exit". A monitored person closing the agent would
        // defeat the point, and an exit item would imply they may. Stopping it
        // is an administrator's action, through revocation.
        return menu;
    }

    public void Dispose()
    {
        if (_disposed)
        {
            return;
        }

        _disposed = true;
        _icon.Visible = false;
        _icon.Dispose();
        _current?.Dispose();
        _current = null;
    }
}
