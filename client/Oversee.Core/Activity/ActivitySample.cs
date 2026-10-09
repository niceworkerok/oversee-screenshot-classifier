namespace Oversee.Core.Activity;

/// <summary>
/// One observation of what the machine is doing, at one instant.
/// </summary>
/// <remarks>
/// A sample is not an interval. Samples are cheap and frequent; intervals are
/// what gets reported, and <see cref="IntervalBuilder"/> turns a stream of
/// these into them. Keeping the two apart is what lets the builder be tested
/// against a scripted hour with none of the Win32 code running.
/// </remarks>
/// <param name="At">When the observation was made.</param>
/// <param name="Foreground">
/// The focused window, or null when it could not be read — a secure desktop,
/// or a moment with no foreground window at all.
/// </param>
/// <param name="IdleFor">
/// How long since the last keyboard or mouse input. A duration measured
/// backwards from <paramref name="At"/>, which is what makes retroactive
/// attribution both possible and necessary.
/// </param>
/// <param name="Session">Whether anyone can see the screen.</param>
/// <param name="Paused">Whether the user has paused monitoring.</param>
public sealed record ActivitySample(
    DateTimeOffset At,
    ForegroundWindow? Foreground,
    TimeSpan IdleFor,
    SessionState Session,
    bool Paused = false);
