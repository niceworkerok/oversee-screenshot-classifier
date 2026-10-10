using Oversee.Core.Upload;

namespace Oversee.Agent.Tests;

/// <summary>
/// What the agent does about each way the server can say no.
/// </summary>
/// <remarks>
/// This table is why the server gives every refusal a stable code. Getting an
/// entry wrong is expensive in both directions: treating something terminal as
/// retryable means an agent hammering a server that will never accept it, and
/// treating something transient as terminal means a person's screenshot thrown
/// away because the network blinked.
/// </remarks>
public class RefusalHandlingTests
{
    public class WhatEachCodeMeans
    {
        [Theory]
        [InlineData("device_revoked")]
        [InlineData("refresh_reused")]
        public void A_withdrawn_device_stops_the_agent(string code)
        {
            // Both mean stop and purge. Retrying cannot change either, and an
            // agent that kept trying would keep capturing a person whose
            // monitoring was withdrawn.
            Assert.Equal(RefusalResponse.StopAgent, Refusals.ResponseTo(code, 403));
        }

        [Fact]
        public void Missing_consent_asks_for_the_notice_rather_than_discarding()
        {
            // The capture itself is fine and will be accepted once the person
            // has acknowledged the notice, so it must stay in the spool.
            Assert.Equal(
                RefusalResponse.ShowDisclosure,
                Refusals.ResponseTo("consent_required", 451));
        }

        [Theory]
        [InlineData("token_expired")]
        [InlineData("authentication_required")]
        [InlineData("authentication_failed")]
        public void An_authentication_problem_is_waited_out(string code)
        {
            // There is nothing to refresh any more, so these mean the server
            // does not know this device. Retrying is the only safe answer: a
            // device that was deliberately withdrawn is told so by name, and
            // throwing away a spool over a transient 401 would lose somebody's
            // morning.
            Assert.Equal(RefusalResponse.Retry, Refusals.ResponseTo(code, 401));
        }

        [Theory]
        [InlineData("digest_mismatch")]
        [InlineData("image_too_large")]
        [InlineData("validation_error")]
        [InlineData("unsupported_media_type")]
        [InlineData("cross_device_write")]
        public void Something_the_server_will_never_take_is_abandoned(string code)
        {
            // Kept with its reason rather than retried forever, which would
            // also block everything queued behind it.
            Assert.Equal(RefusalResponse.AbandonItem, Refusals.ResponseTo(code, 400));
        }

        [Theory]
        [InlineData("rate_limited", 429)]
        [InlineData("server_storage_full", 507)]
        [InlineData("internal_error", 500)]
        public void An_explicitly_temporary_refusal_is_retried(string code, int status)
        {
            Assert.Equal(RefusalResponse.Retry, Refusals.ResponseTo(code, status));
        }

        [Fact]
        public void An_unreachable_server_is_retried()
        {
            Assert.Equal(RefusalResponse.Retry, Refusals.ResponseTo("unreachable", null));
        }
    }

    public class WhenTheCodeIsUnfamiliar
    {
        [Fact]
        public void An_unknown_code_on_a_server_error_is_retried()
        {
            // Biased towards keeping the data. A newer server adding a code
            // must not make an older agent throw away screenshots.
            Assert.Equal(
                RefusalResponse.Retry,
                Refusals.ResponseTo("something_invented_later", 503));
        }

        [Fact]
        public void An_unknown_code_on_a_client_error_is_abandoned()
        {
            // A 4xx that is not one of the known ones is the server saying
            // this request is wrong, and retrying will not fix that.
            Assert.Equal(
                RefusalResponse.AbandonItem,
                Refusals.ResponseTo("something_invented_later", 422));
        }

        [Theory]
        [InlineData(408)]
        [InlineData(429)]
        public void The_timeout_and_rate_limit_statuses_are_retried_despite_being_4xx(int status)
        {
            // The two 4xx codes that mean "later", not "never".
            Assert.Equal(RefusalResponse.Retry, Refusals.ResponseTo(null, status));
        }

