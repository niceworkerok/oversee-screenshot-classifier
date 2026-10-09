namespace Oversee.Core.Capture;

/// <summary>
/// Where pixels come from.
/// </summary>
/// <remarks>
/// A seam, and the most important one in the agent. Everything above this
/// interface — the interval timer, the blank-frame check, the encoder, the
/// spool, the uploader — is tested headless against a fake implementation,
/// because a test that needed a real desktop session could not run in CI at
/// all. The two real implementations are Windows-only and are exercised by
/// hand on a machine with a screen.
///
/// Enumeration is separate from capture on purpose. The agent has to know how
/// many displays there are before it captures any of them, so it can send a
/// display_count with each image and a reviewer can tell "one monitor" from
/// "two monitors, one of which failed".
/// </remarks>
public interface IScreenSource
{
    /// <summary>
    /// A name for logs and for the frames this source produces, so a fleet
    /// that fell back to the legacy capture path is visible.
    /// </summary>
    string Name { get; }

    /// <summary>
    /// Whether this source can run on this machine right now.
    /// </summary>
    /// <remarks>
    /// Asked before use rather than discovered by catching an exception,
    /// because the modern capture API is absent on older Windows and
    /// unavailable in some session types, and "unsupported" is a normal
    /// condition that should select the fallback rather than log an error.
    /// </remarks>
    bool IsAvailable { get; }

    /// <summary>
    /// The displays attached right now, in a stable order.
    /// </summary>
    IReadOnlyList<DisplayInfo> EnumerateDisplays();

    /// <summary>
    /// Capture one display at its full physical resolution.
    /// </summary>
    /// <remarks>
    /// Full resolution, with no resizing: the encoder does that once, from the
    /// policy's long-edge limit. Resizing here would mean the agent threw away
    /// detail before anyone had decided how much to keep.
    /// </remarks>
    /// <exception cref="ScreenCaptureException">
    /// The display could not be captured. The caller records the moment as a
    /// failure rather than retrying forever, so the timeline can explain the
    /// hole.
    /// </exception>
    Task<CapturedFrame> CaptureAsync(DisplayInfo display, CancellationToken cancellationToken);
}

/// <summary>
/// A capture that could not be taken.
/// </summary>
/// <remarks>
/// Typed rather than a bare exception because the caller treats it as an
/// expected outcome: a display can disappear mid-capture when a monitor is
/// unplugged or a remote session is reconnected, and neither is a bug in the
/// agent.
/// </remarks>
public sealed class ScreenCaptureException : Exception
{
    public ScreenCaptureException(string message)
        : base(message)
    {
    }

    public ScreenCaptureException(string message, Exception inner)
        : base(message, inner)
    {
    }
}
