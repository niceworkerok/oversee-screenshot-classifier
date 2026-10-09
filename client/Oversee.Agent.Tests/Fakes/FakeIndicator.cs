using Oversee.Core.Transparency;

namespace Oversee.Agent.Tests.Fakes;

/// <summary>
/// A monitoring indicator a test can take away.
/// </summary>
/// <remarks>
/// The interesting mode is <see cref="FailToShow"/>. The agent is required to
/// stop rather than monitor without a visible indicator, and that cannot be
/// checked by reading the code — a real tray icon that fails to register is
/// hard to arrange on purpose, so the failure is injected here instead.
/// </remarks>
internal sealed class FakeIndicator : IMonitoringIndicator
{
    public bool IsVisible { get; private set; }

    public IndicatorState State { get; private set; } = IndicatorState.Hidden;

    /// <summary>Every state it has been asked to show, in order.</summary>
    public List<IndicatorState> Shown { get; } = [];

    /// <summary>Set to make Show throw, as a shell with no tray would.</summary>
    public bool FailToShow { get; set; }

    public void Show(IndicatorState state)
    {
        if (FailToShow)
        {
            throw new IndicatorUnavailableException(
                "the notification area refused to accept the icon");
        }

        Shown.Add(state);
        State = state;
        IsVisible = true;
    }

    public void Hide()
    {
        IsVisible = false;
        State = IndicatorState.Hidden;
    }

    /// <summary>
    /// Make the icon vanish without the agent being told, as a shell crash or
    /// an Explorer restart would.
    /// </summary>
    public void VanishSilently() => IsVisible = false;
}
