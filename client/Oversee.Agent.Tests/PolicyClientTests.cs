using System.Reflection;
using Oversee.Agent.Tests.Fakes;
using Oversee.Core.Policy;

namespace Oversee.Agent.Tests;

/// <summary>
/// Holding the rules, refreshing them, and surviving an outage.
/// </summary>
/// <remarks>
/// Two properties carry most of the weight here. An agent that cannot reach
/// the server keeps running under the last rules an administrator actually
/// approved, because going dark would cost a day of somebody's timeline for a
/// network problem. And an agent with no rules at all refuses to capture,
/// because the values it would otherwise invent are exactly the ones a
/// monitored person would want widened.
/// </remarks>
public class PolicyClientTests
{
    private static readonly DateTimeOffset NineAm = new(2026, 10, 8, 9, 0, 0, TimeSpan.Zero);

    internal static AgentPolicy Policy(
        int version = 1,
        int intervalSeconds = 60,
        params string[] blocked) =>
        new()
        {
            PolicyVersion = version,
            DisclosureText = "This workstation is monitored.",
            DisclosureSha256 = new string('a', 64),
            CaptureIntervalSeconds = intervalSeconds,
            IntervalJitterPct = 10,
            MinCaptureGapSeconds = 20,
            IdleThresholdSeconds = 300,
            KeyframeIntervalSeconds = 1800,
            PhashDedupDistance = 6,
            ImageLongEdgePx = 1920,
            WebpQuality = 70,
            MaxImageBytes = 2_000_000,
            MaxSpoolMb = 500,
            MaxUploadKbps = 0,
            DeferOnMetered = true,
            HeartbeatIntervalSeconds = 60,
            PolicyPollIntervalSeconds = 300,
            PauseMaxMinutes = 30,
            PauseDailyBudgetMinutes = 60,
            BlockedProcesses = blocked.Length > 0 ? blocked : ["keepass.exe"],
            BlockedTitlePatterns = ["*password*"],
            RetentionDays = 30,
        };

    private static (PolicyClient Client, FakePolicySource Source, FakePolicyCache Cache,
        FakeClock Clock, CapturingLogger<PolicyClient> Logger) Build(
        CachedPolicy? cached = null)
    {
        var source = new FakePolicySource();
        var cache = new FakePolicyCache(cached);
        var clock = new FakeClock(NineAm);
        var logger = new CapturingLogger<PolicyClient>();
        return (new PolicyClient(source, cache, clock, logger), source, cache, clock, logger);
    }

    public class FetchingFromTheServer
    {
        [Fact]
        public async Task A_first_poll_applies_the_policy()
        {
            var (client, source, _, _, _) = Build();
            source.Next = new PolicyFetch(Policy(), "etag-1", ConsentRequired: false);

            var changed = await client.RefreshAsync(CancellationToken.None);

            Assert.True(changed);
            Assert.Equal(1, client.Current.PolicyVersion);
            Assert.False(client.IsStale);
        }

        [Fact]
        public async Task The_policy_is_cached_for_next_time()
        {
            var (client, source, cache, _, _) = Build();
            source.Next = new PolicyFetch(Policy(), "etag-1", false);

            await client.RefreshAsync(CancellationToken.None);

            Assert.Equal(1, cache.SaveCount);
            Assert.Equal("etag-1", cache.Stored!.ETag);
        }

        [Fact]
        public async Task The_etag_is_offered_back_on_the_next_poll()
        {
            // A fleet polling every minute would otherwise re-download the same
            // document all day.
            var (client, source, _, _, _) = Build();
            source.Next = new PolicyFetch(Policy(), "etag-1", false);
            await client.RefreshAsync(CancellationToken.None);

            source.Next = null;
            await client.RefreshAsync(CancellationToken.None);

            Assert.Equal([null, "etag-1"], source.OfferedEtags);
        }

