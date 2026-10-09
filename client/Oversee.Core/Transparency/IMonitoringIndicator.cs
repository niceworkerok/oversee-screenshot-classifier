namespace Oversee.Core.Transparency;

/// <summary>What the indicator is telling the person right now.</summary>
public enum IndicatorState
{
    /// <summary>Not yet shown.</summary>
    Hidden = 0,

    /// <summary>Enrolled but waiting for the notice to be acknowledged.</summary>
    AwaitingConsent = 1,

    /// <summary>Monitoring. The state the person must always be able to see.</summary>
    Recording = 2,

    /// <summary>Paused by the person, within their allowance.</summary>
    Paused = 3,

    /// <summary>
    /// Running but not capturing — no policy, no credentials, or the server
    /// withdrew the device. Shown rather than hidden, because an agent that
    /// looks switched off while it is running is the thing this product must
    /// never be.
    /// </summary>
    Stopped = 4,
}

/// <summary>
/// The visible sign that monitoring is happening.
/// </summary>
/// <remarks>
/// This is not a nicety and not a preference. The product's claim is that
/// monitoring is transparent, and an indicator the person cannot see makes
/// that claim false — so the agent refuses to capture without one and stops
/// rather than carry on invisibly (specs/constitution.md P1,
/// specs/plan.md §2.3).
///
/// A seam, because the real implementation is a tray icon and needs WPF, and
/// the gate below must be testable headless. The important consequence is that
/// <see cref="IsVisible"/> reports what is actually on screen rather than what
/// the agent intended: the gate asks before every capture, and a shell that
/// returned true while showing nothing would be defeating the only control the
/// monitored person has.
/// </remarks>
public interface IMonitoringIndicator
{
    /// <summary>Whether the person can see it at this moment.</summary>
    bool IsVisible { get; }

    /// <summary>What it is currently showing.</summary>
    IndicatorState State { get; }

    /// <summary>
    /// Put it on screen in the given state.
    /// </summary>
    /// <exception cref="IndicatorUnavailableException">
    /// It cannot be shown. Fatal: the agent stops.
    /// </exception>
    void Show(IndicatorState state);

    /// <summary>Take it down, when the agent is shutting down.</summary>
    void Hide();
}

/// <summary>
/// The indicator cannot be displayed, so the agent must not run.
/// </summary>
/// <remarks>
/// Deliberately fatal. The alternatives are to capture without a visible
/// indicator, which breaks the product's central promise, or to keep running
/// and retry quietly, which amounts to the same thing for however long it
/// takes. Stopping is the only option that leaves the person's situation
/// truthful.
/// </remarks>
public sealed class IndicatorUnavailableException : Exception
{
    public IndicatorUnavailableException(string message)
        : base(message)
    {
    }

    public IndicatorUnavailableException(string message, Exception inner)
        : base(message, inner)
    {
    }
}
