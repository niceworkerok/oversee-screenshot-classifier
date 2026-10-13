using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;

namespace Oversee.Core.Security;

/// <summary>
/// Reads and writes a file that other accounts on the machine should not.
/// </summary>
/// <remarks>
/// Shared by the credential store and the policy cache, which need the same
/// three things and for related reasons: DPAPI at machine scope, a restrictive
/// ACL, and an atomic replace.
///
/// What each layer buys is worth stating once, here, rather than being
/// re-argued at each call site.
///
/// Machine scope rather than user scope, so the agent keeps working when the
/// user profile is not loaded — a service start before anyone signs in, a
/// password reset, a roaming profile that failed to mount. The cost is that
/// machine-scope DPAPI will unprotect for anything running on the box, which
/// is why the ACL is what actually restricts access and why it switches
/// inheritance off rather than adding a rule: the parent directory probably
/// grants Users read access, and adding to that does not take it away.
///
/// The entropy each caller passes is not a secret. It lives in the assembly,
/// so anyone who can read the binary can read it. What it buys is that a
/// process which merely happens to read the file cannot call Unprotect and
/// succeed — it has to be written against Oversee specifically, which raises
/// the bar from accident to intent.
///
/// And the limit that matters: on a workstation where the monitored person is
/// a local administrator — usual for the developers this product watches —
/// none of this keeps them out. They can read the file and call Unprotect, and
/// they can write a forged one. No local storage can do better. The defences
/// that do work are elsewhere: credentials rotate and their reuse is detected
/// server-side, and a tampered policy cache is overwritten by the next
/// successful poll.
/// </remarks>
internal static class ProtectedFile
{
    /// <summary>
    /// Encrypt and write, atomically, locked down before it is visible.
    /// </summary>
    /// <remarks>
    /// Atomic because a half-written file is worse than none in both of the
    /// cases this serves: a truncated credential makes the agent re-enrol and
    /// throws away a valid refresh token, and a truncated policy makes it
    /// unable to run under rules it was given.
    ///
    /// The ACL goes on the scratch file, before the move, so the final path is
    /// never briefly readable with inherited permissions.
    /// </remarks>
    public static void Write(string path, byte[] plaintext, byte[] entropy)
    {
        var scratch = path + ".new";

        try
        {
            File.WriteAllBytes(
                scratch,
                ProtectedData.Protect(plaintext, entropy, DataProtectionScope.LocalMachine));
            Restrict(scratch);

            // Replace needs the destination to exist; Move handles the first
            // write.
            if (File.Exists(path))
            {
                File.Replace(scratch, path, destinationBackupFileName: null);
            }
            else
            {
                File.Move(scratch, path);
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
                // Leaving a scratch file is untidy; failing the write twice is
                // worse.
            }

            throw;
        }
    }

    /// <summary>
    /// Read and decrypt, or null if the file is not there.
    /// </summary>
    /// <remarks>
    /// The caller owns clearing the returned buffer. It is left to them
    /// because only they know whether what it holds is sensitive.
    /// </remarks>
    /// <exception cref="ProtectedFileException">
    /// Present but unreadable. Distinct from absent on purpose: "never written"
    /// and "written but corrupt or from another machine" need different
    /// responses, and treating the second as the first would hide tampering
    /// behind a fresh start.
    /// </exception>
    public static byte[]? Read(string path, byte[] entropy)
    {
        if (!File.Exists(path))
        {
            return null;
        }

        try
        {
            return ProtectedData.Unprotect(
                File.ReadAllBytes(path),
                entropy,
                DataProtectionScope.LocalMachine);
        }
        catch (CryptographicException exception)
        {
            // Usually the file having been copied from another machine, since
            // machine-scope DPAPI is bound to this one. Also what a clumsy
            // tampering attempt looks like.
            throw new ProtectedFileException(
                $"{path} could not be decrypted on this machine.",
                exception);
        }
        catch (IOException exception)
        {
            throw new ProtectedFileException($"{path} could not be read.", exception);
        }
    }

    public static void Delete(string path)
    {
        try
        {
            File.Delete(path);
        }
        catch (IOException)
        {
            // Already gone, or held open. The caller is discarding something it
            // has decided not to use either way.
        }
    }

    /// <summary>
    /// Allow SYSTEM and Administrators full control, and the interactive user
    /// read and write, with no inheritance.
    /// </summary>
    /// <remarks>
    /// INTERACTIVE (S-1-5-4) is here because the keeper launches the agent in
    /// the signed-in person's session so its tray indicator shows, which means
    /// the process runs as that person — an ordinary user, not an admin. Without
    /// a rule for them, a developer who is not a local administrator cannot read
    /// the token the agent just wrote, so the agent re-enrols every run and
    /// never authenticates. It was working only on the owner's own machine,
    /// where the agent runs as the built-in Administrator.
    ///
    /// The cost is that the signed-in person can now read and decrypt these
    /// files — their device token and cached policy. That is a real loss, but a
    /// small one and one this design had already half-conceded: machine-scope
    /// DPAPI unprotects for anything on the box, the note above records that a
    /// local-admin developer was never kept out, and a standard user still
    /// cannot stop the SYSTEM keeper. A forged policy cache is overwritten by
    /// the next successful poll; a copied token is usable until the device is
    /// withdrawn.
    /// </remarks>
    private static void Restrict(string path)
    {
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

        // The signed-in user the agent runs as. Modify, not FullControl, so
        // they cannot hand access to anyone else by rewriting the ACL.
        security.AddAccessRule(new FileSystemAccessRule(
            new SecurityIdentifier(WellKnownSidType.InteractiveSid, null),
            FileSystemRights.Modify,
            AccessControlType.Allow));

        try
        {
            new FileInfo(path).SetAccessControl(security);
        }
        catch (UnauthorizedAccessException exception)
        {
            // Reported rather than ignored. Writing the file and leaving it
            // readable by every account would be the quiet mistake this whole
            // class exists to avoid.
            throw new ProtectedFileException(
                $"{path} was written but could not be locked down, so it may be readable "
                + "by other accounts on this machine.",
                exception);
        }
        catch (PlatformNotSupportedException exception)
        {
            throw new ProtectedFileException(
                "File permissions cannot be set on this platform.",
                exception);
        }
    }
}

/// <summary>A protected file could not be read or written.</summary>
public sealed class ProtectedFileException : Exception
{
    public ProtectedFileException(string message)
        : base(message)
    {
    }

    public ProtectedFileException(string message, Exception inner)
        : base(message, inner)
    {
    }
}
