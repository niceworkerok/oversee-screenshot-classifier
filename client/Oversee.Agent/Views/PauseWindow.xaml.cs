using System.Globalization;
using System.Windows;
using Oversee.Core.Transparency;

namespace Oversee.Agent.Views;

/// <summary>
/// Asks how long to pause, and says what it will cost.
/// </summary>
/// <remarks>
/// The choices offered come from the policy rather than being a fixed list, so
/// an administrator who allows fifteen minutes a day never sees this dialog
/// offer an hour. Nothing is presented that would be refused.
/// </remarks>
public partial class PauseWindow : Window
{
    private readonly PauseController _pauses;

    public PauseWindow(PauseController pauses)
    {
        ArgumentNullException.ThrowIfNull(pauses);

        _pauses = pauses;
        InitializeComponent();

        var remaining = pauses.RemainingBudget();
        Allowance.Text = Describe(remaining, pauses.MaximumSinglePause());

        foreach (var choice in Choices(remaining, pauses.MaximumSinglePause()))
        {
            DurationChoice.Items.Add(new DurationOption(choice));
        }

        if (DurationChoice.Items.Count == 0)
        {
            // Nothing can be offered, so nothing is. Better than a dialog with
            // an empty list and a button that always refuses.
            PauseButton.IsEnabled = false;
            DurationChoice.IsEnabled = false;
            ReasonText.IsEnabled = false;
        }
        else
        {
            DurationChoice.SelectedIndex = 0;
        }
    }

    /// <summary>The decision, once the window closes.</summary>
    public PauseDecision? Decision { get; private set; }

    /// <summary>
    /// The durations worth offering: the usual steps, capped by what is
    /// actually available.
    /// </summary>
    /// <remarks>
    /// Offering a duration the controller would shorten is a small dishonesty
    /// — the person picks thirty minutes, gets ten, and learns that the dialog
    /// does not mean what it says. So the list stops at the limit.
    /// </remarks>
    internal static IReadOnlyList<TimeSpan> Choices(TimeSpan remaining, TimeSpan maximumSingle)
    {
        var ceiling = remaining < maximumSingle ? remaining : maximumSingle;

        var steps = new[] { 5, 10, 15, 30, 45, 60 }
            .Select(minutes => TimeSpan.FromMinutes(minutes))
            .Where(step => step <= ceiling)
            .ToList();

        // If the ceiling falls between steps, offer it exactly rather than
        // rounding it away: four minutes left should be offerable as four.
        if (ceiling > TimeSpan.Zero && (steps.Count == 0 || steps[^1] < ceiling))
        {
            steps.Add(ceiling);
        }

        return steps;
    }

    private static string Describe(TimeSpan remaining, TimeSpan maximumSingle)
    {
        if (remaining <= TimeSpan.Zero)
        {
            return "You have used all of today's pause allowance. It resets tomorrow.";
        }

        return string.Create(
            CultureInfo.CurrentCulture,
            $"You have {remaining.TotalMinutes:0} minutes of pause left today, and may pause "
            + $"for up to {maximumSingle.TotalMinutes:0} minutes at a time.");
    }

    private void OnPause(object sender, RoutedEventArgs e)
    {
        if (DurationChoice.SelectedItem is not DurationOption option)
        {
            return;
        }

        var decision = _pauses.Request(option.Duration, ReasonText.Text.Trim());
        if (!decision.Granted)
        {
            // Shown rather than closed. A refusal the person cannot read is a
            // refusal they will assume is a bug.
            Status.Text = decision.Reason;
            Status.Visibility = Visibility.Visible;
            return;
        }

        Decision = decision;
        DialogResult = true;
        Close();
    }

    /// <summary>A duration as the list shows it.</summary>
    private sealed record DurationOption(TimeSpan Duration)
    {
        public override string ToString() => string.Create(
            CultureInfo.CurrentCulture,
            $"{Duration.TotalMinutes:0} minutes");
    }
}