        [Fact]
        public async Task An_unchanged_policy_is_kept_and_reconfirmed()
        {
            var (client, source, _, clock, _) = Build();
            source.Next = new PolicyFetch(Policy(), "etag-1", false);
            await client.RefreshAsync(CancellationToken.None);
            clock.Advance(TimeSpan.FromMinutes(5));

            source.Next = null;
            var changed = await client.RefreshAsync(CancellationToken.None);

            Assert.False(changed);
            Assert.Equal(clock.UtcNow, client.ConfirmedAt);
            Assert.False(client.IsStale);
        }

        [Fact]
        public async Task A_changed_policy_replaces_the_old_one()
        {
            var (client, source, _, _, _) = Build();
            source.Next = new PolicyFetch(Policy(version: 1), "etag-1", false);
            await client.RefreshAsync(CancellationToken.None);

            source.Next = new PolicyFetch(
                Policy(version: 2, intervalSeconds: 30), "etag-2", false);
            var changed = await client.RefreshAsync(CancellationToken.None);

            Assert.True(changed);
            Assert.Equal(2, client.Current.PolicyVersion);
            Assert.Equal(TimeSpan.FromSeconds(30), client.Current.CaptureInterval);
        }

        [Fact]
        public async Task The_same_policy_served_again_is_not_a_change()
        {
            // The ETag may change while the document does not — a server
            // restart, a different worker. Reporting a change would make the
            // agent re-show the disclosure for nothing.
            var (client, source, _, _, _) = Build();
            source.Next = new PolicyFetch(Policy(), "etag-1", false);
            await client.RefreshAsync(CancellationToken.None);

            source.Next = new PolicyFetch(Policy(), "etag-2", false);
            var changed = await client.RefreshAsync(CancellationToken.None);

            Assert.False(changed);
        }

        [Fact]
        public async Task The_consent_requirement_comes_from_the_server()
        {
            var (client, source, _, _, _) = Build();
            source.Next = new PolicyFetch(Policy(), "etag-1", ConsentRequired: true);

            await client.RefreshAsync(CancellationToken.None);

            Assert.True(client.ConsentRequired);
        }

        [Fact]
        public void Consent_is_assumed_necessary_until_the_server_says_otherwise()
        {
            // The safe direction. A fault that loses this answer must stop
            // capture rather than permit it (specs/constitution.md P1).
            var (client, _, _, _, _) = Build();

            Assert.True(client.ConsentRequired);
        }
    }

    public class StartingOffline
    {
        [Fact]
        public async Task The_cached_policy_is_used()
        {
            // A laptop opened on a train. Running under rules an administrator
            // approved is better than going dark for a network problem.
            var (client, source, _, _, _) = Build(
                new CachedPolicy(Policy(version: 3), "etag-3", NineAm.AddDays(-1)));
            source.Failure = new PolicyUnavailableException("no route to host");

            await client.RefreshAsync(CancellationToken.None);

            Assert.Equal(3, client.Current.PolicyVersion);
        }

        [Fact]
        public void The_cached_policy_is_available_before_any_poll()
        {
            var (client, _, _, _, _) = Build(
                new CachedPolicy(Policy(version: 3), "etag-3", NineAm.AddDays(-1)));

            Assert.True(client.HasPolicy);
            Assert.Equal(3, client.Current.PolicyVersion);
        }

        [Fact]
        public async Task Falling_back_is_reported_as_stale()
        {
            // So the heartbeat and the device page can show it, rather than
            // implying the agent is current.
            var (client, source, _, _, _) = Build(
                new CachedPolicy(Policy(), "etag-1", NineAm.AddDays(-1)));
            source.Failure = new PolicyUnavailableException("no route to host");

            await client.RefreshAsync(CancellationToken.None);

            Assert.True(client.IsStale);
        }

