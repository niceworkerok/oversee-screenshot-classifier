using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using Oversee.Core.Security;

namespace Oversee.Core.Policy;

/// <summary>
/// The last policy the server actually served, kept for an offline start.
/// </summary>
/// <remarks>
/// A seam so the policy client can be tested without touching the filesystem.
/// </remarks>
public interface IPolicyCache
{
    /// <summary>
    /// The stored policy and the ETag it came with, or null if none.
    /// </summary>
    CachedPolicy? Load();

    void Save(CachedPolicy cached);

    void Delete();
}

/// <summary>
/// A policy and what is needed to revalidate it.
/// </summary>
/// <param name="Policy">The rules.</param>
/// <param name="ETag">
/// What the server sent with it. Offered back on the next poll so an unchanged
/// policy costs a 304 rather than a full download — a fleet polling every
/// minute would otherwise re-download the same document all day.
/// </param>
/// <param name="FetchedAt">
/// When the server last confirmed it, so staleness can be reported rather than
/// guessed at.
/// </param>
public sealed record CachedPolicy(
    AgentPolicy Policy,
    string? ETag,
    DateTimeOffset FetchedAt);

/// <summary>
/// Keeps the last known good policy on disk, protected from other accounts.
/// </summary>
/// <remarks>
/// Protected for a specific reason, not by reflex. A policy the monitored
/// person could edit is a policy they could widen: add a game to the blocked
/// list so it is never captured, stretch the capture interval to a day, cut
/// the retention to nothing. That is the attack "never widen limits beyond
/// what the server served" exists to prevent, and a plain JSON file in a
/// writable directory would hand it over.
///
/// So the same protection as the credentials: DPAPI at machine scope, an ACL
/// allowing only SYSTEM and Administrators, an atomic replace. See
/// <see cref="ProtectedFile"/> for what that is and is not worth. A local
/// administrator can still forge this file; what limits the damage is that the
/// cache is only consulted while the server is unreachable, and the next
/// successful poll overwrites it.
/// </remarks>
public sealed class DpapiPolicyCache : IPolicyCache
{
    private static readonly byte[] Entropy =
        Encoding.UTF8.GetBytes("oversee.agent.policy-cache.v1");

    private static readonly JsonSerializerOptions SerializerOptions = new()
    {
        WriteIndented = false,
        // The policy has required members, so a cache file missing a field
        // must fail rather than be filled in with zeros — which would be
        // exactly the silent widening this guards against.
        UnmappedMemberHandling = JsonUnmappedMemberHandling.Skip,
    };

    private readonly string _path;

    public DpapiPolicyCache(string directory)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(directory);

        Directory.CreateDirectory(directory);
        _path = Path.Combine(directory, "policy.dat");
    }

    public string FilePath => _path;

    public CachedPolicy? Load()
    {
        byte[]? plaintext;
        try
        {
            plaintext = ProtectedFile.Read(_path, Entropy);
        }
        catch (ProtectedFileException exception)
        {
            // Treated as no cache rather than as fatal, which is the one place
            // this differs from the credential store. A policy the agent
            // cannot read means it must ask the server, and asking is
            // something it can do; an unreadable credential means it cannot
            // ask at all.
            throw new PolicyCacheUnreadableException(
                $"The cached policy could not be read: {exception.Message}",
                exception);
        }

        if (plaintext is null)
        {
            return null;
        }

        try
        {
            return JsonSerializer.Deserialize<CachedPolicy>(plaintext, SerializerOptions);
        }
        catch (JsonException exception)
        {
            throw new PolicyCacheUnreadableException(
                "The cached policy is not in a shape this agent understands.",
                exception);
        }
    }

    public void Save(CachedPolicy cached)
    {
        ArgumentNullException.ThrowIfNull(cached);

        ProtectedFile.Write(
            _path,
            JsonSerializer.SerializeToUtf8Bytes(cached, SerializerOptions),
            Entropy);
    }

    public void Delete() => ProtectedFile.Delete(_path);
}

/// <summary>
/// The cached policy exists but cannot be used.
/// </summary>
/// <remarks>
/// Distinct from no cache at all. "Never polled" is a normal first run;
/// "cached but unreadable" means the file was corrupted or tampered with, and
/// an agent that treated the second as the first would hide that.
/// </remarks>
public sealed class PolicyCacheUnreadableException : Exception
{
    public PolicyCacheUnreadableException(string message)
        : base(message)
    {
    }

    public PolicyCacheUnreadableException(string message, Exception inner)
        : base(message, inner)
    {
    }
}
