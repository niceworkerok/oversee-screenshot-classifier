using Oversee.Agent.Tests.Fakes;
using Oversee.Core.Security;

namespace Oversee.Agent.Tests;

/// <summary>
/// Handing out access tokens, and refreshing exactly once when they expire.
/// </summary>
/// <remarks>
/// The single-flight behaviour is the reason this class exists in the shape it
/// does, and <see cref="RefreshingOnlyOnce"/> is the test that matters. The
/// server rotates the refresh credential on every exchange and treats a second
/// presentation as theft, revoking the device — so an agent whose three
/// workers all hit a 401 on the same expired token and all refresh would
/// revoke itself.
/// </remarks>
public class TokenManagerTests
{
    private static readonly DateTimeOffset NineAm = new(2026, 10, 8, 9, 0, 0, TimeSpan.Zero);

    private static DeviceCredentials Enrolled(
        DateTimeOffset? accessExpiry = null,
        DateTimeOffset? refreshExpiry = null) =>
        new(
            Guid.Parse("11111111-2222-3333-4444-555555555555"),
            "access-original",
            accessExpiry ?? NineAm.AddMinutes(15),
            "refresh-original",
            refreshExpiry ?? NineAm.AddDays(30),
            "https://oversee.example.com");

    private static (TokenManager Manager, FakeCredentialStore Store, FakeTokenRefresher Refresher,
        FakeClock Clock, CapturingLogger<TokenManager> Logger) Build(
        DeviceCredentials? initial = null)
    {
        var store = new FakeCredentialStore(initial);
        var refresher = new FakeTokenRefresher { Now = NineAm };
        var clock = new FakeClock(NineAm);
        var logger = new CapturingLogger<TokenManager>();
        return (new TokenManager(store, refresher, clock, logger), store, refresher, clock, logger);
    }

    public class HandingOutAToken
    {
        [Fact]
        public async Task A_valid_token_is_returned_without_touching_the_server()
        {
            var (manager, _, refresher, _, _) = Build(Enrolled());

            var token = await manager.GetAccessTokenAsync(CancellationToken.None);

            Assert.Equal("access-original", token);
            Assert.Equal(0, refresher.CallCount);
        }

        [Fact]
        public async Task An_expired_token_is_refreshed_first()
        {
            var (manager, _, refresher, clock, _) = Build(Enrolled());
            clock.Advance(TimeSpan.FromMinutes(20));

            var token = await manager.GetAccessTokenAsync(CancellationToken.None);

            Assert.Equal("access-1", token);
            Assert.Equal(1, refresher.CallCount);
        }

        [Fact]
        public async Task A_token_about_to_expire_is_refreshed_early()
        {
            // A token with seconds left will be rejected by the time a 250 KB
            // upload finishes, and the result is a wasted upload on a
            // connection that may already be the problem.
            var (manager, _, refresher, clock, _) = Build(Enrolled());
            clock.Advance(TimeSpan.FromMinutes(15) - TimeSpan.FromSeconds(30));

            await manager.GetAccessTokenAsync(CancellationToken.None);

            Assert.Equal(1, refresher.CallCount);
        }

        [Fact]
        public async Task An_agent_that_never_enrolled_says_so()
        {
            var (manager, _, _, _, _) = Build();

            await Assert.ThrowsAsync<NotEnrolledException>(
                () => manager.GetAccessTokenAsync(CancellationToken.None));
        }

        [Fact]
        public void An_agent_with_no_credentials_is_not_enrolled()
        {
            var (manager, _, _, _, _) = Build();

            Assert.False(manager.IsEnrolled);
        }

        [Fact]
        public void Credentials_are_read_from_the_store_only_once()
        {
            // The store is DPAPI plus a file read. Doing it per upload would be
            // a decryption on every capture.
            var (manager, store, _, _, _) = Build(Enrolled());

            _ = manager.IsEnrolled;
            _ = manager.IsEnrolled;
            _ = manager.IsEnrolled;

            Assert.Equal(1, store.LoadCount);
        }

