namespace Oversee.Core.Activity;

/// <summary>Reads which window has focus.</summary>
public interface IForegroundWatcher
{
    /// <summary>
    /// The focused window, or null when it cannot be read.
    /// </summary>
    /// <remarks>
    /// Null rather than a sentinel, so a caller cannot mistake "could not
    /// look" for an application named nothing. A secure desktop — a UAC
    /// prompt, the Ctrl+Alt+Del screen — is the usual cause, and it produces an
    /// Unknown interval rather than a gap.
    /// </remarks>
    ForegroundWindow? Current();
}

/// <summary>Reads how long the machine has been untouched.</summary>
public interface IIdleDetector
{
    /// <summary>
    /// Time since the last keyboard or mouse input.
    /// </summary>
    /// <remarks>
    /// A duration, not a flag, and that distinction carries the whole weight of
    /// honest idle attribution. Polling every few seconds against a five-minute
    /// threshold means the agent learns "idle for five minutes and four
    /// seconds" only after it has already recorded five minutes of apparent
    /// work. Reporting the duration lets the builder go back and attribute that
    /// time correctly, which is the difference between "three hours coding" and
    /// three hours of an empty chair.
    /// </remarks>
    TimeSpan IdleFor();
}

/// <summary>Reads whether anybody can see the screen.</summary>
public interface ISessionWatcher
{
    SessionState Current();
}
