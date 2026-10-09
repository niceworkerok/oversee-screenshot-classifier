using System.Text;
using System.Text.Json;
using Oversee.Core.Security;

namespace Oversee.Core.Transparency;

/// <summary>
/// How much pause the person has used today.
/// </summary>
/// <param name="LocalDate">
/// The day in the workstation's own timezone, as "yyyy-MM-dd". A daily
/// allowance means the person's day, not UTC's: a budget that reset at
/// midnight UTC would hand somebody in New Zealand a fresh allowance at
/// lunchtime.
/// </param>
/// <param name="MinutesUsed">Total granted so far on that day.</param>
public sealed record PauseUsage(string LocalDate, int MinutesUsed);

/// <summary>Where the pause ledger lives between runs.</summary>
public interface IPauseLedger
{
    PauseUsage? Load();

    void Save(PauseUsage usage);
}

/// <summary>
/// Keeps the pause ledger on disk, protected from the person it limits.
/// </summary>
/// <remarks>
/// Persisted at all because the obvious way to defeat a daily allowance is to
/// restart the agent, and an in-memory counter would reward exactly that.
///
/// Protected because the second obvious way is to edit the file. The same
/// DPAPI and ACL as the credentials and the policy cache
/// (see <see cref="ProtectedFile"/>), which keeps a non-administrator out and
/// does not stop a local administrator — and on a developer's own workstation
/// they usually are one.
///
/// That limit is worth stating plainly rather than pretending otherwise: the
/// pause budget is a guard rail, not a security boundary. What makes it
/// meaningful is that pauses are visible on the server. A paused stretch is
/// reported as a `paused` interval, so a person who finds a way to pause all
/// day has produced a timeline that says so in large letters, which is a
/// conversation with their manager rather than a hole nobody notices.
/// </remarks>
public sealed class DpapiPauseLedger : IPauseLedger
{
    private static readonly byte[] Entropy =
        Encoding.UTF8.GetBytes("oversee.agent.pause-ledger.v1");

    private readonly string _path;

    public DpapiPauseLedger(string directory)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(directory);

        Directory.CreateDirectory(directory);
        _path = Path.Combine(directory, "pause.dat");
    }

    public string FilePath => _path;

    public PauseUsage? Load()
    {
        byte[]? plaintext;
        try
        {
            plaintext = ProtectedFile.Read(_path, Entropy);
        }
        catch (ProtectedFileException)
        {
            // Treated as no usage rather than refused. Being generous here is
            // the safe direction: the worst case is somebody getting their
            // allowance back, where refusing would stop a person pausing for a
            // genuine reason because a file went bad.
            return null;
        }

        if (plaintext is null)
        {
            return null;
        }

        try
        {
            return JsonSerializer.Deserialize<PauseUsage>(plaintext);
        }
        catch (JsonException)
        {
            return null;
        }
    }

    public void Save(PauseUsage usage)
    {
        ArgumentNullException.ThrowIfNull(usage);
        ProtectedFile.Write(_path, JsonSerializer.SerializeToUtf8Bytes(usage), Entropy);
    }
}
