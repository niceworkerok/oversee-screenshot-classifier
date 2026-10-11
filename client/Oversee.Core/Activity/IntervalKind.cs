namespace Oversee.Core.Activity;

/// <summary>
/// What a workstation was doing for the length of an interval.
/// </summary>
/// <remarks>
/// Mirrors the kinds the server stores, by name. The numbers are not
/// contiguous because pausing was removed and renumbering would silently
/// change the meaning of anything already written down.
///
/// The distinctions are the point. Idle, locked and unobservable are all "not
/// working", but they are different facts about a person's day, and folding
/// them together would hide which one happened.
/// </remarks>
public enum IntervalKind
{
    /// <summary>An application held the foreground and input was recent.</summary>
    Foreground = 0,

    /// <summary>At the machine but not touching it.</summary>
    Idle = 1,

    /// <summary>
    /// Session locked, or a remote session disconnected. Both mean the person
    /// is not there, and both produce an interval rather than a gap: a hole in
    /// the timeline cannot be told from a broken agent.
    /// </summary>
    Locked = 2,

    /// <summary>
    /// The agent was running but could not see the foreground — a UAC prompt
    /// or another secure desktop. Not the same as a gap, which means the agent
    /// was not running at all.
    /// </summary>
    Unknown = 4,
}
