namespace Oversee.Core.Time;

/// <summary>
/// This workstation's timezone, named the way the server understands it.
/// </summary>
/// <remarks>
/// One place, because there were two and only one of them was right. Windows
/// names zones its own way — "GTB Standard Time" rather than
/// "Europe/Bucharest" — and the server validates against the IANA database, so
/// an unconverted name is refused. Enrolment converted it; every capture sent
/// the raw Windows name, and the server rejected all of them with a 400 while
/// heartbeats and policy polls kept working. Found by the first end-to-end run,
/// where captures reached the server and were refused one after another.
///
/// Read once and cached. The zone can change on a travelling laptop, but the
/// agent is restarted far more often than that, and a cached value cannot
/// disagree with itself halfway through a capture group.
/// </remarks>
public static class LocalTimezone
{
    /// <summary>
    /// The IANA name, or UTC when Windows offers nothing that converts.
    /// </summary>
    /// <remarks>
    /// UTC rather than the Windows name on failure, deliberately. A capture
    /// stamped UTC reads as visibly not local; one stamped with a name the
    /// server refuses does not arrive at all.
    /// </remarks>
    public static string IanaName { get; } = Resolve();

    private static string Resolve()
    {
        var local = TimeZoneInfo.Local;

        if (local.HasIanaId)
        {
            return local.Id;
        }

        return TimeZoneInfo.TryConvertWindowsIdToIanaId(local.Id, out var iana) ? iana : "UTC";
    }
}