        [Fact]
        public void A_bare_401_is_waited_out()
        {
            Assert.Equal(RefusalResponse.Retry, Refusals.ResponseTo(null, 401));
        }

        [Fact]
        public void A_bare_403_stops_the_agent()
        {
            Assert.Equal(RefusalResponse.StopAgent, Refusals.ResponseTo(null, 403));
        }

        [Fact]
        public void No_code_and_no_status_is_retried()
        {
            // A connection that died before a response. Always worth retrying:
            // the spool exists precisely so an outage costs nothing.
            Assert.Equal(RefusalResponse.Retry, Refusals.ResponseTo(null, null));
        }
    }

    public class BackingOff
    {
        private static BackoffPolicy Predictable(double jitter = 1.0) => new(() => jitter);

        [Fact]
        public void No_failures_means_no_wait()
        {
            Assert.Equal(TimeSpan.Zero, Predictable().DelayAfter(0));
        }

        [Fact]
        public void The_first_failure_waits_the_base_delay()
        {
            Assert.Equal(BackoffPolicy.BaseDelay, Predictable().DelayAfter(1));
        }

        [Fact]
        public void Each_failure_doubles_the_wait()
        {
            // A server that just refused is usually still refusing a second
            // later, and a fleet retrying every second turns a brief outage
            // into a load that prevents recovery.
            var policy = Predictable();

            Assert.Equal(BackoffPolicy.BaseDelay * 2, policy.DelayAfter(2));
            Assert.Equal(BackoffPolicy.BaseDelay * 4, policy.DelayAfter(3));
            Assert.Equal(BackoffPolicy.BaseDelay * 8, policy.DelayAfter(4));
        }

        [Fact]
        public void The_wait_is_capped()
        {
            // The agent must not back off into irrelevance. A workstation that
            // doubled its way to a six-hour wait would sit on a full spool
            // long after the server came back.
            Assert.Equal(BackoffPolicy.MaximumDelay, Predictable().DelayAfter(20));
        }

        [Fact]
        public void A_device_offline_for_a_week_does_not_overflow_into_nonsense()
        {
            var delay = Predictable().DelayAfter(100_000);

            Assert.Equal(BackoffPolicy.MaximumDelay, delay);
            Assert.True(delay > TimeSpan.Zero);
        }

        [Fact]
        public void Jitter_spreads_the_wait_across_the_whole_window()
        {
            // Full range rather than a narrow band: ten agents that lost the
            // network together would otherwise come back together, which is
            // the herd the backoff was meant to break up.
            var earliest = Predictable(jitter: 0.0).DelayAfter(5);
            var latest = Predictable(jitter: 0.999).DelayAfter(5);

            Assert.Equal(TimeSpan.Zero, earliest);
            Assert.True(latest > BackoffPolicy.BaseDelay * 8);
        }

        [Fact]
        public void Two_agents_failing_together_do_not_return_together()
        {
            var random = new Random(1);
            var policy = new BackoffPolicy(random.NextDouble);

            var delays = Enumerable.Range(0, 20).Select(_ => policy.DelayAfter(5)).ToArray();

            Assert.True(delays.Distinct().Count() > 15, "the delays are not spread out");
        }

        [Fact]
        public void The_next_attempt_is_relative_to_now()
        {
            var now = new DateTimeOffset(2026, 10, 8, 9, 0, 0, TimeSpan.Zero);

            var next = Predictable().NextAttemptAt(now, attempts: 1);

            Assert.Equal(now + BackoffPolicy.BaseDelay, next);
        }

        [Fact]
        public void A_negative_attempt_count_is_a_programming_error()
        {
            Assert.Throws<ArgumentOutOfRangeException>(() => Predictable().DelayAfter(-1));
        }
    }
}
