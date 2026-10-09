namespace Oversee.Core.Activity;

/// <summary>Whether anybody can see the screen.</summary>
public enum SessionState
{
    /// <summary>Signed in and unlocked. The only state worth capturing in.</summary>
    Active = 0,

    /// <summary>Locked. Nothing on screen but the lock screen.</summary>
    Locked = 1,

    /// <summary>
    /// A remote session the user disconnected from. The desktop still exists
    /// and still has windows, but nobody is looking at it.
    /// </summary>
    Disconnected = 2,
}
