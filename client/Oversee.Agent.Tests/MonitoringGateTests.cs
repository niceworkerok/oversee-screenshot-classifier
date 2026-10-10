using Oversee.Agent.Tests.Fakes;
using Oversee.Core.Activity;
using Oversee.Core.Capture;
using Oversee.Core.Policy;
using Oversee.Core.Spool;
using Oversee.Core.Transparency;

namespace Oversee.Agent.Tests;

/// <summary>
/// The gate every capture has to pass.
/// </summary>
/// <remarks>
/// Two of these tests are the product's integrity rather than its features,
/// and they are the two the plan names as this step's acceptance: nothing may
/// reach the spool before the monitoring notice is acknowledged, and an agent
/// that cannot show its indicator must stop rather than monitor invisibly.
/// Both are checked against the real spool and the real gate.
/// </remarks>
public class MonitoringGateTests
{
    private static readonly DateTimeOffset NineAm = new(2026, 10, 8, 9, 0, 0, TimeSpan.Zero);

    private static (MonitoringGate Gate, FakeIndicator Indicator, PolicyClient Policy,
        FakeClock Clock) Build(
        bool consentRequired = false,
        bool withPolicy = true,
        bool indicatorVisible = true)
    {
        var indicator = new FakeIndicator();
        if (indicatorVisible)
        {
            indicator.Show(IndicatorState.Recording);
        }

        var source = new FakePolicySource();
        var cache = new FakePolicyCache(
            withPolicy
                ? new CachedPolicy(PolicyClientTests.Policy(), "etag-1", NineAm)
                : null);
        var clock = new FakeClock(NineAm);
        var policy = new PolicyClient(
            source, cache, clock, new CapturingLogger<PolicyClient>());

        if (withPolicy)
        {
            // Make the client's consent answer definite, as a real poll would.
            source.Next = new PolicyFetch(
                PolicyClientTests.Policy(), "etag-1", consentRequired);
            policy.RefreshAsync(CancellationToken.None).GetAwaiter().GetResult();
        }

        var gate = new MonitoringGate(
            indicator, policy, clock, new CapturingLogger<MonitoringGate>());

        if (!consentRequired)
        {
            gate.ConsentGiven();
        }

        return (gate, indicator, policy, clock);
    }

    public class NothingBeforeConsent
    {
        [Fact]
        public void A_fresh_agent_may_not_capture()
        {
            var (gate, _, _, _) = Build(consentRequired: true);

            var decision = gate.MayCapture();

            Assert.False(decision.IsAllowed);
            Assert.Equal(CaptureVerdict.AwaitingConsent, decision.Verdict);
        }

        [Fact]
        public void The_indicator_says_it_is_waiting_rather_than_recording()
        {
            // An agent showing "recording" while it is not would be lying in
            // the one place the person can see.
            var (gate, _, _, _) = Build(consentRequired: true);

            Assert.Equal(IndicatorState.AwaitingConsent, gate.MayCapture().Indicator);
        }

        [Fact]
        public void Acknowledging_the_notice_allows_capture()
        {
            var (gate, _, _, _) = Build(consentRequired: false);

            Assert.True(gate.MayCapture().IsAllowed);
        }

        [Fact]
        public void Changed_wording_suspends_capture_again()
        {
            // Consent is keyed on the disclosure digest, so changing what
            // people are told requires a fresh acknowledgement while changing
            // an interval does not.
            var (gate, _, _, _) = Build(consentRequired: false);
            Assert.True(gate.MayCapture().IsAllowed);

            gate.ConsentWithdrawn("the notice was reworded");

            Assert.Equal(CaptureVerdict.AwaitingConsent, gate.MayCapture().Verdict);
        }

        [Fact]
        public void The_servers_answer_overrides_a_local_yes()
        {
            // The agent remembering an acknowledgement is not enough: if the
            // server says the notice must be shown again, it must be.
            var (gate, _, _, _) = Build(consentRequired: true);
            gate.ConsentGiven();

            Assert.Equal(CaptureVerdict.AwaitingConsent, gate.MayCapture().Verdict);
        }

