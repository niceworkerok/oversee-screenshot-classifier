using Oversee.Core.Activity;
using Oversee.Core.Capture;
using Oversee.Core.Policy;
using Oversee.Core.Spool;
using Oversee.Core.Upload;

namespace Oversee.Agent.Tests.Fakes;

/// <summary>
/// A server the test controls, including the ways it can refuse.
/// </summary>
/// <remarks>
/// Records what it received rather than just counting, because the properties
/// worth asserting are about content: that nothing was lost across an outage,
/// that a blocked application arrived as a suppressed row with no image, that
/// a retried capture did not arrive twice.
/// </remarks>
internal sealed class FakeOverseeServer : IOverseeServer
{
    /// <summary>Captures the server accepted, in arrival order.</summary>
    public List<(SpooledCapture Capture, byte[]? Image)> Captures { get; } = [];

    public List<ObservedInterval> Intervals { get; } = [];

    public List<SpoolDrop> DropsReported { get; } = [];

    public int Heartbeats { get; private set; }

    public int LiveFramesReceived { get; private set; }

    /// <summary>Set to make every call fail, as an unreachable server does.</summary>
    public ServerRefusedException? Refusal { get; set; }

    /// <summary>Commands the next heartbeat returns.</summary>
    public List<string> Commands { get; } = [];

    /// <summary>Codes the server refuses specific captures with, by group id.</summary>
    public Dictionary<Guid, ServerRefusedException> PerCaptureRefusals { get; } = [];

    public static ServerRefusedException Unreachable => new(
        "the server could not be reached", "unreachable", null, RefusalResponse.Retry);

    /// <summary>What enrolment returns when it succeeds.</summary>
    public EnrolmentResult? EnrolmentReply { get; set; }

    /// <summary>Set to make enrolment be refused.</summary>
    public ServerRefusedException? EnrolmentRefusal { get; set; }

    /// <summary>What the agent said about this machine, if it enrolled.</summary>
    public DeviceDescription? MachineDescribed { get; private set; }

    /// <summary>The code the agent offered.</summary>
    public string? CodeOffered { get; private set; }

    /// <summary>Acknowledgements the server recorded, by digest.</summary>
    public List<(string Sha256, DateTimeOffset At)> Consents { get; } = [];

    public Task<EnrolmentResult> EnrolAsync(
        string enrollmentCode,
        DeviceDescription device,
        CancellationToken cancellationToken)
    {
        CodeOffered = enrollmentCode;
        MachineDescribed = device;

        if (EnrolmentRefusal is not null)
        {
            throw EnrolmentRefusal;
        }

        return Task.FromResult(
            EnrolmentReply
            ?? throw new InvalidOperationException(
                "This test did not say what enrolment should return."));
    }

    public Task AcceptDisclosureAsync(
        string disclosureSha256,
        DateTimeOffset acknowledgedAt,
        CancellationToken cancellationToken)
    {
        if (Refusal is not null)
        {
            throw Refusal;
        }

        Consents.Add((disclosureSha256, acknowledgedAt));
        return Task.CompletedTask;
    }

    public Task UploadCaptureAsync(
        SpooledCapture capture,
        byte[]? image,
        CancellationToken cancellationToken)
    {
        if (Refusal is not null)
        {
            throw Refusal;
        }

        if (PerCaptureRefusals.TryGetValue(capture.GroupId, out var refusal))
        {
            throw refusal;
        }

        Captures.Add((capture, image));
        return Task.CompletedTask;
    }

    public Task SendLiveFrameAsync(
        EncodedImage frame,
        DateTimeOffset capturedAt,
        CancellationToken cancellationToken)
    {
        if (Refusal is not null)
        {
            throw Refusal;
        }

        LiveFramesReceived++;
        return Task.CompletedTask;
    }

    public Task<IReadOnlyList<Guid>> ReportIntervalsAsync(
        IReadOnlyList<ObservedInterval> intervals,
        CancellationToken cancellationToken)
    {
        if (Refusal is not null)
        {
            throw Refusal;
        }

        Intervals.AddRange(intervals);
        return Task.FromResult<IReadOnlyList<Guid>>(
            [.. intervals.Select(interval => interval.ClientIntervalId)]);
    }

    public Task<HeartbeatResult> SendHeartbeatAsync(
        int spoolDepth,
        long spoolBytes,
        DateTimeOffset? pausedUntil,
        IReadOnlyList<SpoolDrop> droppedCaptures,
        CancellationToken cancellationToken)
    {
        if (Refusal is not null)
        {
            throw Refusal;
        }

        Heartbeats++;
        DropsReported.AddRange(droppedCaptures);

        return Task.FromResult(new HeartbeatResult(
            [.. Commands],
            TimeSpan.Zero,
            TimeSpan.FromSeconds(60),
            droppedCaptures.Count));
    }
}
