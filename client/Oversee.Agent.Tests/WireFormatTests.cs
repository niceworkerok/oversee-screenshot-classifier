using System.Net;
using System.Net.Http;
using System.Text.Json;
using Microsoft.Extensions.Logging.Abstractions;
using Oversee.Agent.Tests.Fakes;
using Oversee.Core.Capture;
using Oversee.Core.Hosting;
using Oversee.Core.Security;
using Oversee.Core.Spool;
using Oversee.Core.Upload;

namespace Oversee.Agent.Tests;

/// <summary>
/// What the agent actually puts on the wire.
/// </summary>
/// <remarks>
/// These tests exist because the first end-to-end enrolment was refused with a
/// 400 while every test above the HTTP layer passed. Both causes were in the
/// JSON: a display's scale factor left unset and written as 0, which the server
/// refuses because the valid range starts at 0.5, and an optional field written
/// as null where the server's schema says absent. Neither is visible from a
/// test that stops at an interface, and neither left anything in the server's
/// audit trail — the request never got past validation.
///
/// The response bodies below are the real shapes, so the client's own
/// deserialisation is exercised too.
/// </remarks>
public class WireFormatTests
{
    private static readonly DateTimeOffset NineAm = new(2026, 10, 9, 9, 0, 0, TimeSpan.Zero);

    private const string EnrolReply = """
        {
          "device_id": "0199c2f1-0000-7000-8000-000000000001",
          "device_status": "active",
          "access_token": "access",
          "access_expires_at": "2026-10-09T09:15:00Z",
          "refresh_token": "refresh",
          "refresh_expires_at": "2026-11-08T09:00:00Z",
          "policy": {
            "policy_version": 1,
            "disclosure_text": "This workstation is monitored.",
            "disclosure_sha256": "aaaa",
            "capture_interval_seconds": 60,
            "interval_jitter_pct": 10,
            "min_capture_gap_seconds": 20,
            "idle_threshold_seconds": 300,
            "keyframe_interval_seconds": 1800,
            "phash_dedup_distance": 6,
            "image_long_edge_px": 1920,
            "webp_quality": 70,
            "max_image_bytes": 2000000,
            "max_spool_mb": 500,
            "max_upload_kbps": 0,
            "defer_on_metered": true,
            "heartbeat_interval_seconds": 60,
            "policy_poll_interval_seconds": 300,
            "pause_max_minutes": 30,
            "pause_daily_budget_minutes": 60,
            "blocked_processes": ["keepass.exe"],
            "blocked_title_patterns": ["*password*"],
            "retention_days": 30
          }
        }
        """;

    private static (OverseeServer Server, CapturingHandler Handler) Build(string reply = EnrolReply)
    {
        var handler = new CapturingHandler(HttpStatusCode.OK, reply);
        var http = new HttpClient(handler);

        // Seeded, because every call but enrolment attaches a token. Enrolment
        // itself never consults the token manager — it is how a device gets
        // one.
        var credentials = new DeviceCredentials(
            Guid.NewGuid(),
            "access",
            NineAm.AddMinutes(15),
            "refresh",
            NineAm.AddDays(30),
            "https://oversee.example.com");

        var tokens = new TokenManager(
            new FakeCredentialStore(credentials),
            new FakeTokenRefresher(),
            new FakeClock(NineAm),
            NullLogger<TokenManager>.Instance);

        return (
            new OverseeServer(
                http, "https://oversee.example.com", tokens, NullLogger<OverseeServer>.Instance),
            handler);
    }

    private static JsonElement BodyOf(CapturingHandler handler) =>
        JsonDocument.Parse(handler.LastBody).RootElement;

    [Fact]
    public async Task Enrolment_sends_each_displays_scale_factor()
    {
        var (server, handler) = Build();

        // A laptop at 150% beside an external monitor at 100%: the routine case
        // this field exists for.
        await server.EnrolAsync(
            "CODE",
            MachineDescription.Of(new FakeScreenSource(
                FakeScreenSource.Laptop(0, primary: true),
                FakeScreenSource.External(1, primary: false))),
            CancellationToken.None);

        var displays = BodyOf(handler).GetProperty("display_topology");

        Assert.Equal(2, displays.GetArrayLength());

        foreach (var display in displays.EnumerateArray())
        {
            var scale = display.GetProperty("scale_factor").GetDouble();

            // The server's own range. Zero was what it used to send, and zero
            // is refused — which is how this was found, as a 400 on the first
            // real enrolment.
            Assert.InRange(scale, 0.5, 8.0);
        }
    }

    [Fact]
    public async Task Enrolment_leaves_out_what_it_has_nothing_to_say_about()
    {
        var (server, handler) = Build();

        await server.EnrolAsync(
            "CODE",
            MachineDescription.Of(new FakeScreenSource(FakeScreenSource.External())),
            CancellationToken.None);

        var body = BodyOf(handler);

        // The agent does not collect the Windows account SID. The server's
        // field is optional, and a Django CharField treats null and absent
        // differently — so writing null was a validation error for a field the
        // agent was entitled to skip entirely.
        Assert.False(
            body.TryGetProperty("os_user_sid", out var sid) && sid.ValueKind == JsonValueKind.Null,
            "an optional field the agent has nothing for was written as null");
    }