        [Fact]
        public void A_store_that_cannot_be_read_surfaces_rather_than_looking_unenrolled()
        {
            // "Never enrolled" and "enrolled but the record is unreadable" need
            // different responses, and treating the second as the first would
            // hide a tampering attempt behind a fresh enrolment.
            var store = new FakeCredentialStore
            {
                LoadFailure = new CredentialStoreException("the file is not ours"),
            };
            var manager = new TokenManager(
                store,
                new FakeTokenRefresher(),
                new FakeClock(NineAm),
                new CapturingLogger<TokenManager>());

            Assert.Throws<CredentialStoreException>(() => manager.IsEnrolled);
        }
    }

    public class RefreshingOnlyOnce
    {
        /// <summary>
        /// Fail rather than hang if more than one caller reaches the server.
        /// </summary>
        /// <remarks>
        /// The fake releases one blocked call at a time, so losing the
        /// single-flight gate leaves the rest waiting forever. Without this a
        /// regression would wedge the test run instead of reporting itself.
        /// </remarks>
        private static async Task<T> WithinFiveSeconds<T>(Task<T> work)
        {
            var finished = await Task.WhenAny(work, Task.Delay(TimeSpan.FromSeconds(5)));
            Assert.True(
                ReferenceEquals(finished, work),
                "more than one caller reached the refresher: the single-flight gate is gone");
            return await work;
        }

        private static async Task WithinFiveSeconds(Task work)
        {
            var finished = await Task.WhenAny(work, Task.Delay(TimeSpan.FromSeconds(5)));
            Assert.True(
                ReferenceEquals(finished, work),
                "more than one caller reached the refresher: the single-flight gate is gone");
            await work;
        }

        [Fact]
        public async Task Ten_concurrent_callers_cause_one_exchange()
        {
            // The test this class exists for. Without single-flight, the
            // capture uploader, the interval reporter and the heartbeat all
            // hitting a 401 on the same expired token would each present the
            // same refresh credential — one succeeds, the rest look like theft,
            // and the agent revokes its own device.
            var (manager, _, refresher, clock, _) = Build(Enrolled());
            clock.Advance(TimeSpan.FromMinutes(20));
            refresher.Block = true;

            var callers = Enumerable
                .Range(0, 10)
                .Select(_ => manager.GetAccessTokenAsync(CancellationToken.None))
                .ToArray();

            // Let the one that got the gate finish; the rest must not start
            // their own. Released exactly once, so if the gate ever disappears
            // the other nine block on the fake and this times out rather than
            // hanging a CI run — verified by removing the gate and watching it
            // hang before the timeout was added.
            await Task.Delay(50);
            refresher.Release();
            var tokens = await WithinFiveSeconds(Task.WhenAll(callers));

            Assert.Equal(1, refresher.CallCount);
            Assert.Equal(1, manager.RefreshCount);
            Assert.All(tokens, token => Assert.Equal("access-1", token));
        }

        [Fact]
        public async Task The_same_refresh_credential_is_never_presented_twice()
        {
            // The property the server actually punishes. Counting calls is a
            // proxy; this is the thing itself.
            var (manager, _, refresher, clock, _) = Build(Enrolled());
            clock.Advance(TimeSpan.FromMinutes(20));
            refresher.Block = true;

            var callers = Enumerable
                .Range(0, 8)
                .Select(_ => manager.RefreshAsync("access-original", CancellationToken.None))
                .ToArray();

            await Task.Delay(50);
            refresher.Release();
            await WithinFiveSeconds(Task.WhenAll(callers));

            Assert.Equal(
                refresher.Presented.Count,
                refresher.Presented.Distinct(StringComparer.Ordinal).Count());
        }

        [Fact]
        public async Task A_caller_holding_a_token_already_replaced_does_not_refresh_again()
        {
            // What a late 401 looks like: a request that left before the
            // refresh, and came back after it.
            var (manager, _, refresher, clock, _) = Build(Enrolled());
            clock.Advance(TimeSpan.FromMinutes(20));
            await manager.RefreshAsync("access-original", CancellationToken.None);

            await manager.RefreshAsync("access-original", CancellationToken.None);

            Assert.Equal(1, refresher.CallCount);
        }

