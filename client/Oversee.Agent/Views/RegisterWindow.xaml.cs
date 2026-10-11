using System.Windows;
using System.Windows.Input;
using System.Windows.Media;

namespace Oversee.Agent.Views;

/// <summary>
/// Asks the person at the machine for their name, and lets them change it.
/// </summary>
/// <remarks>
/// Offered once, when the machine joins. The name is write-once as of
/// 2026-10-11, so this is the only time the person at the keyboard is asked;
/// afterwards only an administrator can change it.
///
/// Dismissible on purpose: the agent should start and keep working whether or
/// not anybody answers, and a name nobody wanted to give is not worth
/// blocking monitoring over. An unanswered machine shows "not given" on the
/// review pages, which is at least honest.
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

        Loaded += (_, _) =>
        {
            // The title bar follows the window, or the dark panel sits under
            // a white strip and the whole thing looks half-finished.
            WindowChrome.UseDarkTitleBar(this);
            NameBox.Focus();
        };
    }

    private void OnFieldFocus(object sender, KeyboardFocusChangedEventArgs e) =>
        FieldShell.BorderBrush = new SolidColorBrush(System.Windows.Media.Color.FromRgb(0x35, 0xE6, 0xFF));

    private void OnFieldBlur(object sender, KeyboardFocusChangedEventArgs e) =>
        FieldShell.BorderBrush = new SolidColorBrush(System.Windows.Media.Color.FromRgb(0x23, 0x29, 0x43));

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
