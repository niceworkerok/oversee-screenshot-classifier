using Microsoft.Extensions.Logging;
using Oversee.Core.Time;

namespace Oversee.Core.Policy;

/// <summary>
/// Fetches the policy from the server.
/// </summary>
/// <remarks>
/// A seam over the generated client, so the staleness and caching logic below
/// can be tested without HTTP.
/// </remarks>
public interface IPolicySource
{
    /// <summary>
    /// Ask the server for the policy, offering an ETag if there is one.
    /// </summary>
    /// <returns>
    /// The policy, or null when the server answered 304 — meaning the ETag
    /// offered is still current.
    /// </returns>
    /// <exception cref="PolicyUnavailableException">
    /// The server could not be reached or refused.
    /// </exception>
    Task<PolicyFetch?> FetchAsync(string? etag, CancellationToken cancellationToken);
}

/// <summary>What a successful poll returned.</summary>
/// <param name="Policy">The rules now in force.</param>
/// <param name="ETag">To offer back next time.</param>
/// <param name="ConsentRequired">
/// Whether the person must be shown the notice again before capture may
/// resume. Saves the agent from having to attempt an upload and be refused in
/// order to discover it.
/// </param>
public sealed record PolicyFetch(AgentPolicy Policy, string? ETag, bool ConsentRequired);

/// <summary>The server could not provide a policy.</summary>
public sealed class PolicyUnavailableException : Exception
{
    public PolicyUnavailableException(string message)
        : base(message)
    {
    }

    public PolicyUnavailableException(string message, Exception inner)
        : base(message, inner)
    {
    }
}

/// <summary>
/// The agent has no rules at all, so it must not capture.
/// </summary>
/// <remarks>
/// Raised on a first run with no cache and no reachable server. The
/// alternative would be to invent values, and the values an agent would invent
/// are exactly the ones a monitored person would want: a longer interval, a
/// shorter retention, an emptier blocklist. Monitoring on terms nobody
/// approved is worse than not monitoring, so the agent stops and says why.
/// </remarks>
public sealed class NoPolicyException(string message) : Exception(message);

/// <summary>
/// Holds the rules in force, refreshing them and surviving an outage.
/// </summary>
/// <remarks>
/// Three behaviours, and the reasoning for each.
///
/// Revalidation with an ETag, because a fleet polling every minute would
/// otherwise re-download the same document all day. A 304 keeps what is held
/// and refreshes only the time it was confirmed.
///
/// Fall back to the last policy the server actually served when it cannot be
/// reached. Running under rules that were approved is better than stopping —
/// a laptop on a train would otherwise go dark — and better than inventing
/// rules, which is the one thing it must never do. The fallback is reported as
/// stale so the heartbeat and the device page can show it rather than implying
/// the agent is current.
///
/// Refuse to run with nothing. A first start with no cache and an unreachable
/// server leaves the agent with no approved rules, and it says so instead of
/// guessing.
/// </remarks>
public sealed class PolicyClient
{
    private readonly IPolicySource _source;
    private readonly IPolicyCache _cache;
    private readonly IClock _clock;
    private readonly ILogger<PolicyClient> _logger;

    private CachedPolicy? _current;
    private bool _loaded;

    public PolicyClient(
        IPolicySource source,
        IPolicyCache cache,
        IClock clock,
        ILogger<PolicyClient> logger)
    {
        _source = source;
        _cache = cache;
        _clock = clock;
        _logger = logger;
    }

    /// <summary>
    /// Whether the rules in force came from the cache rather than from a
    /// successful poll in this session.
    /// </summary>
    public bool IsStale { get; private set; }

    /// <summary>
    /// Whether the person must acknowledge the notice before capture resumes.
    /// </summary>
    /// <remarks>
    /// Defaults to true, and that direction is deliberate. Until the server has
    /// said otherwise the agent assumes consent is needed, so a fault that
    /// loses this answer stops capture rather than permitting it
    /// (specs/constitution.md P1).
    /// </remarks>
    public bool ConsentRequired { get; private set; } = true;

    /// <summary>When the server last confirmed these rules.</summary>
    public DateTimeOffset? ConfirmedAt => Loaded()?.FetchedAt;

