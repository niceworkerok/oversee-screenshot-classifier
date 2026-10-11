using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using Microsoft.Win32;
using Oversee.Core.Capture;
using Oversee.Core.Time;
using Oversee.Core.Upload;

namespace Oversee.Core.Hosting;

/// <summary>
/// What this workstation is, as the server needs to be told at enrolment.
/// </summary>
/// <remarks>
/// Deliberately the smallest set that does a job. The hostname and the display
/// layout are what a supervisor needs to recognise a device in a list; the
/// operating system and agent version are what an administrator needs when
/// something misbehaves. Nothing is gathered here that the person's own
/// Windows session does not already show them.
/// </remarks>
public static class MachineDescription
{
    /// <summary>
    /// Describe this machine, asking the screen source for the displays.
    /// </summary>
    public static DeviceDescription Of(IScreenSource screen, string registeredUsername = "")
    {
        ArgumentNullException.ThrowIfNull(screen);

        return new DeviceDescription(
            Hostname: Clip(Environment.MachineName, 200),
            MachineFingerprint: Fingerprint(),
            OsVersion: Clip(RuntimeInformation.OSDescription, 100),
            AgentVersion: Clip(Upload.AgentVersion.Current, 40),
            OsUsername: Clip($@"{Environment.UserDomainName}\{Environment.UserName}", 200),
            RegisteredUsername: Clip(registeredUsername, 100),
            DeviceTimezone: LocalTimezone.IanaName,
            Displays: screen.EnumerateDisplays());
    }

    /// <summary>
    /// A stable identifier for this machine, hashed.
    /// </summary>
    /// <remarks>
    /// Built from Windows' own MachineGuid, which survives reinstalling the
    /// agent and changing the computer's name. That matters because the
    /// alternative — keying on the hostname — would create a second device and
    /// split a person's history the first time IT renamed their laptop.
    ///
    /// Hashed rather than sent as it is. The server only needs it to be stable
    /// and unique, and MachineGuid is a value other software on the machine
    /// keys off, so there is no reason to copy it into another database. The
    /// label in the hash means this fingerprint cannot be matched against
    /// anybody else's hash of the same value.
    ///
    /// Falls back to the computer name when the registry cannot be read, which
    /// happens in a stripped-down session. Weaker — a rename then looks like a
    /// new machine — but an enrolment that fails outright is worse, and the
    /// prefix makes the weaker case visible in the database rather than silent.
    /// </remarks>
    public static string Fingerprint()
    {
        var guid = MachineGuid();
        var seed = guid ?? Environment.MachineName.ToUpperInvariant();
        var label = guid is null ? "oversee-device-fallback:" : "oversee-device:";

        var digest = SHA256.HashData(Encoding.UTF8.GetBytes(label + seed));
        var hex = Convert.ToHexStringLower(digest);

        return guid is null ? "fallback-" + hex : hex;
    }

    private static string? MachineGuid()
    {
        try
        {
            // The 64-bit view explicitly. A 32-bit process reading this under
            // WOW64 would otherwise be redirected and could get a different
            // value from the agent's own 64-bit build.
            using var local = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, RegistryView.Registry64);
            using var crypto = local.OpenSubKey(@"SOFTWARE\Microsoft\Cryptography");

            var value = crypto?.GetValue("MachineGuid") as string;
            return string.IsNullOrWhiteSpace(value) ? null : value.Trim();
        }
        catch (Exception exception) when (exception is System.Security.SecurityException
                                             or UnauthorizedAccessException
                                             or IOException)
        {
            return null;
        }
    }

    /// <summary>
    /// Trim to what the server will accept.
    /// </summary>
    /// <remarks>
    /// Clipped here rather than left to be refused. These are diagnostic
    /// fields, and an enrolment that failed because an OS description ran two
    /// characters long would be a baffling thing to debug on somebody's first
    /// day.
    /// </remarks>
    private static string Clip(string value, int limit) =>
        value.Length <= limit ? value : value[..limit];
}