        [Fact]
        public void Nothing_reaches_the_spool_before_consent()
        {
            // The acceptance criterion, checked against the real spool. The
            // server refuses uploads from an unconsented device too, but that
            // refusal comes after the screenshot already exists on the
            // person's disk. This is what stops it existing at all.
            var directory = Path.Combine(
                Path.GetTempPath(), "oversee-gate-tests", Guid.NewGuid().ToString("N"));
            try
            {
                var clock = new FakeClock(NineAm);
                using var spool = new SpoolStore(directory, clock, Durability.Relaxed);
                var (gate, _, _, _) = Build(consentRequired: true);

                // A capture worker written the way the real one must be.
                for (var attempt = 0; attempt < 5; attempt++)
                {
                    var decision = gate.MayCapture();
                    if (!decision.IsAllowed)
                    {
                        continue;
                    }

                    spool.Add(
                        Guid.NewGuid(),
                        0,
                        Image(),
                        clock.UtcNow,
                        "interval",
                        "UTC");
                }

                Assert.Equal(0, spool.PendingCaptureCount());
                Assert.Empty(Directory.GetFiles(spool.ImageDirectory));
            }
            finally
            {
                Cleanup(directory);
            }
        }

        [Fact]
        public void Consent_then_capture_does_reach_the_spool()
        {
            // The other half. A test that only proved nothing was stored would
            // pass against an agent that stored nothing ever.
            var directory = Path.Combine(
                Path.GetTempPath(), "oversee-gate-tests", Guid.NewGuid().ToString("N"));
            try
            {
                var clock = new FakeClock(NineAm);
                using var spool = new SpoolStore(directory, clock, Durability.Relaxed);
                var (gate, _, _, _) = Build(consentRequired: false);

                if (gate.MayCapture().IsAllowed)
                {
                    spool.Add(Guid.NewGuid(), 0, Image(), clock.UtcNow, "interval", "UTC");
                }

                Assert.Equal(1, spool.PendingCaptureCount());
            }
            finally
            {
                Cleanup(directory);
            }
        }

        internal static EncodedImage ImageForTest() => Image();

        private static EncodedImage Image()
        {
            var bytes = new byte[2048];
            for (var i = 0; i < bytes.Length; i++)
            {
                bytes[i] = (byte)(i % 251);
            }

            return new EncodedImage(
                bytes,
                1920,
                1080,
                "webp",
                Convert.ToHexStringLower(System.Security.Cryptography.SHA256.HashData(bytes)));
        }

        private static void Cleanup(string directory)
        {
            try
            {
                if (Directory.Exists(directory))
                {
                    Directory.Delete(directory, recursive: true);
                }
            }
            catch (IOException)
            {
                // A scanner holding a file. Not worth failing a test over.
            }
        }
    }

    public class NothingWithoutAVisibleIndicator
    {
        [Fact]
        public void A_missing_indicator_refuses_capture()
        {
            var (gate, _, _, _) = Build(indicatorVisible: false);

            Assert.False(gate.MayCapture().IsAllowed);
        }

        [Fact]
        public void A_missing_indicator_is_fatal_rather_than_a_skip()
        {
            // The acceptance criterion. An agent that merely skipped the
            // capture and retried would be running invisibly for as long as
            // the retrying lasted, which is the same broken promise more
            // slowly.
            var (gate, _, _, _) = Build(indicatorVisible: false);

            var decision = gate.MayCapture();

            Assert.True(decision.IsFatal);
            Assert.Equal(CaptureVerdict.IndicatorMissing, decision.Verdict);
        }

        [Fact]
        public void An_icon_that_vanishes_mid_run_stops_the_agent()
        {
            // Explorer restarting takes the notification area with it. The
            // gate is asked per capture precisely so this is noticed.
            var (gate, indicator, _, _) = Build();
            Assert.True(gate.MayCapture().IsAllowed);

            indicator.VanishSilently();

            Assert.True(gate.MayCapture().IsFatal);
        }

        [Fact]
        public void A_shell_that_cannot_create_the_icon_says_so()
        {
            var indicator = new FakeIndicator { FailToShow = true };

            Assert.Throws<IndicatorUnavailableException>(
                () => indicator.Show(IndicatorState.Recording));
        }

        [Fact]
        public void The_indicator_outranks_every_other_refusal()
        {
            // It is the only condition that stops the agent, so it must not be
            // masked by a refusal that merely means "not now".
            var (gate, indicator, _, _) = Build(consentRequired: true, withPolicy: false);
            indicator.VanishSilently();

            Assert.Equal(CaptureVerdict.IndicatorMissing, gate.MayCapture().Verdict);
        }

