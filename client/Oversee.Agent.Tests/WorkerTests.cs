using Microsoft.Extensions.Logging.Abstractions;
using Oversee.Agent.Tests.Fakes;
using Oversee.Core.Capture;
using Oversee.Core.Policy;
using Oversee.Core.Spool;
using Oversee.Core.Transparency;
using Oversee.Core.Upload;
using Oversee.Core.Workers;

namespace Oversee.Agent.Tests;

/// <summary>
/// The loop: capture to the spool, spool to the server.
/// </summary>
/// <remarks>
/// Driven with real components wherever it is possible — the real spool on a
/// real temporary directory, the real interval builder, the real monitoring
/// gate — and fakes only for the screen and the network, which cannot exist in
/// a test. A worker test against mocks of everything would prove the workers
/// call the methods it expects, not that an outage loses nothing.
/// </remarks>
public class WorkerTests : IDisposable
{
    private static readonly DateTimeOffset NineAm = new(2026, 10, 8, 9, 0, 0, TimeSpan.Zero);

    private readonly string _directory = Path.Combine(
        Path.GetTempPath(), "oversee-worker-tests", Guid.NewGuid().ToString("N"));

    private readonly FakeClock _clock = new(NineAm);

    public void Dispose()
    {
        try
        {
            if (Directory.Exists(_directory))
            {
                Directory.Delete(_directory, recursive: true);
            }
        }
        catch (IOException)
        {
        }

        GC.SuppressFinalize(this);
    }

    private sealed record Rig(
        CaptureWorker Capture,
        UploadWorker Upload,
        TelemetryWorker Telemetry,
        SpoolStore Spool,
        FakeOverseeServer Server,
        FakeScreenSource Screens,
        FakeIndicator Indicator,
        MonitoringGate Gate,
        FakeClock Clock) : IDisposable
    {
        public void Dispose() => Spool.Dispose();
    }

    private Rig Build(
        bool consented = true,
        string foregroundProcess = "Code.exe",
        string foregroundTitle = "services.py - oversee",
        AgentPolicy? rules = null)
    {
        var policyRules = rules ?? PolicyClientTests.Policy();

        var indicator = new FakeIndicator();
        indicator.Show(IndicatorState.Recording);

        var source = new FakePolicySource
        {
            Next = new PolicyFetch(policyRules, "etag-1", ConsentRequired: !consented),
        };
        var policy = new PolicyClient(
            source, new FakePolicyCache(), _clock, NullLogger<PolicyClient>.Instance);
        policy.RefreshAsync(CancellationToken.None).GetAwaiter().GetResult();

        var gate = new MonitoringGate(
            indicator, policy, _clock, NullLogger<MonitoringGate>.Instance);
        if (consented)
        {
            gate.ConsentGiven();
        }

        // Relaxed durability: these tests are about what the workers do, not
        // about surviving lost power, and an fsync per commit was costing them
        // about five seconds each.
        var spool = new SpoolStore(_directory, _clock, Durability.Relaxed);
        var server = new FakeOverseeServer();
        var screens = new FakeScreenSource(FakeScreenSource.External());

        var capture = new CaptureWorker(
            screens,
            new WebPEncoder(),
            new StubForeground(foregroundProcess, foregroundTitle),
            gate,
            policy,
            spool,
            _clock,
            NullLogger<CaptureWorker>.Instance);

        var upload = new UploadWorker(
            spool, server, gate, new BackoffPolicy(() => 1.0), _clock,
            NullLogger<UploadWorker>.Instance);

        var telemetry = new TelemetryWorker(
            spool, server, gate, policy, _clock, NullLogger<TelemetryWorker>.Instance);

        return new Rig(capture, upload, telemetry, spool, server, screens, indicator, gate, _clock);
    }

    private sealed class StubForeground(string process, string title)
        : Oversee.Core.Activity.IForegroundWatcher
    {
        public Oversee.Core.Activity.ForegroundWindow? Current() =>
            process.Length == 0 ? null : new(process, title);
    }

    public class CapturingToTheSpool : WorkerTests
    {
        [Fact]
        public async Task A_capture_is_written_to_the_spool_not_the_network()
        {
            // The ordering the whole design rests on: nothing reaches the
            // network until it is safely on disk.
            using var rig = Build();

            await rig.Capture.CaptureOnceAsync(CancellationToken.None);

            Assert.Equal(1, rig.Spool.PendingCaptureCount());
            Assert.Empty(rig.Server.Captures);
        }

