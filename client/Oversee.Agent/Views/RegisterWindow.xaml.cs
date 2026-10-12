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

        // Save is the only way out. Closing the window any other way — the
        // title bar's close button, Alt+F4 — is refused, because the agent
        // asks for a name once and a machine left unnamed has no second chance
        // from here.
        Closing += OnClosing;
    }

    private void OnFieldFocus(object sender, KeyboardFocusChangedEventArgs e) =>
        FieldShell.BorderBrush = new SolidColorBrush(System.Windows.Media.Color.FromRgb(0x35, 0xE6, 0xFF));

    private void OnFieldBlur(object sender, KeyboardFocusChangedEventArgs e) =>
        FieldShell.BorderBrush = new SolidColorBrush(System.Windows.Media.Color.FromRgb(0x23, 0x29, 0x43));

    /// <summary>
    /// The name that was given. Always set by the time the window closes,
    /// because Save is the only way to close it.
    /// </summary>
    public string RegisteredName { get; private set; } = string.Empty;

    private void OnSave(object sender, RoutedEventArgs e)
    {
        var name = NameBox.Text.Trim();
        if (name.Length == 0)
        {
            // Nothing to save. Keep the window open and draw the eye to the
            // field rather than letting an empty name through: naming the
            // machine is the one thing this window exists to do.
            FieldShell.BorderBrush =
                new SolidColorBrush(System.Windows.Media.Color.FromRgb(0xFF, 0x4F, 0xB2));
            NameBox.Focus();
            return;
        }

        RegisteredName = name;
        DialogResult = true;
    }

    private void OnClosing(object? sender, System.ComponentModel.CancelEventArgs e)
    {
        // Allow the close only once Save has set the result; otherwise hold the
        // window open so the machine cannot be left unnamed.
        if (DialogResult != true)
        {
            e.Cancel = true;
        }
    }
}