        [Fact]
        public void A_cache_read_before_any_poll_is_already_stale()
        {
            // Held from disk is not the same as confirmed by the server.
            var (client, _, _, _, _) = Build(
                new CachedPolicy(Policy(), "etag-1", NineAm.AddDays(-1)));

            _ = client.HasPolicy;

            Assert.True(client.IsStale);
        }

        [Fact]
        public async Task A_successful_poll_clears_the_staleness()
        {
            var (client, source, _, _, _) = Build(
                new CachedPolicy(Policy(), "etag-1", NineAm.AddDays(-1)));
            source.Failure = new PolicyUnavailableException("offline");
            await client.RefreshAsync(CancellationToken.None);

            source.Failure = null;
            source.Next = new PolicyFetch(Policy(version: 2), "etag-2", false);
            await client.RefreshAsync(CancellationToken.None);

            Assert.False(client.IsStale);
        }

        [Fact]
        public async Task The_cached_blocklist_still_applies()
        {
            // The heart of "never widen". An offline agent must not forget
            // which applications it was told never to capture.
            var (client, source, _, _, _) = Build(
                new CachedPolicy(
                    Policy(blocked: ["keepass.exe", "1password.exe"]),
                    "etag-1",
                    NineAm.AddDays(-1)));
            source.Failure = new PolicyUnavailableException("offline");

            await client.RefreshAsync(CancellationToken.None);

            Assert.True(client.Current.IsBlocked("KeePass.exe"));
            Assert.True(client.Current.IsBlocked("1Password.exe"));
        }
    }

    public class WithNoRulesAtAll
    {
        [Fact]
        public async Task A_first_start_with_no_server_refuses_to_run()
        {
            // The values an agent would invent are exactly the ones a monitored
            // person would want: a longer interval, a shorter retention, an
            // emptier blocklist. Monitoring on terms nobody approved is worse
            // than not monitoring.
            var (client, source, _, _, _) = Build();
            source.Failure = new PolicyUnavailableException("no route to host");

            await Assert.ThrowsAsync<NoPolicyException>(
                () => client.RefreshAsync(CancellationToken.None));
        }

        [Fact]
        public void Asking_for_rules_that_do_not_exist_says_why()
        {
            var (client, _, _, _, _) = Build();

            var failure = Assert.Throws<NoPolicyException>(() => client.Current);

            Assert.Contains("will not capture", failure.Message, StringComparison.Ordinal);
        }

        [Fact]
        public void An_agent_with_no_rules_knows_it()
        {
            var (client, _, _, _, _) = Build();

            Assert.False(client.HasPolicy);
        }

        [Fact]
        public async Task An_unreadable_cache_is_ignored_and_the_server_asked()
        {
            // Unlike an unreadable credential, which is fatal: the agent can
            // still ask for a policy, so corruption or tampering here means
            // ask, not stop.
            var cache = new FakePolicyCache
            {
                LoadFailure = new PolicyCacheUnreadableException("it will not decrypt"),
            };
            var source = new FakePolicySource
            {
                Next = new PolicyFetch(Policy(version: 7), "etag-7", false),
            };
            var client = new PolicyClient(
                source, cache, new FakeClock(NineAm), new CapturingLogger<PolicyClient>());

            await client.RefreshAsync(CancellationToken.None);

            Assert.Equal(7, client.Current.PolicyVersion);
        }

        [Fact]
        public async Task An_unreadable_cache_is_logged_loudly()
        {
            // It is either corruption or an attempt to rewrite the rules, and
            // both are worth saying out loud.
            var cache = new FakePolicyCache
            {
                LoadFailure = new PolicyCacheUnreadableException("it will not decrypt"),
            };
            var source = new FakePolicySource
            {
                Next = new PolicyFetch(Policy(), "etag-1", false),
            };
            var logger = new CapturingLogger<PolicyClient>();
            var client = new PolicyClient(source, cache, new FakeClock(NineAm), logger);

            await client.RefreshAsync(CancellationToken.None);

            Assert.Contains(
                logger.Lines,
                line => line.Contains("cached policy", StringComparison.OrdinalIgnoreCase));
        }