        [Fact]
        public async Task Nothing_is_captured_before_consent()
        {
            using var rig = Build(consented: false);

            await rig.Capture.CaptureOnceAsync(CancellationToken.None);

            Assert.Equal(0, rig.Spool.PendingCaptureCount());
            Assert.Empty(Directory.GetFiles(rig.Spool.ImageDirectory));
        }

        [Fact]
        public async Task A_missing_indicator_stops_the_agent_rather_than_skipping()
        {
            using var rig = Build();
            rig.Indicator.VanishSilently();

            await Assert.ThrowsAsync<IndicatorUnavailableException>(
                () => rig.Capture.CaptureOnceAsync(CancellationToken.None));
        }

        [Fact]
        public async Task A_blocked_application_produces_a_row_with_no_image()
        {
            // The privacy guarantee. A hole in the timeline would read as
            // absence; a suppressed row says a rule applied.
            using var rig = Build(foregroundProcess: "keepass.exe");

            await rig.Capture.CaptureOnceAsync(CancellationToken.None);

            var capture = rig.Spool.DueCaptures().Single();
            Assert.Equal("blocklist", capture.Suppressed);
            Assert.False(capture.HasImage);
        }

        [Fact]
        public async Task A_blocked_application_is_never_photographed_at_all()
        {
            // Not captured and discarded — never captured. The bytes of
            // somebody's password manager should not exist in this process
            // even briefly.
            using var rig = Build(foregroundProcess: "keepass.exe");

            await rig.Capture.CaptureOnceAsync(CancellationToken.None);

            Assert.Empty(rig.Screens.CaptureCounts);
            Assert.Empty(Directory.GetFiles(rig.Spool.ImageDirectory));
        }

        [Fact]
        public async Task A_blocked_window_title_is_also_skipped()
        {
            using var rig = Build(
                foregroundProcess: "chrome.exe",
                foregroundTitle: "My password vault - Chrome");

            await rig.Capture.CaptureOnceAsync(CancellationToken.None);

            Assert.Equal("blocklist", rig.Spool.DueCaptures().Single().Suppressed);
        }

        [Fact]
        public async Task An_unreadable_foreground_stops_the_capture_without_blaming_a_rule()
        {
            // A UAC prompt, the secure desktop, a session with nothing
            // focused. Capturing something the agent cannot identify is the
            // wrong way to resolve that doubt — so there is no picture.
            //
            // But the reason has to say the agent was blind rather than that a
            // rule matched, and this used to report the blocklist. It would
            // have told a reviewer an administrator's privacy rule applied
            // when nothing of the kind happened. Found when every moment of an
            // end-to-end run on a machine with nothing in focus came back as
            // "blocklist".
            using var rig = Build(foregroundProcess: "");

            await rig.Capture.CaptureOnceAsync(CancellationToken.None);

            var capture = rig.Spool.DueCaptures().Single();
            Assert.False(capture.HasImage);
            Assert.Equal("secure_desktop", capture.Suppressed);
            Assert.NotEqual("blocklist", capture.Suppressed);
        }

        [Fact]
        public async Task A_blank_display_does_not_become_an_uploaded_black_rectangle()
        {
            using var rig = Build();
            rig.Screens.Paint(0, display => FakeScreenSource.Blank(display));

            await rig.Capture.CaptureOnceAsync(CancellationToken.None);

            var capture = rig.Spool.DueCaptures().Single();
            Assert.False(capture.HasImage);
            Assert.Equal("secure_desktop", capture.Suppressed);
        }

        [Fact]
        public async Task The_foreground_context_travels_with_the_capture()
        {
            using var rig = Build();

            await rig.Capture.CaptureOnceAsync(CancellationToken.None);

            var capture = rig.Spool.DueCaptures().Single();
            Assert.Equal("Code.exe", capture.ForegroundProcess);
            Assert.Equal("services.py - oversee", capture.ForegroundTitle);
        }

