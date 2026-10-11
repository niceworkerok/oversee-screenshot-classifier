using System.ComponentModel;
using System.Windows;
using System.Windows.Input;

namespace Oversee.Agent.Views;

/// <summary>
/// Asks the person at the machine for their name, once, before enrolment.
/// </summary>
/// <remarks>
/// The only thing this agent ever asks anybody to type. It is shown before the
/// machine joins the server, so the name travels with the enrolment and no
/// screenshot can exist without one.
///
/// Not a sign-in, and the wording says so. There is no password and the name
/// is checked against nothing, because the agent cannot verify who is at a
/// keyboard — and a name presented as verified when it is not would be worse
/// than no name at all, since it would appear beside somebody else's
/// screenshots as though it meant something.
///
/// Closing it is refused the same way the disclosure refuses it. A person who
/// dismissed this would leave a machine that is monitored and anonymous, which
/// is the combination the product exists to avoid; the way out is to stop the
/// agent, which is an administrator's action.
/// </remarks>
public partial class RegisterWindow : Window
{
    private bool _answered;

    public RegisterWindow(string suggestion)
    {
        InitializeComponent();

        // Prefilled with the Windows account so the common case is one click.
        // Still editable, because the account a machine runs under is often
        // not the name a supervisor would recognise.
        NameBox.Text = suggestion ?? string.Empty;
        NameBox.SelectAll();
        Loaded += (_, _) => NameBox.Focus();
    }

    /// <summary>The name that was given. Never blank once the window closes.</summary>
    public string RegisteredName { get; private set; } = string.Empty;

    private void OnNameChanged(object sender, RoutedEventArgs e)
    {
        if (Hint.Visibility == Visibility.Visible && NameBox.Text.Trim().Length > 0)
        {
            Hint.Visibility = Visibility.Collapsed;
        }
    }

    private void OnContinue(object sender, RoutedEventArgs e)
    {
        var name = NameBox.Text.Trim();
        if (name.Length == 0)
        {
            // Said in the window rather than in a second dialog. A message box
            // on top of a form is one more thing to dismiss.
            Hint.Visibility = Visibility.Visible;
            NameBox.Focus();
            return;
        }

        RegisteredName = name;
        _answered = true;
        DialogResult = true;
    }

    protected override void OnClosing(CancelEventArgs e)
    {
        ArgumentNullException.ThrowIfNull(e);

        // Alt+F4 and the close button both land here. Refused until the
        // question is answered, for the reason in the class remarks.
        if (!_answered)
        {
            e.Cancel = true;
            Hint.Visibility = Visibility.Visible;
            NameBox.Focus();
            return;
        }

        base.OnClosing(e);
    }

    protected override void OnKeyDown(KeyEventArgs e)
    {
        ArgumentNullException.ThrowIfNull(e);

        if (e.Key == Key.Escape)
        {
            e.Handled = true;
            return;
        }

        base.OnKeyDown(e);
    }
}
