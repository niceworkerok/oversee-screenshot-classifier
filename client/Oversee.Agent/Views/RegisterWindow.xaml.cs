using System.Windows;

namespace Oversee.Agent.Views;

/// <summary>
/// Asks the person at the machine for their name, and lets them change it.
/// </summary>
/// <remarks>
/// Offered once when the machine joins and reachable from the tray for ever
/// after. Dismissible on purpose: the agent should start and keep working
/// whether or not anybody answers, and a name nobody wanted to give is not
/// worth blocking monitoring over. An unanswered machine shows "not given" on
/// the review pages, which is at least honest.
///
/// Not a sign-in. There is no password and the name is checked against
/// nothing, because the agent cannot verify who is at a keyboard, and a name
/// presented as verified when it is not would sit beside somebody else's
/// screenshots looking like an answer.
/// </remarks>
public partial class RegisterWindow : Window
{
    public RegisterWindow(string current)
    {
        InitializeComponent();

        // Prefilled, so the common case is one click. Editable, because the
        // Windows account a machine runs under is often not the name a
        // supervisor would recognise.
        NameBox.Text = current ?? string.Empty;
        NameBox.SelectAll();
        Loaded += (_, _) => NameBox.Focus();
    }

    /// <summary>
    /// The name that was given, or null when the person chose not to answer.
    /// </summary>
    /// <remarks>
    /// Null and empty mean different things to the caller: null is "leave
    /// whatever the server already has", empty is "clear it". Collapsing them
    /// would make "Not now" quietly erase a name somebody set last week.
    /// </remarks>
    public string? RegisteredName { get; private set; }

    private void OnSave(object sender, RoutedEventArgs e)
    {
        RegisteredName = NameBox.Text.Trim();
        DialogResult = true;
    }

    private void OnLater(object sender, RoutedEventArgs e)
    {
        RegisteredName = null;
        DialogResult = false;
    }
}