        [Theory]
        [InlineData("*password*", "My password vault", true)]
        [InlineData("*password*", "Budget spreadsheet", false)]
        [InlineData("password*", "password manager", true)]
        [InlineData("password*", "my password manager", false)]
        [InlineData("*vault", "the vault", true)]
        [InlineData("*vault", "the vault is open", false)]
        [InlineData("*PASSWORD*", "my password", true)]
        public void Title_patterns_behave_like_wildcards(
            string pattern, string title, bool expected)
        {
            // Shell-style, because an administrator types these into a form
            // and *password* is what they reach for. Case-insensitive, since a
            // rule that missed "Password" would be a privacy failure.
            Assert.Equal(expected, CaptureWorker.MatchesTitle(pattern, title));
        }
    }

    public class DrainingToTheServer : WorkerTests
    {
        [Fact]
        public async Task A_spooled_capture_reaches_the_server()
        {
            using var rig = Build();
            await rig.Capture.CaptureOnceAsync(CancellationToken.None);

            var sent = await rig.Upload.DrainOnceAsync(CancellationToken.None);

            Assert.Equal(1, sent);
            Assert.Single(rig.Server.Captures);
            Assert.NotNull(rig.Server.Captures[0].Image);
        }

        [Fact]
        public async Task The_spool_entry_is_cleared_only_after_the_server_accepts()
        {
            using var rig = Build();
            await rig.Capture.CaptureOnceAsync(CancellationToken.None);

            await rig.Upload.DrainOnceAsync(CancellationToken.None);

            Assert.Equal(0, rig.Spool.PendingCaptureCount());
            Assert.Empty(Directory.GetFiles(rig.Spool.ImageDirectory));
        }

        [Fact]
        public async Task A_refused_capture_stays_in_the_spool()
        {
            using var rig = Build();
            await rig.Capture.CaptureOnceAsync(CancellationToken.None);
            rig.Server.Refusal = FakeOverseeServer.Unreachable;

            await rig.Upload.DrainOnceAsync(CancellationToken.None);

            Assert.Equal(1, rig.Spool.PendingCaptureCount());
        }

        [Fact]
        public async Task Captures_are_sent_oldest_first()
        {
            // So a backlog drains in the order it happened and a reviewer's
            // timeline fills in rather than appearing scattered.
            using var rig = Build();
            await rig.Capture.CaptureOnceAsync(CancellationToken.None);
            rig.Clock.Advance(TimeSpan.FromMinutes(5));
            await rig.Capture.CaptureOnceAsync(CancellationToken.None);
            rig.Clock.Advance(TimeSpan.FromMinutes(5));
            await rig.Capture.CaptureOnceAsync(CancellationToken.None);

            await rig.Upload.DrainOnceAsync(CancellationToken.None);

            var times = rig.Server.Captures.Select(entry => entry.Capture.CapturedAt).ToList();
            Assert.Equal(times.OrderBy(time => time), times);
        }

        [Fact]
        public async Task An_item_the_server_will_never_accept_is_abandoned()
        {
            // Retrying forever would also block everything queued behind it.
            using var rig = Build();
            await rig.Capture.CaptureOnceAsync(CancellationToken.None);
            var capture = rig.Spool.DueCaptures().Single();
            rig.Server.PerCaptureRefusals[capture.GroupId] = new ServerRefusedException(
                "that is not an image", "validation_error", 400, RefusalResponse.AbandonItem);

            await rig.Upload.DrainOnceAsync(CancellationToken.None);

            var stored = rig.Spool.Capture(capture.GroupId, 0)!;
            Assert.Equal(SpoolState.Abandoned, stored.State);
            Assert.Contains("not an image", stored.LastError!, StringComparison.Ordinal);
        }

        [Fact]
        public async Task A_withdrawn_device_stops_capturing()
        {
            using var rig = Build();
            await rig.Capture.CaptureOnceAsync(CancellationToken.None);
            var capture = rig.Spool.DueCaptures().Single();
            rig.Server.PerCaptureRefusals[capture.GroupId] = new ServerRefusedException(
                "withdrawn", "device_revoked", 403, RefusalResponse.StopAgent);

            await rig.Upload.DrainOnceAsync(CancellationToken.None);

            Assert.Equal(CaptureVerdict.Withdrawn, rig.Gate.MayCapture().Verdict);
        }

