using System.Windows;
using Oversee.Core.Transparency;

namespace Oversee.Agent.Views;

/// <summary>What an enrolment attempt produced.</summary>
/// <param name="Succeeded">Whether the device is now enrolled.</param>
/// <param name="Code">The server's refusal code, if it refused.</param>
public sealed record EnrolmentOutcome(bool Succeeded, string? Code);

/// <summary>
/// Where somebody types the code their administrator gave them.
/// </summary>
/// <remarks>
/// Each refusal gets its own message, because the server gives each one its
/// own code so that this window can tell the person whether to retype the code
/// or go and ask for a new one. Collapsing them into "enrolment failed" would
/// throw that distinction away, and it is the only thing the person can act on.
///
/// The wording and the shape check live in <c>Oversee.Core.Transparency</c>
/// where they are tested; this file is the plumbing.
/// </remarks>
public partial class EnrollmentWindow : Window
{
    private readonly Func<string, string, CancellationToken, Task<EnrolmentOutcome>> _enrolAsync;

    /// <param name="defaultServerUrl">Prefilled, since it is the same for everyone.</param>
    /// <param name="enrolAsync">
    /// Performs the enrolment. A callback so this window knows nothing about
    /// HTTP and can be reasoned about on its own.
    /// </param>
    public EnrollmentWindow(
        string defaultServerUrl,
        Func<string, string, CancellationToken, Task<EnrolmentOutcome>> enrolAsync)
    {
        _enrolAsync = enrolAsync;
        InitializeComponent();

        Instructions.Text = EnrolmentMessages.Instructions;
        ServerText.Text = defaultServerUrl;
        CodeHint.Text =
            "The code uses digits and capital letters, but never I, L, O, 0 or 1 — so if it "
            + "looks like one of those, it is one of the others.";
    }

    /// <summary>Whether enrolment succeeded.</summary>
    public bool Enrolled { get; private set; }

    private void OnCodeChanged(object sender, RoutedEventArgs e)
    {
        // Checked as they type, locally, so an obviously short code gets an
        // instant answer instead of a request and a place in the server's
        // rate-limit counter.
        EnrolButton.IsEnabled =
            EnrolmentMessages.LooksWellFormed(CodeText.Text)
            && !string.IsNullOrWhiteSpace(ServerText.Text);
    }

    private async void OnEnrol(object sender, RoutedEventArgs e)
    {
        SetBusy(busy: true);
        ProblemPanel.Visibility = Visibility.Collapsed;

        try
        {
            var outcome = await _enrolAsync(
                    ServerText.Text.Trim(),
                    EnrolmentMessages.Normalise(CodeText.Text),
                    CancellationToken.None)
                .ConfigureAwait(true);

            if (outcome.Succeeded)
            {
                Enrolled = true;
                DialogResult = true;
                Close();
                return;
            }

            Refuse(outcome.Code);
        }
        catch (Exception exception)
        {
            // Treated as unreachable rather than shown raw. A stack trace in
            // front of somebody on their first day tells them nothing they can
            // act on.
            Refuse("unreachable");
            System.Diagnostics.Debug.WriteLine(exception);
        }
        finally
        {
            SetBusy(busy: false);
        }
    }

    private void Refuse(string? code)
    {
        var message = EnrolmentMessages.For(code);

        ProblemText.Text = message.Message;
        ProblemPanel.Visibility = Visibility.Visible;

        // A code that cannot work again is not left editable for somebody to
        // keep retyping. They need to go and ask, and the field inviting
        // another attempt would waste their time.
        CodeText.IsEnabled = message.CanRetry;
        if (message.CanRetry)
        {
            CodeText.SelectAll();
            CodeText.Focus();
        }
        else
        {
            EnrolButton.IsEnabled = false;
        }
    }

    private void SetBusy(bool busy)
    {
        EnrolButton.IsEnabled = !busy && EnrolmentMessages.LooksWellFormed(CodeText.Text);
        EnrolButton.Content = busy ? "Setting up…" : "Set up";
        CodeText.IsEnabled = !busy;
        ServerText.IsEnabled = !busy;
    }
}
