namespace Oversee.Core.Security;

/// <summary>
/// Where the device's credentials live between runs.
/// </summary>
/// <remarks>
/// A seam so the token manager can be tested without touching DPAPI or the
/// filesystem. The real implementation is
/// <see cref="DpapiCredentialStore"/>; the test double keeps the record in
/// memory.
/// </remarks>
public interface ICredentialStore
{
    /// <summary>Whether anything has been stored.</summary>
    bool Exists { get; }

    /// <summary>
    /// The stored credentials, or null if the agent has never enrolled.
    /// </summary>
    /// <exception cref="CredentialStoreException">
    /// Something is stored but cannot be read. Distinct from null on purpose:
    /// "never enrolled" and "enrolled but the record is unreadable" need
    /// different responses, and treating the second as the first would hide a
    /// tampering attempt behind a fresh enrolment.
    /// </exception>
    DeviceCredentials? Load();

    /// <summary>
    /// Replace the stored credentials. Must be atomic and must not widen who
    /// can read them.
    /// </summary>
    void Save(DeviceCredentials credentials);

    /// <summary>Discard them, on revocation or decommissioning.</summary>
    void Delete();
}

/// <summary>The stored credentials could not be read or written.</summary>
public sealed class CredentialStoreException : Exception
{
    public CredentialStoreException(string message)
        : base(message)
    {
    }

    public CredentialStoreException(string message, Exception inner)
        : base(message, inner)
    {
    }
}
