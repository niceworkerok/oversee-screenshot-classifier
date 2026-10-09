using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace Oversee.Core.Security;

/// <summary>
/// Keeps the device's credentials on disk, encrypted by Windows.
/// </summary>
/// <remarks>
/// The protection — DPAPI at machine scope, application entropy, a restrictive
/// ACL, an atomic replace — and what each layer is and is not worth, are
/// described on <see cref="ProtectedFile"/>. The short version is that this
/// makes casual extraction awkward and does not stop a local administrator;
/// the server's rotation and reuse detection is what makes a stolen credential
/// short-lived and its theft visible.
///
/// What this class adds on top is the serialisation, and clearing the
/// decrypted bytes afterwards.
/// </remarks>
public sealed class DpapiCredentialStore : ICredentialStore
{
    /// <summary>
    /// Fixed application entropy. Not a secret — see <see cref="ProtectedFile"/>.
    /// </summary>
    private static readonly byte[] Entropy =
        Encoding.UTF8.GetBytes("oversee.agent.device-credentials.v1");

    private static readonly JsonSerializerOptions SerializerOptions = new()
    {
        WriteIndented = false,
    };

    private readonly string _path;

    public DpapiCredentialStore(string directory)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(directory);

        Directory.CreateDirectory(directory);
        _path = Path.Combine(directory, "credentials.dat");
    }

    /// <summary>Where the encrypted record sits, for diagnostics.</summary>
    /// <remarks>Named FilePath rather than Path so it does not shadow
    /// System.IO.Path inside this class.</remarks>
    public string FilePath => _path;

    public bool Exists => File.Exists(_path);

    public DeviceCredentials? Load()
    {
        byte[]? plaintext;
        try
        {
            plaintext = ProtectedFile.Read(_path, Entropy);
        }
        catch (ProtectedFileException exception)
        {
            // Reported rather than swallowed: the device must enrol again, and
            // silently behaving like a fresh install would hide a credential
            // theft attempt behind it.
            throw new CredentialStoreException(
                $"The stored credentials could not be read. The device must enrol again. "
                + $"({exception.Message})",
                exception);
        }

        if (plaintext is null)
        {
            return null;
        }

        try
        {
            return JsonSerializer.Deserialize<DeviceCredentials>(plaintext, SerializerOptions)
                ?? throw new CredentialStoreException(
                    $"The credentials at {_path} decrypted to nothing.");
        }
        catch (JsonException exception)
        {
            throw new CredentialStoreException(
                $"The credentials at {_path} are not in a shape this agent understands.",
                exception);
        }
        finally
        {
            // The decrypted bytes held the refresh token. Cleared rather than
            // left for the garbage collector to hand to whatever allocates
            // next, or to a crash dump.
            CryptographicOperations.ZeroMemory(plaintext);
        }
    }

    public void Save(DeviceCredentials credentials)
    {
        ArgumentNullException.ThrowIfNull(credentials);

        var plaintext = JsonSerializer.SerializeToUtf8Bytes(credentials, SerializerOptions);
        try
        {
            ProtectedFile.Write(_path, plaintext, Entropy);
        }
        catch (ProtectedFileException exception)
        {
            throw new CredentialStoreException(exception.Message, exception);
        }
        finally
        {
            CryptographicOperations.ZeroMemory(plaintext);
        }
    }

    public void Delete() => ProtectedFile.Delete(_path);
}