        [Fact]
        public async Task Successive_refreshes_each_present_the_newest_credential()
        {
            var (manager, _, refresher, clock, _) = Build(Enrolled());

            clock.Advance(TimeSpan.FromMinutes(20));
            await manager.GetAccessTokenAsync(CancellationToken.None);
            refresher.Now = clock.UtcNow;
            clock.Advance(TimeSpan.FromMinutes(20));
            await manager.GetAccessTokenAsync(CancellationToken.None);

            Assert.Equal(["refresh-original", "refresh-1"], refresher.Presented);
        }
    }

    public class PersistingTheNewCredential
    {
        [Fact]
        public async Task The_replacement_is_stored_before_it_is_used()
        {
            // A crash after the server commits a rotation but before the agent
            // stores the replacement leaves the old credential as all there is,
            // and using it looks like reuse. The window cannot be closed, but
            // it is kept as small as possible.
            var (manager, store, _, clock, _) = Build(Enrolled());
            clock.Advance(TimeSpan.FromMinutes(20));

            await manager.GetAccessTokenAsync(CancellationToken.None);

            Assert.Equal(1, store.SaveCount);
        }

        [Fact]
        public async Task A_restart_uses_the_refreshed_credential()
        {
            var store = new FakeCredentialStore(Enrolled());
            var clock = new FakeClock(NineAm);
            var manager = new TokenManager(
                store,
                new FakeTokenRefresher { Now = NineAm },
                clock,
                new CapturingLogger<TokenManager>());
            clock.Advance(TimeSpan.FromMinutes(20));
            await manager.GetAccessTokenAsync(CancellationToken.None);

            var afterRestart = new TokenManager(
                store,
                new FakeTokenRefresher { Now = NineAm },
                clock,
                new CapturingLogger<TokenManager>());

            Assert.Equal("access-1", await afterRestart.GetAccessTokenAsync(CancellationToken.None));
        }

        [Fact]
        public void Adopting_credentials_from_enrolment_stores_them()
        {
            var (manager, store, _, _, _) = Build();

            manager.Adopt(Enrolled());

            Assert.True(manager.IsEnrolled);
            Assert.Equal(1, store.SaveCount);
        }

        [Fact]
        public async Task A_store_that_cannot_be_written_fails_loudly()
        {
            // Silently carrying on would mean the next restart presents a
            // credential the server has already retired, which it reads as
            // theft.
            var store = new FakeCredentialStore(Enrolled())
            {
                SaveFailure = new IOException("the disk is full"),
            };
            var clock = new FakeClock(NineAm);
            var manager = new TokenManager(
                store,
                new FakeTokenRefresher { Now = NineAm },
                clock,
                new CapturingLogger<TokenManager>());
            clock.Advance(TimeSpan.FromMinutes(20));

            await Assert.ThrowsAsync<IOException>(
                () => manager.GetAccessTokenAsync(CancellationToken.None));
        }
    }

    public class WhenTheServerRefuses
    {
        [Fact]
        public async Task A_terminal_refusal_is_raised_to_the_caller()
        {
            var (manager, _, refresher, clock, _) = Build(Enrolled());
            refresher.Refusal = new TokenRefreshRefusedException(
                "already exchanged", "refresh_reused", isTerminal: true);
            clock.Advance(TimeSpan.FromMinutes(20));

            var refusal = await Assert.ThrowsAsync<TokenRefreshRefusedException>(
                () => manager.GetAccessTokenAsync(CancellationToken.None));

            Assert.True(refusal.IsTerminal);
            Assert.Equal("refresh_reused", refusal.Code);
        }

        [Fact]
        public async Task A_transient_refusal_can_be_retried()
        {
            var (manager, _, refresher, clock, _) = Build(Enrolled());
            refresher.Refusal = new TokenRefreshRefusedException(
                "the server is busy", "server_error", isTerminal: false);
            clock.Advance(TimeSpan.FromMinutes(20));

            await Assert.ThrowsAsync<TokenRefreshRefusedException>(
                () => manager.GetAccessTokenAsync(CancellationToken.None));
            refresher.Refusal = null;

            Assert.Equal("access-1", await manager.GetAccessTokenAsync(CancellationToken.None));
        }

