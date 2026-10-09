using Oversee.Core.Policy;

namespace Oversee.Agent.Tests.Fakes;

/// <summary>
/// A stand-in for the server's policy endpoint.
/// </summary>
/// <remarks>
/// Records the ETags it is offered, which is how the revalidation test shows
/// its point: the second poll has to send back what the first one received, or
/// a fleet polling every minute re-downloads the same document all day.
/// </remarks>
internal sealed class FakePolicySource : IPolicySource
{
    /// <summary>What the next poll returns. Null means 304, unchanged.</summary>
    public PolicyFetch? Next { get; set; }

    /// <summary>Set to make the server unreachable.</summary>
    public PolicyUnavailableException? Failure { get; set; }

    /// <summary>Every ETag offered, in order. Null for "I have none".</summary>
    public List<string?> OfferedEtags { get; } = [];

    public Task<PolicyFetch?> FetchAsync(string? etag, CancellationToken cancellationToken)
    {
        cancellationToken.ThrowIfCancellationRequested();
        OfferedEtags.Add(etag);

        if (Failure is not null)
        {
            throw Failure;
        }

        return Task.FromResult(Next);
    }
}

/// <summary>
/// A policy cache that keeps the record in memory.
/// </summary>
/// <remarks>
/// So the client's staleness and fallback logic can be tested without DPAPI or
/// the filesystem, including the cases where the cache is unreadable or cannot
/// be written.
/// </remarks>
internal sealed class FakePolicyCache : IPolicyCache
{
    public FakePolicyCache(CachedPolicy? initial = null) => Stored = initial;

    public CachedPolicy? Stored { get; private set; }

    public int SaveCount { get; private set; }

    public bool Deleted { get; private set; }

    /// <summary>Set to make loading fail, as a tampered file would.</summary>
    public PolicyCacheUnreadableException? LoadFailure { get; set; }

    /// <summary>Set to make saving fail, as a full disk would.</summary>
    public Exception? SaveFailure { get; set; }

    public CachedPolicy? Load()
    {
        if (LoadFailure is not null)
        {
            throw LoadFailure;
        }

        return Stored;
    }

    public void Save(CachedPolicy cached)
    {
        if (SaveFailure is not null)
        {
            throw SaveFailure;
        }

        SaveCount++;
        Stored = cached;
    }

    public void Delete()
    {
        Deleted = true;
        Stored = null;
    }
}