        [Fact]
        public void No_capture_reaches_the_spool_without_an_indicator()
        {
            var directory = Path.Combine(
                Path.GetTempPath(), "oversee-gate-tests", Guid.NewGuid().ToString("N"));
            try
            {
                var clock = new FakeClock(NineAm);
                using var spool = new SpoolStore(directory, clock, Durability.Relaxed);
                var (gate, indicator, _, _) = Build();
                indicator.VanishSilently();

                if (gate.MayCapture().IsAllowed)
                {
                    spool.Add(
                        Guid.NewGuid(), 0, NothingBeforeConsent.ImageForTest(), clock.UtcNow,
                        "interval", "UTC");
                }

                Assert.Equal(0, spool.PendingCaptureCount());
            }
            finally
            {
                try
                {
                    if (Directory.Exists(directory))
                    {
                        Directory.Delete(directory, recursive: true);
                    }
                }
                catch (IOException)
                {
                }
            }
        }
    }

    public class OtherReasonsToStop
    {
        [Fact]
        public void An_agent_with_no_policy_does_not_capture()
        {
            var (gate, _, _, _) = Build(withPolicy: false);

            Assert.Equal(CaptureVerdict.NoPolicy, gate.MayCapture().Verdict);
        }

        [Fact]
        public void A_withdrawn_device_does_not_capture()
        {
            var (gate, _, _, _) = Build();

            gate.DeviceWithdrawn("an administrator revoked it");

            Assert.Equal(CaptureVerdict.Withdrawn, gate.MayCapture().Verdict);
        }

        [Fact]
        public void Withdrawal_outranks_consent()
        {
            // Both refuse, but withdrawal is terminal and consent is not, so
            // reporting the wrong one would have the agent waiting for a
            // dialog that will never help.
            var (gate, _, _, _) = Build(consentRequired: true);

            gate.DeviceWithdrawn("revoked");

            Assert.Equal(CaptureVerdict.Withdrawn, gate.MayCapture().Verdict);
        }

        [Fact]
        public void A_stopped_agent_still_shows_an_indicator()
        {
            // Hiding it would make a running agent look switched off, which is
            // the one thing this product must never be.
            var (gate, _, _, _) = Build(withPolicy: false);

            Assert.Equal(IndicatorState.Stopped, gate.MayCapture().Indicator);
        }

        [Fact]
        public void Every_refusal_carries_a_reason_a_person_could_read()
        {
            foreach (var build in new Func<MonitoringGate>[]
            {
                () => Build(consentRequired: true).Gate,
                () => Build(withPolicy: false).Gate,
                () => Build(indicatorVisible: false).Gate,
            })
            {
                var decision = build().MayCapture();

                Assert.False(decision.IsAllowed);
                Assert.NotEmpty(decision.Reason);
                Assert.DoesNotContain(
                    decision.Verdict.ToString(), decision.Reason, StringComparison.Ordinal);
            }
        }
    }

    public class Pausing
    {
        [Fact]
        public void A_pause_refuses_capture_until_it_ends()
        {
            var (gate, _, _, clock) = Build();

            gate.PauseUntil(clock.UtcNow.AddMinutes(15));

            Assert.Equal(CaptureVerdict.Paused, gate.MayCapture().Verdict);
        }

        [Fact]
        public void Capture_resumes_by_itself_when_the_pause_runs_out()
        {
            // Nobody has to remember to clear it, because a pause that outlived
            // its window would report a working person as paused.
            var (gate, _, _, clock) = Build();
            gate.PauseUntil(clock.UtcNow.AddMinutes(15));

            clock.Advance(TimeSpan.FromMinutes(16));

            Assert.True(gate.MayCapture().IsAllowed);
        }

        [Fact]
        public void Resuming_early_clears_the_pause()
        {
            var (gate, _, _, clock) = Build();
            gate.PauseUntil(clock.UtcNow.AddMinutes(15));

            gate.Resume();

            Assert.True(gate.MayCapture().IsAllowed);
        }

        [Fact]
        public void A_pause_does_not_survive_a_missing_indicator()
        {
            var (gate, indicator, _, clock) = Build();
            gate.PauseUntil(clock.UtcNow.AddMinutes(15));

            indicator.VanishSilently();

            Assert.True(gate.MayCapture().IsFatal);
        }
    }
}