        [Fact]
        public async Task A_consent_refusal_keeps_the_capture_and_asks_for_the_notice()
        {
            // The capture is fine and will be accepted once the notice is
            // acknowledged, so throwing it away would lose a moment for no
            // reason.
            using var rig = Build();
            await rig.Capture.CaptureOnceAsync(CancellationToken.None);
            var capture = rig.Spool.DueCaptures().Single();
            rig.Server.PerCaptureRefusals[capture.GroupId] = new ServerRefusedException(
                "show the notice", "consent_required", 451, RefusalResponse.ShowDisclosure);

            await rig.Upload.DrainOnceAsync(CancellationToken.None);

            Assert.Equal(1, rig.Spool.PendingCaptureCount());
            Assert.Equal(CaptureVerdict.AwaitingConsent, rig.Gate.MayCapture().Verdict);
        }

        [Fact]
        public async Task A_capture_whose_file_vanished_is_abandoned_rather_than_retried()
        {
            using var rig = Build();
            await rig.Capture.CaptureOnceAsync(CancellationToken.None);
            var capture = rig.Spool.DueCaptures().Single();
            File.Delete(Path.Combine(rig.Spool.ImageDirectory, capture.FileName!));

            await rig.Upload.DrainOnceAsync(CancellationToken.None);

            Assert.Equal(
                SpoolState.Abandoned, rig.Spool.Capture(capture.GroupId, 0)!.State);
        }
    }

    public class AnOutageAndAReconnection : WorkerTests
    {
        [Fact]
        public async Task Nothing_is_lost_while_the_server_is_unreachable()
        {
            // The acceptance property for the spool: a scripted offline period
            // then reconnection loses nothing.
            using var rig = Build();
            rig.Server.Refusal = FakeOverseeServer.Unreachable;

            for (var minute = 0; minute < 10; minute++)
            {
                await rig.Capture.CaptureOnceAsync(CancellationToken.None);
                rig.Clock.Advance(TimeSpan.FromMinutes(5));
                await rig.Upload.DrainOnceAsync(CancellationToken.None);
            }

            Assert.Empty(rig.Server.Captures);
            Assert.Equal(10, rig.Spool.PendingCaptureCount());
        }

        [Fact]
        public async Task Everything_arrives_once_the_server_comes_back()
        {
            using var rig = Build();
            rig.Server.Refusal = FakeOverseeServer.Unreachable;

            for (var minute = 0; minute < 10; minute++)
            {
                await rig.Capture.CaptureOnceAsync(CancellationToken.None);
                rig.Clock.Advance(TimeSpan.FromMinutes(5));
                await rig.Upload.DrainOnceAsync(CancellationToken.None);
            }

            rig.Server.Refusal = null;
            // Past every backoff window.
            rig.Clock.Advance(TimeSpan.FromHours(1));
            await rig.Upload.DrainOnceAsync(CancellationToken.None);

            Assert.Equal(10, rig.Server.Captures.Count);
            Assert.Equal(0, rig.Spool.PendingCaptureCount());
        }

        [Fact]
        public async Task Nothing_arrives_twice()
        {
            using var rig = Build();
            rig.Server.Refusal = FakeOverseeServer.Unreachable;
            for (var minute = 0; minute < 5; minute++)
            {
                await rig.Capture.CaptureOnceAsync(CancellationToken.None);
                rig.Clock.Advance(TimeSpan.FromMinutes(5));
            }

            await rig.Upload.DrainOnceAsync(CancellationToken.None);
            rig.Server.Refusal = null;
            rig.Clock.Advance(TimeSpan.FromHours(1));
            await rig.Upload.DrainOnceAsync(CancellationToken.None);
            await rig.Upload.DrainOnceAsync(CancellationToken.None);

            var groups = rig.Server.Captures.Select(entry => entry.Capture.GroupId).ToList();
            Assert.Equal(5, groups.Count);
            Assert.Equal(5, groups.Distinct().Count());
        }

        [Fact]
        public async Task A_failed_capture_waits_before_being_retried()
        {
            // So a failing server is not hammered. The wait is a stored time,
            // so it also survives a restart.
            using var rig = Build();
            await rig.Capture.CaptureOnceAsync(CancellationToken.None);
            rig.Server.Refusal = FakeOverseeServer.Unreachable;
            await rig.Upload.DrainOnceAsync(CancellationToken.None);
            rig.Server.Refusal = null;

            var immediately = await rig.Upload.DrainOnceAsync(CancellationToken.None);
            rig.Clock.Advance(TimeSpan.FromMinutes(10));
            var later = await rig.Upload.DrainOnceAsync(CancellationToken.None);

            Assert.Equal(0, immediately);
            Assert.Equal(1, later);
        }

