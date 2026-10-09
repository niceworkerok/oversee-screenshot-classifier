using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Text.Json;

namespace Oversee.Core.Security;

/// <summary>
/// Keeps the device's credentials on disk, encrypted by Windows.
/// </summary>
/// <remarks>
/// DPAPI at machine scope, plus application entropy, plus a restrictive file
/// ACL. Three layers, and it is worth being plain about what each one actually
/// buys, because the honest answer is less than it looks.
///
/// Machine scope rather than user scope so the agent keeps working when the
/// user profile is not loaded — a service start before anyone signs in, a
/// password reset, a roaming profile that failed to mount. The cost is that
/// machine scope can be unprotected by anything running on the box, so the ACL
/// is what restricts it to Administrators and SYSTEM, and the ACL is doing the
/// real work.
///
/// The application entropy is not a secret. It lives in this assembly, so
/// anybody who can read the binary can read it. What it buys is that a
/// process which merely happens to read the file cannot call Unprotect on the
/// bytes and succeed; it has to be written against Oversee specifically. That
/// raises the bar from accident to intent, which is worth a few lines.
///
/// And the limitation that matters: on a workstation where the monitored
/// person is a local administrator — which, for the developers this product
/// watches, is usual — none of this keeps the credential from them. They can
/// read the file and call Unprotect. No local storage can do better; a secret
/// on a machine its owner controls is not a secret.
///
/// That is why the real defence is on the server. Credentials rotate on every
/// use and a second presentation of one revokes the device, so a stolen
/// credential is short-lived and its theft is detectable. This store makes
/// casual extraction awkward; the server makes successful extraction visible.
/// </remarks>
public sealed class DpapiCredentialStore : ICredentialStore
{
    /// <summary>
    /// Fixed application entropy. Not a secret — see the class remarks.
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
        if (!File.Exists(_path))
        {
            return null;
        }

        byte[] plaintext;
        try
        {
            plaintext = ProtectedData.Unprotect(
                File.ReadAllBytes(_path),
                Entropy,
                DataProtectionScope.LocalMachine);
        }
        catch (CryptographicException exception)
        {
            // The usual cause is the file having been copied from another
            // machine, since machine-scope DPAPI is bound to this one. Reported
            // rather than swallowed: the agent must enrol again, and silently
            // behaving like a fresh install would hide a credential theft
            // attempt.
            throw new CredentialStoreException(
                $"The credentials at {_path} could not be decrypted on this machine. "
                + "The device must enrol again.",
                exception);
        }
        catch (IOException exception)
        {
            throw new CredentialStoreException(
                $"The credentials at {_path} could not be read.",
                exception);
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
            var ciphertext = ProtectedData.Protect(
                plaintext,
                Entropy,
                DataProtectionScope.LocalMachine);

            WriteAtomically(ciphertext);
        }
        finally
        {
            CryptographicOperations.ZeroMemory(plaintext);
        }
    }

    public void Delete()
    {
        try
        {
            File.Delete(_path);
        }
        catch (IOException)
        {
            // Already gone, or held open. Either way there is nothing useful to
            // do: the caller is discarding credentials it has decided not to
            // use.
        }
    }

    /// <summary>
    /// Write to a scratch file, lock it down, then move it into place.
    /// </summary>
    /// <remarks>
    /// Atomic because a half-written credential file is worse than no file: the
    /// agent would fail to decrypt, conclude it must re-enrol, and the old
    /// refresh token — still valid — would be gone. Replace is atomic within a
    /// volume, so a crash leaves either the previous record or the new one.
    ///
    /// The ACL goes on before the move, so the file is never briefly readable
    /// at its final path with default permissions.
    /// </remarks>
    private void WriteAtomically(byte[] ciphertext)
    {
        var scratch = _path + ".new";

        try
        {
            File.WriteAllBytes(scratch, ciphertext);
            Restrict(scratch);

            // Replace needs the destination to exist; Move handles the first
            // write.
            if (File.Exists(_path))
            {
                File.Replace(scratch, _path, destinationBackupFileName: null);
            }
            else
            {
                File.Move(scratch, _path);
            }
        }
        catch
        {
            try
            {
                File.Delete(scratch);
            }
            catch (IOException)
            {
                // Leaving a scratch file is untidy; failing the save twice is
                // worse.
            }

            throw;
        }
    }

    /// <summary>
    /// Remove inherited access and allow only SYSTEM and Administrators.
    /// </summary>
    /// <remarks>
    /// This is the layer that actually restricts machine-scope DPAPI, since
    /// DPAPI itself will unprotect for anybody on the machine. Inheritance is
    /// switched off rather than added to, because the parent directory may well
    /// grant Users read access and adding a rule would not take that away.
    ///
    /// A failure here is reported rather than ignored. Writing a credential and
    /// leaving it world-readable would be the kind of quiet mistake this whole
    /// class exists to avoid.
    /// </remarks>
    private static void Restrict(string path)
    {
        var file = new FileInfo(path);
        var security = new FileSecurity();

        security.SetAccessRuleProtection(isProtected: true, preserveInheritance: false);

        foreach (var identity in new[]
        {
            new SecurityIdentifier(WellKnownSidType.LocalSystemSid, null),
            new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null),
        })
        {
            security.AddAccessRule(new FileSystemAccessRule(
                identity,
                FileSystemRights.FullControl,
                AccessControlType.Allow));
        }

        try
        {
            file.SetAccessControl(security);
        }
        catch (UnauthorizedAccessException exception)
        {
            throw new CredentialStoreException(
                $"The credentials at {path} were written but could not be locked down, so "
                + "they may be readable by other accounts on this machine.",
                exception);
        }
        catch (PlatformNotSupportedException exception)
        {
            throw new CredentialStoreException(
                "File permissions cannot be set on this platform, so credentials cannot be "
                + "stored safely.",
                exception);
        }
    }
}