    [Fact]
    public async Task Enrolment_sends_what_the_server_needs_to_identify_the_machine()
    {
        var (server, handler) = Build();

        await server.EnrolAsync(
            "ABCDE23456FGHJK789MN",
            MachineDescription.Of(new FakeScreenSource(FakeScreenSource.External())),
            CancellationToken.None);

        var body = BodyOf(handler);

        Assert.Equal("ABCDE23456FGHJK789MN", body.GetProperty("enrollment_code").GetString());
        Assert.NotEmpty(body.GetProperty("hostname").GetString()!);
        Assert.NotEmpty(body.GetProperty("machine_fingerprint").GetString()!);

        // An IANA name, because the server validates it against the IANA
        // database and Windows works in its own names.
        var zone = body.GetProperty("device_timezone").GetString()!;
        Assert.True(zone == "UTC" || zone.Contains('/'), $"'{zone}' is not an IANA zone name.");

        // No device identifier: the device does not exist yet, and after this
        // the server takes it from the token and nothing else.
        Assert.False(body.TryGetProperty("device_id", out _));
    }

    [Fact]
    public async Task Enrolment_reads_the_servers_reply_into_a_usable_policy()
    {
        var (server, _) = Build();

        var result = await server.EnrolAsync(
            "CODE",
            MachineDescription.Of(new FakeScreenSource(FakeScreenSource.External())),
            CancellationToken.None);

        Assert.Equal("active", result.DeviceStatus);
        Assert.Equal(1, result.Policy.PolicyVersion);
        Assert.Equal(60, result.Policy.CaptureIntervalSeconds);
        Assert.Contains("keepass.exe", result.Policy.BlockedProcesses);
        Assert.Equal(NineAm.AddMinutes(15), result.AccessExpiresAt);
    }

    private static SpooledCapture Spooled(bool withImage) => new(
        GroupId: Guid.NewGuid(),
        DisplayIndex: 0,
        CapturedAt: NineAm,
        DeviceTimezone: "Europe/London",
        Reason: "interval",
        Suppressed: withImage ? null : "idle",
        DisplayCount: 1,
        IsForegroundDisplay: true,
        ForegroundProcess: withImage ? "devenv.exe" : string.Empty,
        ForegroundTitle: withImage ? "Program.cs" : string.Empty,
        FileName: withImage ? "capture.webp" : null,
        ByteSize: withImage ? 4 : 0,
        Sha256: withImage ? new string('b', 64) : null,
        State: SpoolState.Pending,
        Attempts: 0,
        LastError: null,
        NextAttemptAt: null,
        QueuedAt: NineAm);

    [Fact]
    public async Task A_screenshot_is_sent_as_a_file_and_not_as_text()
    {
        var (server, handler) = Build("""{"id":"x","created":true}""");
        var image = new byte[] { 0x52, 0x49, 0x46, 0x46 };

        await server.UploadCaptureAsync(Spooled(withImage: true), image, CancellationToken.None);

        var body = handler.LastBody;

        // The contract used to offer both multipart and form-urlencoded, and the
        // generator picked the one that cannot carry a file: the image went out
        // as the text of a .NET object. Captures piled up on the workstation and
        // nothing arrived. So this asserts the encoding, not just the fields.
        Assert.Contains("multipart/form-data", handler.ContentTypes[^1], StringComparison.Ordinal);
        Assert.Contains("filename=\"capture.webp\"", body, StringComparison.Ordinal);
        Assert.Contains("RIFF", body, StringComparison.Ordinal);
        Assert.Contains(new string('b', 64), body, StringComparison.Ordinal);
    }

    [Fact]
    public async Task A_suppressed_moment_is_sent_with_no_image_and_no_digest()
    {
        var (server, handler) = Build("""{"id":"x","created":true}""");

        await server.UploadCaptureAsync(Spooled(withImage: false), null, CancellationToken.None);

        var body = handler.LastBody;

        // The row the agent writes when a rule applied: idle, locked, or a
        // blocked application. The client used to refuse to send it, throwing
        // on the missing digest before any request was made — so the one kind
        // of capture that explains a hole in the timeline was the one kind that
        // never arrived.
        Assert.Contains("name=\"suppressed\"", body, StringComparison.Ordinal);
        Assert.Contains("idle", body, StringComparison.Ordinal);
        Assert.DoesNotContain("filename=", body, StringComparison.Ordinal);
        Assert.DoesNotContain("name=\"sha256\"", body, StringComparison.Ordinal);
    }

    [Fact]
    public async Task Consent_sends_the_digest_and_the_time_it_was_accepted()
    {
        var (server, handler) = Build("{}");

        await server.AcceptDisclosureAsync(new string('a', 64), NineAm, CancellationToken.None);

        var body = BodyOf(handler);

        Assert.Equal(new string('a', 64), body.GetProperty("disclosure_sha256").GetString());
        Assert.NotEmpty(body.GetProperty("acknowledged_at").GetString()!);

        // The digest rather than the text, so an administrator who edits the
        // notice later cannot be shown as holding an acceptance of the new
        // wording.
        Assert.False(body.TryGetProperty("disclosure_text", out _));
    }
}

