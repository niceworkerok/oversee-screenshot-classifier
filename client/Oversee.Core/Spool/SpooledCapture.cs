using Oversee.Core.Activity;

namespace Oversee.Core.Spool;

/// <summary>How far through its life a spooled item is.</summary>
public enum SpoolState
{
    /// <summary>Waiting to be sent.</summary>
    Pending = 0,

    /// <summary>
    /// The server accepted it. Kept briefly rather than deleted at once so a
    /// crash between the response and the delete does not resend; the sweeper
    /// removes these.
    /// </summary>
    Sent = 1,

    /// <summary>
    /// The server refused it in a way retrying cannot fix — a digest mismatch
    /// that persists, an image it will not accept. Kept with the error so the
    /// reason survives, rather than deleted and forgotten.
    /// </summary>
    Abandoned = 2,
}

/// <summary>
/// One capture waiting on the workstation.
/// </summary>
/// <remarks>
/// One row per display, sharing a group identifier, which is the shape the
/// upload endpoint expects: a two-monitor moment is one group and two
/// requests.
/// </remarks>
/// <param name="GroupId">
/// The capture instant, chosen by the agent so a retry converges on one row at
/// the server instead of creating a second.
/// </param>
/// <param name="DisplayIndex">Which display within that instant.</param>
/// <param name="CapturedAt">When the agent took it, in UTC.</param>
/// <param name="DeviceTimezone">
/// The workstation's zone at capture time, stored because a laptop that
/// travels changes zone and a capture must still read in the local time it was
/// taken in.
/// </param>
/// <param name="Reason">Why the capture happened.</param>
/// <param name="Suppressed">
/// Set when the moment was deliberately not captured, in which case there is
/// no image.
/// </param>
/// <param name="DisplayCount">How many displays the moment covered.</param>
/// <param name="IsForegroundDisplay">Whether the focused window was here.</param>
/// <param name="ForegroundProcess">The focused application.</param>
/// <param name="ForegroundTitle">Its window caption.</param>
/// <param name="FileName">
/// The image file's name inside the spool directory, or null for a suppressed
/// capture. A name rather than a path, so moving the spool directory does not
/// orphan every row.
/// </param>
/// <param name="ByteSize">Size of the image on disk.</param>
/// <param name="Sha256">Digest the server verifies the bytes against.</param>
/// <param name="State">Where this is in its life.</param>
/// <param name="Attempts">How many times sending has been tried.</param>
/// <param name="LastError">What went wrong last time, if anything.</param>
/// <param name="NextAttemptAt">
/// Not before this time. How backoff is expressed, so a failing server is not
/// hammered and the retry survives a restart.
/// </param>
/// <param name="QueuedAt">When it entered the spool.</param>
public sealed record SpooledCapture(
    Guid GroupId,
    int DisplayIndex,
    DateTimeOffset CapturedAt,
    string DeviceTimezone,
    string Reason,
    string? Suppressed,
    int DisplayCount,
    bool IsForegroundDisplay,
    string ForegroundProcess,
    string ForegroundTitle,
    string? FileName,
    long ByteSize,
    string? Sha256,
    SpoolState State,
    int Attempts,
    string? LastError,
    DateTimeOffset? NextAttemptAt,
    DateTimeOffset QueuedAt)
{
    /// <summary>Whether this moment carries an image at all.</summary>
    public bool HasImage => FileName is not null;

    public override string ToString() =>
        $"{GroupId:N}/{DisplayIndex} {Reason}{(Suppressed is null ? "" : $" ({Suppressed})")} "
        + $"{State} attempts={Attempts}";
}

/// <summary>
/// One activity interval waiting on the workstation.
/// </summary>
/// <remarks>
/// Spooled for the same reason captures are: a day's intervals have to sum to
/// elapsed time, and an interval lost to a network failure leaves a gap that
/// cannot be reconstructed afterwards.
/// </remarks>
public sealed record SpooledInterval(
    ObservedInterval Interval,
    SpoolState State,
    int Attempts,
    DateTimeOffset? NextAttemptAt);

/// <summary>
/// A record that captures were destroyed to stay inside the size cap.
/// </summary>
/// <remarks>
/// The spool is allowed to drop data — a workstation offline for a week cannot
/// keep everything — but it is not allowed to do so silently. A gap a reviewer
/// cannot explain is indistinguishable from a broken agent or from somebody
/// who did no work (specs/constitution.md P3), so every drop leaves a record
/// of how much went and which stretch of time it covered.
/// </remarks>
/// <param name="DroppedAt">When the drop happened.</param>
/// <param name="Reason">Why. Currently always the size cap.</param>
/// <param name="CaptureCount">How many images were destroyed.</param>
/// <param name="BytesFreed">How much space that recovered.</param>
/// <param name="EarliestCapturedAt">Start of the stretch now missing.</param>
/// <param name="LatestCapturedAt">End of it.</param>
public sealed record SpoolDrop(
    DateTimeOffset DroppedAt,
    string Reason,
    int CaptureCount,
    long BytesFreed,
    DateTimeOffset EarliestCapturedAt,
    DateTimeOffset LatestCapturedAt)
{
    /// <summary>The size cap was reached.</summary>
    public const string QuotaExceeded = "quota_exceeded";

    public TimeSpan Window => LatestCapturedAt - EarliestCapturedAt;
}
