using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace Oversee.Core.Policy;

/// <summary>
/// The rules the agent runs under, exactly as the server served them.
/// </summary>
/// <remarks>
/// Every value the agent needs is here, and none of them has a default. That
/// is the whole design of this type rather than an oversight.
///
/// An agent that invented a value when one was missing would be monitoring on
/// terms nobody approved. Worse, the values it would invent are precisely the
/// ones a monitored person would want widened: a longer capture interval, a
/// smaller image, a shorter retention, an emptier blocklist. With no defaults
/// to fall back to there is nothing to widen *to* — the agent either holds a
/// policy the server served or it holds none and does not capture.
///
/// So this is a required-member record with no parameterless construction, and
/// a test asserts that every property is required. Adding a field with a
/// default would quietly reopen the hole.
/// </remarks>
public sealed record AgentPolicy
{
    /// <summary>Which version of the organization's rules this is.</summary>
    public required int PolicyVersion { get; init; }

    /// <summary>What the monitored person is shown and must acknowledge.</summary>
    public required string DisclosureText { get; init; }

    /// <summary>
    /// Digest of the wording. Consent is keyed on this rather than on the
    /// version, so a change to the notice requires a fresh acknowledgement
    /// while a change to an interval does not.
    /// </summary>
    public required string DisclosureSha256 { get; init; }

    public required int CaptureIntervalSeconds { get; init; }

    /// <summary>
    /// Random spread around the interval, so captures do not land on a
    /// predictable clock tick that somebody could arrange their day around.
    /// </summary>
    public required int IntervalJitterPct { get; init; }

    /// <summary>Floor on the gap between captures, whatever else triggers one.</summary>
    public required int MinCaptureGapSeconds { get; init; }

    /// <summary>How long without input counts as idle.</summary>
    public required int IdleThresholdSeconds { get; init; }

    /// <summary>How often to capture regardless of change, so a still day is still covered.</summary>
    public required int KeyframeIntervalSeconds { get; init; }

    /// <summary>Perceptual-hash distance below which two captures count as the same.</summary>
    public required int PhashDedupDistance { get; init; }

    public required int ImageLongEdgePx { get; init; }

    public required int WebpQuality { get; init; }

    public required int MaxImageBytes { get; init; }

    public required int MaxSpoolMb { get; init; }

    public required int MaxUploadKbps { get; init; }

    public required bool DeferOnMetered { get; init; }

    public required int HeartbeatIntervalSeconds { get; init; }

    public required int PolicyPollIntervalSeconds { get; init; }

    public required int PauseMaxMinutes { get; init; }

    public required int PauseDailyBudgetMinutes { get; init; }

    /// <summary>
    /// Applications never captured. An empty list is a decision the
    /// administrator made, not a default — which is why the agent must not
    /// substitute one.
    /// </summary>
    public required IReadOnlyList<string> BlockedProcesses { get; init; }

    /// <summary>Window-title patterns never captured.</summary>
    public required IReadOnlyList<string> BlockedTitlePatterns { get; init; }

    public required int RetentionDays { get; init; }

    // Every computed member below is excluded from serialisation, and
    // Fingerprint has to be: it is computed by serialising this record, so
    // including it would serialise itself forever. That is not hypothetical —
    // it aborted the whole test run with a stack overflow inside
    // JsonSerializer before the attribute was added. The rest are excluded
    // because they are derived from fields already present and would only
    // bloat the cache file.
    [JsonIgnore]
    public TimeSpan CaptureInterval => TimeSpan.FromSeconds(CaptureIntervalSeconds);

    [JsonIgnore]
    public TimeSpan IdleThreshold => TimeSpan.FromSeconds(IdleThresholdSeconds);

    [JsonIgnore]
    public TimeSpan HeartbeatInterval => TimeSpan.FromSeconds(HeartbeatIntervalSeconds);

    [JsonIgnore]
    public TimeSpan PolicyPollInterval => TimeSpan.FromSeconds(PolicyPollIntervalSeconds);

    [JsonIgnore]
    public long MaxSpoolBytes => (long)MaxSpoolMb * 1024 * 1024;

    /// <summary>
    /// Whether an application must never be captured under these rules.
    /// </summary>
    /// <remarks>
    /// Case-insensitive, because Windows process names are. Matched here rather
    /// than by each caller so there is one answer to the question.
    /// </remarks>
    public bool IsBlocked(string processName) =>
        BlockedProcesses.Any(
            blocked => string.Equals(blocked, processName, StringComparison.OrdinalIgnoreCase));

    /// <summary>
    /// A digest of every value in this policy.
    /// </summary>
    /// <remarks>
    /// Exists because the generated record equality is wrong for this type and
    /// wrong in a way that matters. Two policies with identical contents but
    /// separate <see cref="BlockedProcesses"/> instances compare unequal,
    /// because records compare reference-typed members by reference — so every
    /// poll would report the policy as changed, and anything keyed off that
    /// would re-fire forever.
    ///
    /// Computed from the serialised form rather than by listing the fields, so
    /// a field added later is included automatically. Listing them by hand is
    /// the version of this that silently stops covering a new value.
    /// </remarks>
    [JsonIgnore]
    public string Fingerprint
    {
        get
        {
            var json = JsonSerializer.SerializeToUtf8Bytes(this, FingerprintOptions);
            return Convert.ToHexStringLower(SHA256.HashData(json));
        }
    }

    /// <summary>
    /// Value equality, including the blocked lists.
    /// </summary>
    /// <remarks>
    /// Overridden rather than left to the record, for the reason described on
    /// <see cref="Fingerprint"/>. Leaving it would make "has the policy
    /// changed?" answer yes every time.
    /// </remarks>
    public bool Equals(AgentPolicy? other) =>
        other is not null
        && string.Equals(Fingerprint, other.Fingerprint, StringComparison.Ordinal);

    public override int GetHashCode() => Fingerprint.GetHashCode(StringComparison.Ordinal);

    /// <summary>
    /// Says nothing about the disclosure text, which can be long, or about
    /// anything a log does not need.
    /// </summary>
    public override string ToString() =>
        $"policy v{PolicyVersion}, capture every {CaptureIntervalSeconds}s, "
        + $"{BlockedProcesses.Count} blocked applications";

    // Declaration order is stable in System.Text.Json, so the serialised form
    // is deterministic and two equal policies produce the same bytes.
    private static readonly JsonSerializerOptions FingerprintOptions = new()
    {
        WriteIndented = false,
    };
}
