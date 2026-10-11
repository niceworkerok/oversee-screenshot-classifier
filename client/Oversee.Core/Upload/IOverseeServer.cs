using Oversee.Core.Activity;
using Oversee.Core.Capture;
using Oversee.Core.Policy;
using Oversee.Core.Spool;

namespace Oversee.Core.Upload;

/// <summary>What enrolment returned.</summary>
/// <param name="Token">
/// The one credential this device will use. Sent once by the server and never
/// retrievable again, so a machine that loses it must enrol afresh.
/// </param>
public sealed record EnrolmentResult(
    Guid DeviceId,
    string DeviceStatus,
    string Token,
    AgentPolicy Policy);

/// <summary>What a heartbeat returned.</summary>
/// <param name="Commands">
/// What the server wants done, most urgent first. Empty means carry on.
/// </param>
/// <param name="ClockOffset">
/// How far the workstation's clock is from the server's, as the server
/// measured it.
/// </param>
/// <param name="NextHeartbeat">How long to wait before checking in again.</param>
/// <param name="DroppedCapturesRecorded">
/// How many reported gaps are now on record, so the agent can stop offering
/// them.
/// </param>
public sealed record HeartbeatResult(
    IReadOnlyList<string> Commands,
    TimeSpan ClockOffset,
    TimeSpan NextHeartbeat,
    int DroppedCapturesRecorded);

/// <summary>
/// Everything the agent asks of the server.
/// </summary>
/// <remarks>
/// One interface over the generated client, for three reasons. The workers
/// should be testable without HTTP. Authentication and refusal handling belong
/// in one place rather than repeated at seven call sites. And the generated
/// client's shape is the generator's choice, not ours — wrapping it means a
/// regenerated client changes one file instead of every worker.
/// </remarks>
public interface IOverseeServer
{
    /// <summary>Enrol with the organisation key. The only unauthenticated call.</summary>
    Task<EnrolmentResult> EnrolAsync(
        string enrollmentKey,
        DeviceDescription device,
        CancellationToken cancellationToken);

    /// <summary>Record that the person accepted the notice.</summary>
    Task AcceptDisclosureAsync(
        string disclosureSha256,
        DateTimeOffset acknowledgedAt,
        CancellationToken cancellationToken);

    /// <summary>Send one display's screenshot, or one explained absence.</summary>
    Task UploadCaptureAsync(
        SpooledCapture capture,
        byte[]? image,
        CancellationToken cancellationToken);

    /// <summary>Replace the preview frame behind the live wall.</summary>
    Task SendLiveFrameAsync(
        EncodedImage frame,
        DateTimeOffset capturedAt,
        CancellationToken cancellationToken);

    /// <summary>
    /// Report observed intervals. Returns the ones the server accepted or
    /// already had, which are the ones the agent may stop sending.
    /// </summary>
    Task<IReadOnlyList<Guid>> ReportIntervalsAsync(
        IReadOnlyList<ObservedInterval> intervals,
        CancellationToken cancellationToken);

    /// <summary>Check in, and collect whatever the server says to do.</summary>
    Task<HeartbeatResult> SendHeartbeatAsync(
        int spoolDepth,
        long spoolBytes,
        IReadOnlyList<SpoolDrop> droppedCaptures,
        CancellationToken cancellationToken);
}

/// <summary>
/// What the agent tells the server about this machine at enrolment.
/// </summary>
/// <remarks>
/// Deliberately small. The hostname and the display layout are what a
/// supervisor needs to recognise a device in a list; the operating system and
/// agent version are what an administrator needs when something misbehaves.
/// Nothing here identifies the person beyond the account name they already
/// sign in with.
/// </remarks>
/// <param name="Hostname">The computer's name.</param>
/// <param name="MachineFingerprint">
/// Stable across reinstalls, so re-enrolling the same machine does not create
/// a second device and split its history.
/// </param>
/// <param name="OsVersion">For diagnostics.</param>
/// <param name="AgentVersion">For diagnostics, and for spotting a stale fleet.</param>
/// <param name="OsUsername">
/// The Windows account seen at enrolment. Not an Oversee user: the agent
/// cannot know who is actually at the keyboard.
/// </param>
/// <param name="RegisteredUsername">
/// What the person at the machine typed when the agent first ran. A claim
/// about who is sitting there, checked against nothing — which is why it is
/// kept apart from <paramref name="OsUsername"/> rather than replacing it.
/// </param>
/// <param name="DeviceTimezone">So a capture reads in the local time it was taken in.</param>
/// <param name="Displays">The monitors attached at enrolment.</param>
public sealed record DeviceDescription(
    string Hostname,
    string MachineFingerprint,
    string OsVersion,
    string AgentVersion,
    string OsUsername,
    string RegisteredUsername,
    string DeviceTimezone,
    IReadOnlyList<DisplayInfo> Displays);