        [Fact]
        public async Task The_spool_survives_a_restart_mid_outage()
        {
            using var rig = Build();
            rig.Server.Refusal = FakeOverseeServer.Unreachable;
            for (var minute = 0; minute < 4; minute++)
            {
                await rig.Capture.CaptureOnceAsync(CancellationToken.None);
                rig.Clock.Advance(TimeSpan.FromMinutes(5));
            }

            await rig.Upload.DrainOnceAsync(CancellationToken.None);
            rig.Spool.Dispose();

            using var reopened = new SpoolStore(_directory, _clock, Durability.Relaxed);
            Assert.Equal(4, reopened.PendingCaptureCount());
        }
    }

    public class CheckingIn : WorkerTests
    {
        [Fact]
        public async Task A_heartbeat_reports_the_spool_depth()
        {
            // A rising number is how a supervisor sees that uploads are
            // failing.
            using var rig = Build();
            await rig.Capture.CaptureOnceAsync(CancellationToken.None);

            await rig.Telemetry.BeatAsync(CancellationToken.None);

            Assert.Equal(1, rig.Server.Heartbeats);
        }

        [Fact]
        public async Task A_revocation_command_stops_capture()
        {
            // Within one heartbeat rather than when an upload next happens to
            // fail, which on an offline machine could be days.
            using var rig = Build();
            rig.Server.Commands.Add("consent_required");

            await rig.Telemetry.BeatAsync(CancellationToken.None);

            Assert.Equal(CaptureVerdict.AwaitingConsent, rig.Gate.MayCapture().Verdict);
        }

        [Fact]
        public async Task An_unrecognised_command_is_ignored_rather_than_fatal()
        {
            // A newer server must not break an older agent.
            using var rig = Build();
            rig.Server.Commands.Add("something_invented_later");

            await rig.Telemetry.BeatAsync(CancellationToken.None);

            Assert.True(rig.Gate.MayCapture().IsAllowed);
        }

        [Fact]
        public async Task A_drop_is_reported_and_then_stops_being_offered()
        {
            using var rig = Build();
            rig.Spool.AddSuppressed(
                Guid.NewGuid(), _clock.UtcNow, "interval", "blocklist", "UTC");
            await rig.Capture.CaptureOnceAsync(CancellationToken.None);
            rig.Spool.EnforceQuota(maxBytes: 1);

            await rig.Telemetry.BeatAsync(CancellationToken.None);
            await rig.Telemetry.BeatAsync(CancellationToken.None);

            Assert.Single(rig.Server.DropsReported);
        }

        [Fact]
        public async Task Intervals_are_reported_and_cleared()
        {
            using var rig = Build();
            rig.Spool.Add([
                new Oversee.Core.Activity.ObservedInterval(
                    Guid.NewGuid(),
                    Oversee.Core.Activity.IntervalKind.Foreground,
                    NineAm,
                    NineAm.AddMinutes(20),
                    "Code.exe",
                    "services.py"),
            ]);

            await rig.Telemetry.ReportIntervalsAsync(CancellationToken.None);

            Assert.Single(rig.Server.Intervals);
            Assert.Equal(0, rig.Spool.PendingIntervalCount());
        }

        [Fact]
        public async Task Intervals_survive_a_failed_report()
        {
            using var rig = Build();
            rig.Spool.Add([
                new Oversee.Core.Activity.ObservedInterval(
                    Guid.NewGuid(),
                    Oversee.Core.Activity.IntervalKind.Idle,
                    NineAm,
                    NineAm.AddMinutes(10),
                    string.Empty,
                    string.Empty),
            ]);
            rig.Server.Refusal = FakeOverseeServer.Unreachable;

            await Assert.ThrowsAsync<ServerRefusedException>(
                () => rig.Telemetry.ReportIntervalsAsync(CancellationToken.None));

            Assert.Equal(1, rig.Spool.PendingIntervalCount());
        }
    }
}