        [Fact]
        public async Task An_unwritable_cache_does_not_stop_monitoring()
        {
            // The policy is held in memory and usable. Stopping over an
            // unwritable cache would be the wrong trade; what is lost is the
            // offline start next time.
            var cache = new FakePolicyCache { SaveFailure = new IOException("disk full") };
            var source = new FakePolicySource
            {
                Next = new PolicyFetch(Policy(), "etag-1", false),
            };
            var client = new PolicyClient(
                source, cache, new FakeClock(NineAm), new CapturingLogger<PolicyClient>());

            await client.RefreshAsync(CancellationToken.None);

            Assert.Equal(1, client.Current.PolicyVersion);
        }
    }

    public class NeverWideningTheLimits
    {
        [Fact]
        public void Every_policy_value_is_required()
        {
            // The structural half of "never widen". With no defaults there is
            // nothing to widen to: the agent either holds a policy the server
            // served or it holds none. A field added with a default would
            // quietly reopen that, so this test guards the shape rather than a
            // behaviour.
            var optional = typeof(AgentPolicy)
                .GetProperties(BindingFlags.Public | BindingFlags.Instance)
                .Where(property => property.CanWrite || property.SetMethod is not null)
                .Where(property => property.GetCustomAttributes()
                    .All(attribute => attribute.GetType().Name != "RequiredMemberAttribute"))
                .Select(property => property.Name)
                .ToArray();

            Assert.Empty(optional);
        }

        [Fact]
        public void A_policy_cannot_be_constructed_empty()
        {
            // Required members make this a compile-time error, so the check is
            // that no parameterless public constructor exists to be called by
            // a deserialiser filling in zeros.
            var constructors = typeof(AgentPolicy)
                .GetConstructors()
                .Where(constructor => constructor.GetParameters().Length == 0)
                .ToArray();

            Assert.All(
                constructors,
                constructor => Assert.True(
                    typeof(AgentPolicy)
                        .GetProperties()
                        .Any(p => p.GetCustomAttributes()
                            .Any(a => a.GetType().Name == "RequiredMemberAttribute")),
                    "AgentPolicy must keep required members so a parameterless construction "
                    + "cannot produce a policy of zeros"));
        }

        [Fact]
        public void Blocked_processes_are_matched_regardless_of_case()
        {
            // Windows process names are case-insensitive, and a blocklist that
            // missed KeePass.exe because the rule said keepass.exe would be a
            // privacy failure rather than a cosmetic one.
            var policy = Policy(blocked: ["KeePass.exe"]);

            Assert.True(policy.IsBlocked("keepass.exe"));
            Assert.True(policy.IsBlocked("KEEPASS.EXE"));
            Assert.False(policy.IsBlocked("Code.exe"));
        }

        [Fact]
        public void The_policy_does_not_print_its_disclosure_text()
        {
            // It can be several paragraphs, and a log line is not where it
            // belongs.
            var rendered = Policy().ToString();

            Assert.DoesNotContain("workstation is monitored", rendered, StringComparison.Ordinal);
            Assert.Contains("v1", rendered, StringComparison.Ordinal);
        }
    }

    public class Discarding
    {
        [Fact]
        public void A_withdrawn_device_forgets_its_rules()
        {
            // Part of purging local data on revocation. Leaving the cache would
            // let a re-enrolled agent start under rules from a previous
            // installation.
            var (client, _, cache, _, _) = Build(
                new CachedPolicy(Policy(), "etag-1", NineAm));

            client.Discard();

            Assert.True(cache.Deleted);
            Assert.False(client.HasPolicy);
        }

        [Fact]
        public void Discarding_restores_the_safe_consent_assumption()
        {
            var (client, _, _, _, _) = Build(new CachedPolicy(Policy(), "etag-1", NineAm));

            client.Discard();

            Assert.True(client.ConsentRequired);
        }
    }
}