        [Fact]
        public async Task An_expired_refresh_credential_is_not_even_attempted()
        {
            // Asking would spend the credential and make the failure look like
            // reuse, when the honest answer is that the device must enrol
            // again.
            var (manager, _, refresher, clock, _) = Build(
                Enrolled(refreshExpiry: NineAm.AddMinutes(10)));
            clock.Advance(TimeSpan.FromMinutes(30));

            var refusal = await Assert.ThrowsAsync<TokenRefreshRefusedException>(
                () => manager.GetAccessTokenAsync(CancellationToken.None));

            Assert.True(refusal.IsTerminal);
            Assert.Equal(0, refresher.CallCount);
        }

        [Fact]
        public async Task A_refusal_releases_the_gate()
        {
            // A refusal that left the semaphore held would wedge every worker
            // in the agent forever.
            var (manager, _, refresher, clock, _) = Build(Enrolled());
            refresher.Refusal = new TokenRefreshRefusedException("busy");
            clock.Advance(TimeSpan.FromMinutes(20));

            await Assert.ThrowsAsync<TokenRefreshRefusedException>(
                () => manager.GetAccessTokenAsync(CancellationToken.None));
            refresher.Refusal = null;

            await manager.GetAccessTokenAsync(CancellationToken.None);
            Assert.Equal(2, refresher.CallCount);
        }
    }

    public class DiscardingCredentials
    {
        [Fact]
        public void A_revoked_device_erases_what_it_held()
        {
            var (manager, store, _, _, _) = Build(Enrolled());

            manager.Discard("the server said device_revoked");

            Assert.True(store.Deleted);
            Assert.False(manager.IsEnrolled);
        }

        [Fact]
        public async Task A_discarded_agent_cannot_produce_a_token()
        {
            var (manager, _, _, _, _) = Build(Enrolled());
            manager.Discard("revoked");

            await Assert.ThrowsAsync<NotEnrolledException>(
                () => manager.GetAccessTokenAsync(CancellationToken.None));
        }
    }

    public class NothingSecretReachesALog
    {
        private const string AccessSecret = "access-original";
        private const string RefreshSecret = "refresh-original";

        [Fact]
        public async Task Not_on_the_happy_path()
        {
            // The agent runs on somebody's workstation, where a log file is
            // readable by them. A refresh credential in a log is a credential
            // the monitored person can use to forge their own device's data.
            var (manager, _, _, clock, logger) = Build(Enrolled());

            clock.Advance(TimeSpan.FromMinutes(20));
            await manager.GetAccessTokenAsync(CancellationToken.None);

            AssertNoSecrets(logger);
        }

        [Fact]
        public async Task Not_when_the_server_refuses()
        {
            var (manager, _, refresher, clock, logger) = Build(Enrolled());
            refresher.Refusal = new TokenRefreshRefusedException(
                "already exchanged", "refresh_reused", isTerminal: true);
            clock.Advance(TimeSpan.FromMinutes(20));

            await Assert.ThrowsAsync<TokenRefreshRefusedException>(
                () => manager.GetAccessTokenAsync(CancellationToken.None));

            AssertNoSecrets(logger);
        }

        [Fact]
        public void Not_on_enrolment_or_discard()
        {
            var (manager, _, _, _, logger) = Build();

            manager.Adopt(Enrolled());
            manager.Discard("revoked");

            AssertNoSecrets(logger);
        }

        [Fact]
        public void The_credentials_record_does_not_print_itself()
        {
            // The default record ToString prints every property, so a single
            // structured-log call passing the object would leak the lot without
            // looking wrong.
            var rendered = Enrolled().ToString();

            Assert.DoesNotContain(RefreshSecret, rendered, StringComparison.Ordinal);
            Assert.DoesNotContain(AccessSecret, rendered, StringComparison.Ordinal);
            Assert.Contains("11111111", rendered, StringComparison.Ordinal);
        }

        private static void AssertNoSecrets(CapturingLogger<TokenManager> logger)
        {
            Assert.NotEmpty(logger.Lines);

            foreach (var written in logger.Everything)
            {
                Assert.DoesNotContain(AccessSecret, written, StringComparison.Ordinal);
                Assert.DoesNotContain(RefreshSecret, written, StringComparison.Ordinal);
                Assert.DoesNotContain("access-1", written, StringComparison.Ordinal);
                Assert.DoesNotContain("refresh-1", written, StringComparison.Ordinal);
            }
        }
    }
}
