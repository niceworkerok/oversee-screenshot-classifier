using System.IO;
using Microsoft.Win32;

namespace Oversee.Core.Transparency;

/// <summary>
/// Asks Windows to keep the monitoring indicator on the taskbar rather than in
/// the overflow flyout.
/// </summary>
/// <remarks>
/// This exists because of something found by running the agent and then looking
/// at the taskbar. Windows 11 puts a new notification-area icon into the hidden
/// overflow flyout by default, and <c>NotifyIcon.Visible</c> reports true the
/// whole time — so the agent believed its indicator was on screen while the
/// person would have had to click a chevron to find it. For a product whose
/// central claim is that monitoring is visible, that default is wrong.
///
/// Windows keeps the preference under
/// <c>HKCU\Control Panel\NotifyIconSettings</c>, one subkey per icon, with an
/// <c>IsPromoted</c> value meaning "show it on the taskbar". The subkey name is
/// a hash Explorer computes and is not documented, so the icon is found by its
/// <c>ExecutablePath</c> value instead.
///
/// Two honest limits. The key only exists once Explorer has seen the icon, so
/// the very first run usually finds nothing and the run after it promotes the
/// icon — which is why this is called on every startup rather than at install
/// time. And a person can move the icon back; Windows offers no way to detect
/// that, so this re-asserts the preference each time the agent starts. That is
/// deliberate: the indicator is the one thing in this product that is not
/// optional, and the alternative is monitoring somebody who cannot see that it
/// is happening.
///
/// Best effort throughout. A registry this cannot write is a cosmetic failure,
/// not a reason to refuse to run, and the gate's own check is unaffected.
/// </remarks>
public static class IndicatorPromotion
{
    private const string SettingsPath = @"Control Panel\NotifyIconSettings";

    /// <summary>What a promotion attempt did, for the log and for a test.</summary>
    public enum Result
    {
        /// <summary>Explorer has no entry for this executable yet.</summary>
        NotRegisteredYet = 0,

        /// <summary>It was already set to show on the taskbar.</summary>
        AlreadyPromoted = 1,

        /// <summary>Changed from hidden to shown.</summary>
        Promoted = 2,

        /// <summary>The registry could not be read or written.</summary>
        Unavailable = 3,
    }

    /// <summary>
    /// Promote every notification-area entry belonging to this executable.
    /// </summary>
    public static Result Promote(string executablePath)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(executablePath);

        try
        {
            using var settings = Registry.CurrentUser.OpenSubKey(SettingsPath, writable: true);
            if (settings is null)
            {
                return Result.NotRegisteredYet;
            }

            var outcome = Result.NotRegisteredYet;

            foreach (var name in settings.GetSubKeyNames())
            {
                using var entry = settings.OpenSubKey(name, writable: true);
                if (entry is null)
                {
                    continue;
                }

                if (entry.GetValue("ExecutablePath") is not string path
                    || !path.Equals(executablePath, StringComparison.OrdinalIgnoreCase))
                {
                    continue;
                }

                // Compared before writing, so a log line saying "promoted"
                // means something actually changed. Reading one value is
                // cheaper than a write that Explorer then has to notice.
                if (entry.GetValue("IsPromoted") is int promoted && promoted == 1)
                {
                    outcome = Result.AlreadyPromoted;
                    continue;
                }

                entry.SetValue("IsPromoted", 1, RegistryValueKind.DWord);
                outcome = Result.Promoted;
            }

            return outcome;
        }
        catch (Exception exception) when (exception is System.Security.SecurityException
                                             or UnauthorizedAccessException
                                             or IOException)
        {
            return Result.Unavailable;
        }
    }

    /// <summary>A sentence for the log, since the outcomes mean different things.</summary>
    public static string Describe(Result result) => result switch
    {
        Result.Promoted =>
            "The monitoring indicator was moved out of the taskbar overflow and onto the "
            + "taskbar.",
        Result.AlreadyPromoted =>
            "The monitoring indicator is already shown on the taskbar.",
        Result.NotRegisteredYet =>
            "Windows has no taskbar preference for this agent yet, so the indicator may be in "
            + "the overflow flyout until the next restart.",
        _ =>
            "The taskbar preference for the monitoring indicator could not be read, so the "
            + "indicator may be in the overflow flyout.",
    };
}
