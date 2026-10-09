namespace Oversee.Core.Activity;

/// <summary>
/// What a workstation was doing for the length of an interval.
/// </summary>
/// <remarks>
/// Deliberately mirrors the server's own kinds rather than reusing the enum
/// the API client generates. Two reasons: the state machine should not depend
/// on a generated type whose names a generator version could change, and the
/// agent needs to reason about these before anything is serialised. A test
/// asserts the two sets map one-to-one, so a schema change that adds or drops
/// a kind fails the build rather than producing intervals the server refuses.
///
/// The distinctions between the last four are the point. Idle, locked and
/// paused are all "not working", but they are different facts about a person's
/// day, and folding them together would hide which one happened.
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

    /// <summary>Monitoring paused by the user, within their allowance.</summary>
    Paused = 3,

    /// <summary>
    /// The agent was running but could not see the foreground — a UAC prompt
    /// or another secure desktop. Not the same as a gap, which means the agent
    /// was not running at all.
    /// </summary>
    Unknown = 4,
}