    /// <summary>
    /// The rules in force.
    /// </summary>
    /// <exception cref="NoPolicyException">
    /// The agent has never successfully polled and has no cache.
    /// </exception>
    public AgentPolicy Current =>
        Loaded()?.Policy
        ?? throw new NoPolicyException(
            "This agent has no capture policy. It has never reached the server and has "
            + "nothing cached, so it will not capture: monitoring on terms nobody approved "
            + "is worse than not monitoring.");

    /// <summary>Whether any rules are held, from any source.</summary>
    public bool HasPolicy => Loaded() is not null;

    /// <summary>
    /// Poll the server, keeping what is held if nothing changed and falling
    /// back to it if the server cannot be reached.
    /// </summary>
    /// <returns>Whether the rules changed.</returns>
    /// <exception cref="NoPolicyException">
    /// The server is unreachable and there is nothing cached.
    /// </exception>
    public async Task<bool> RefreshAsync(CancellationToken cancellationToken)
    {
        var held = Loaded();

        PolicyFetch? fetched;
        try
        {
            fetched = await _source
                .FetchAsync(held?.ETag, cancellationToken)
                .ConfigureAwait(false);
        }
        catch (PolicyUnavailableException unavailable)
        {
            if (held is null)
            {
                throw new NoPolicyException(
                    "This agent cannot reach the server and has no cached policy, so it "
                    + $"will not capture. ({unavailable.Message})");
            }

            // Kept, and marked. The rules were approved by an administrator
            // even if they are no longer the newest, and going dark would cost
            // a day of somebody's timeline for a network problem.
            IsStale = true;
            _logger.LogWarning(
                "Could not reach the server for a policy; continuing on {Policy} last "
                + "confirmed {ConfirmedAt:o}",
                held.Policy,
                held.FetchedAt);
            return false;
        }

        if (fetched is null)
        {
            // 304. The held policy is current, which is worth recording as
            // confirmation rather than leaving it looking old.
            var reconfirmed = held! with { FetchedAt = _clock.UtcNow };
            Store(reconfirmed);
            IsStale = false;
            _logger.LogDebug("Policy unchanged: {Policy}", reconfirmed.Policy);
            return false;
        }

        var changed = held?.Policy != fetched.Policy;

        Store(new CachedPolicy(fetched.Policy, fetched.ETag, _clock.UtcNow));
        IsStale = false;
        ConsentRequired = fetched.ConsentRequired;

        if (changed)
        {
            _logger.LogInformation(
                "Applied {Policy}{Consent}",
                fetched.Policy,
                fetched.ConsentRequired ? "; the notice must be shown again" : string.Empty);
        }

        return changed;
    }

    /// <summary>
    /// Forget the cached policy, because the device was withdrawn.
    /// </summary>
    /// <remarks>
    /// Part of purging local data on revocation. Leaving it would let a
    /// re-enrolled agent start under rules from a previous installation.
    /// </remarks>
    public void Discard()
    {
        _cache.Delete();
        _current = null;
        _loaded = true;
        IsStale = false;
        ConsentRequired = true;
    }

    private CachedPolicy? Loaded()
    {
        if (_loaded)
        {
            return _current;
        }

        _loaded = true;
        try
        {
            _current = _cache.Load();
            if (_current is not null)
            {
                // Held from disk but not yet confirmed by the server in this
                // session. Honest to call that stale until a poll succeeds.
                IsStale = true;
            }
        }
        catch (PolicyCacheUnreadableException unreadable)
        {
            // Not fatal, unlike an unreadable credential: the agent can ask
            // the server. Logged loudly because a cache that will not decrypt
            // is either corruption or an attempt to rewrite the rules.
            _logger.LogWarning(
                "Ignoring the cached policy: {Reason}. The server will be asked instead.",
                unreadable.Message);
            _current = null;
        }

        return _current;
    }

    private void Store(CachedPolicy cached)
    {
        _current = cached;
        _loaded = true;

        try
        {
            _cache.Save(cached);
        }
        catch (Exception exception) when (exception is IOException or UnauthorizedAccessException)
        {
            // The policy is held in memory and usable, so the agent carries
            // on; what is lost is the offline start next time. Worth a warning
            // rather than a failure, because stopping monitoring over an
            // unwritable cache would be the wrong trade.
            _logger.LogWarning(
                exception,
                "Could not write the policy cache; an offline start will have no rules");
        }
    }
}
