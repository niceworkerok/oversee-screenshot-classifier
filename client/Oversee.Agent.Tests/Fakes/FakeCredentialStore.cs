using Oversee.Core.Security;

namespace Oversee.Agent.Tests.Fakes;

/// <summary>
/// A credential store that keeps the record in memory.
/// </summary>
/// <remarks>
/// So the token manager can be tested without DPAPI or the filesystem. The
/// real store has its own tests; this one exists to let the manager's logic be
/// exercised, including the cases where saving fails.
/// </remarks>
internal sealed class FakeCredentialStore : ICredentialStore
{
    private DeviceCredentials? _credentials;

    public FakeCredentialStore(DeviceCredentials? initial = null) => _credentials = initial;

    public bool Exists => _credentials is not null;

    /// <summary>How many times the record has been written.</summary>
    public int SaveCount { get; private set; }

    /// <summary>How many times it has been read from "disk".</summary>
    public int LoadCount { get; private set; }

    public bool Deleted { get; private set; }

    /// <summary>Set to make the next load fail, as a tampered file would.</summary>
    public CredentialStoreException? LoadFailure { get; set; }

    /// <summary>Set to make saving fail, as a full or locked disk would.</summary>
    public Exception? SaveFailure { get; set; }

    public DeviceCredentials? Load()
    {
        LoadCount++;
        if (LoadFailure is not null)
        {
            throw LoadFailure;
        }

        return _credentials;
    }

    public void Save(DeviceCredentials credentials)
    {
        if (SaveFailure is not null)
        {
            throw SaveFailure;
        }

        SaveCount++;
        _credentials = credentials;
    }

    public void Delete()
    {
        Deleted = true;
        _credentials = null;
    }
}
