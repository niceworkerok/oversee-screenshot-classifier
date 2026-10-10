using Microsoft.Win32;
using Oversee.Core.Transparency;

namespace Oversee.Agent.Tests;

/// <summary>
/// Whether the indicator ends up on the taskbar or in the overflow flyout.
/// </summary>
/// <remarks>
/// This exists because of something found by running the agent and then
/// looking at the taskbar: Windows 11 hides a new notification-area icon in
/// the overflow flyout by default, while <c>NotifyIcon.Visible</c> reports true
/// the whole time. For a product whose central claim is that monitoring is
/// visible, an indicator behind a chevron is not good enough.
///
/// These tests write to the real <c>HKCU\Control Panel\NotifyIconSettings</c>,
/// because the value of the code is entirely in whether it reads and writes
/// that key correctly and a fake registry would prove nothing. They create an
/// entry for an executable path that does not exist, assert against it, and
/// delete it. Explorer ignores an entry whose executable is absent, so nothing
/// the person sees changes.
/// </remarks>
public class IndicatorPromotionTests : IDisposable
{
    private const string SettingsPath = @"Control Panel\NotifyIconSettings";

    private readonly string _subkey = "OverseeTest" + Guid.NewGuid().ToString("N");
    private readonly string _executable =
        @"C:\does-not-exist\oversee-test-" + Guid.NewGuid().ToString("N") + ".exe";

    [Fact]
    public void Promotes_an_icon_Windows_had_hidden()
    {
        WriteEntry(isPromoted: 0);

        var result = IndicatorPromotion.Promote(_executable);

        Assert.Equal(IndicatorPromotion.Result.Promoted, result);
        Assert.Equal(1, ReadPromotion());
    }

    [Fact]
    public void Adds_the_preference_when_Windows_has_not_recorded_one()
    {
        // Explorer writes the subkey with no IsPromoted value at all for an
        // icon it has decided to hide. Absent has to be treated as hidden, not
        // as "leave it alone", or the common case would never be fixed.
        WriteEntry(isPromoted: null);

        Assert.Equal(IndicatorPromotion.Result.Promoted, IndicatorPromotion.Promote(_executable));
        Assert.Equal(1, ReadPromotion());
    }

    [Fact]
    public void Leaves_an_already_visible_icon_alone()
    {
        WriteEntry(isPromoted: 1);

        // Reported as unchanged rather than written again, so a log line saying
        // the indicator was promoted means something actually moved.
        Assert.Equal(IndicatorPromotion.Result.AlreadyPromoted, IndicatorPromotion.Promote(_executable));
        Assert.Equal(1, ReadPromotion());
    }

    [Fact]
    public void Touches_nothing_when_Windows_has_never_seen_the_agent()
    {
        // The first run of a freshly installed agent. Explorer has no entry
        // yet, so there is nothing to promote and nothing to report as an
        // error — the run after this one will find the entry and fix it.
        var result = IndicatorPromotion.Promote(_executable);

        Assert.Equal(IndicatorPromotion.Result.NotRegisteredYet, result);
    }

    [Fact]
    public void Does_not_touch_another_programs_icon()
    {
        // The agent walks every entry under a key shared by every application
        // on the machine, matching on the executable path. Promoting somebody
        // else's icon would be a rude and baffling side effect.
        WriteEntry(isPromoted: 0);

        IndicatorPromotion.Promote(@"C:\some-other-program\other.exe");

        Assert.Equal(0, ReadPromotion());
    }

    [Fact]
    public void Each_outcome_says_something_a_person_can_act_on()
    {
        foreach (var result in Enum.GetValues<IndicatorPromotion.Result>())
        {
            Assert.NotEmpty(IndicatorPromotion.Describe(result));
        }
    }

    private void WriteEntry(int? isPromoted)
    {
        using var settings = Registry.CurrentUser.CreateSubKey(SettingsPath);
        using var entry = settings.CreateSubKey(_subkey);

        entry.SetValue("ExecutablePath", _executable, RegistryValueKind.String);

        if (isPromoted is not null)
        {
            entry.SetValue("IsPromoted", isPromoted.Value, RegistryValueKind.DWord);
        }
    }

    private int? ReadPromotion()
    {
        using var settings = Registry.CurrentUser.OpenSubKey(SettingsPath);
        using var entry = settings?.OpenSubKey(_subkey);

        return entry?.GetValue("IsPromoted") as int?;
    }

    public void Dispose()
    {
        using var settings = Registry.CurrentUser.OpenSubKey(SettingsPath, writable: true);

        try
        {
            settings?.DeleteSubKeyTree(_subkey, throwOnMissingSubKey: false);
        }
        catch (Exception exception) when (exception is UnauthorizedAccessException
                                             or System.Security.SecurityException)
        {
            // Nothing to be done, and failing a test over cleanup would hide
            // whatever it actually proved.
        }

        GC.SuppressFinalize(this);
    }
}
