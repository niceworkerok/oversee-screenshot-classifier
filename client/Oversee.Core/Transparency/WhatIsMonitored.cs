using System.Globalization;
using Oversee.Core.Policy;

namespace Oversee.Core.Transparency;

/// <summary>One statement about what this agent does or does not do.</summary>
/// <param name="Text">A complete sentence, in plain language.</param>
/// <param name="IsCollected">
/// Whether this describes something collected. Separated so the window can
/// group the two lists rather than relying on the reader to parse each line.
/// </param>
public sealed record MonitoringFact(string Text, bool IsCollected);

/// <summary>
/// The plain-language account of what this agent collects.
/// </summary>
/// <remarks>
/// Built from the policy rather than written out as prose, and that is the
/// entire point of the class.
///
/// A hand-written explanation drifts. Somebody changes the capture interval or
/// the retention period or adds an application to the blocklist, and the
/// paragraph the monitored person reads keeps saying what used to be true. A
/// monitoring product whose disclosure is out of date is worse than one with
/// no disclosure, because the person believes something specific and wrong.
/// Deriving every sentence from the policy in force means the text cannot say
/// anything the agent is not actually doing.
///
/// The "not collected" half is fixed rather than derived, because those are
/// commitments about what the product will never do
/// (<c>specs/plan.md</c> §2.3, <c>specs/spec.md</c> §3) rather than settings
/// somebody can change. If one of them ever becomes configurable, it belongs
/// in the derived half and this comment is how you will know.
///
/// This is the text behind the tray menu's "What is monitored?" and part of
/// the disclosure window. It is not the disclosure itself — that wording is
/// the administrator's, served by the server and acknowledged by digest — it
/// is the agent's own account of its behaviour, which a person can check
/// against the notice they were asked to accept.
/// </remarks>
public static class WhatIsMonitored
{
    /// <summary>
    /// Everything this agent does, derived from the rules in force.
    /// </summary>
    public static IReadOnlyList<MonitoringFact> Collected(AgentPolicy policy)
    {
        ArgumentNullException.ThrowIfNull(policy);

        var facts = new List<MonitoringFact>
        {
            new(
                $"A picture of your screen is taken about every "
                + $"{Describe(policy.CaptureInterval)}, on every display.",
                IsCollected: true),
            new(
                "The name of the application in front and the title of its window are "
                + "recorded with each picture.",
                IsCollected: true),
            new(
                $"If you do not touch the keyboard or mouse for "
                + $"{Describe(policy.IdleThreshold)}, that time is recorded as idle rather "
                + "than as work.",
                IsCollected: true),
            new(
                "Times when your screen was locked, or when you paused monitoring, are "
                + "recorded as those things rather than left as gaps.",
                IsCollected: true),
            new(
                $"Pictures are deleted automatically after {policy.RetentionDays} days.",
                IsCollected: true),
            new(
                "Every time your supervisor opens one of your screenshots, that is recorded "
                + "with their name and the time.",
                IsCollected: true),
        };

        if (policy.BlockedProcesses.Count > 0)
        {
            facts.Add(new MonitoringFact(
                "No picture is taken while these applications are in front: "
                + $"{string.Join(", ", policy.BlockedProcesses)}. The moment is recorded as "
                + "skipped, without an image.",
                IsCollected: true));
        }

        if (policy.BlockedTitlePatterns.Count > 0)
        {
            facts.Add(new MonitoringFact(
                "No picture is taken while a window title matches: "
                + $"{string.Join(", ", policy.BlockedTitlePatterns)}.",
                IsCollected: true));
        }

        if (policy.PauseDailyBudgetMinutes > 0)
        {
            facts.Add(new MonitoringFact(
                $"You can pause monitoring for up to {policy.PauseMaxMinutes} minutes at a "
                + $"time, and {policy.PauseDailyBudgetMinutes} minutes a day in total. A "
                + "pause is recorded as a pause.",
                IsCollected: true));
        }

        return facts;
    }

    /// <summary>
    /// What this product will never do.
    /// </summary>
    /// <remarks>
    /// Commitments rather than settings, which is why they are not derived
    /// from the policy: there is no field an administrator could set to turn
    /// any of them on.
    /// </remarks>
    public static IReadOnlyList<MonitoringFact> NotCollected { get; } =
    [
        new("Your keystrokes are not recorded.", IsCollected: false),
        new("Your microphone and camera are never used.", IsCollected: false),
        new("The contents of your files, emails and messages are not read.", IsCollected: false),
        new("Your browsing history is not collected.", IsCollected: false),
        new("Nobody can take control of this machine through Oversee.", IsCollected: false),
        new(
            "There is no hidden mode. Whenever monitoring is running, the Oversee icon is in "
            + "your notification area, and the agent stops rather than run without it.",
            IsCollected: false),
        new(
            "No decision about you is made automatically. Oversee measures time; it does not "
            + "judge it.",
            IsCollected: false),
    ];

    /// <summary>
    /// Both halves, in the order they should be read.
    /// </summary>
    public static IReadOnlyList<MonitoringFact> All(AgentPolicy policy) =>
        [.. Collected(policy), .. NotCollected];

    /// <summary>
    /// A duration a person would say out loud.
    /// </summary>
    /// <remarks>
    /// "About every 5 minutes", not "every 300 seconds". The audience is
    /// somebody being told their screen is watched, and making them do
    /// arithmetic is a small unkindness in a document that is asking for their
    /// trust.
    /// </remarks>
    internal static string Describe(TimeSpan duration)
    {
        if (duration < TimeSpan.FromMinutes(1))
        {
            return Plural(duration.TotalSeconds, "second");
        }

        if (duration < TimeSpan.FromHours(1))
        {
            return Plural(duration.TotalMinutes, "minute");
        }

        return Plural(duration.TotalHours, "hour");
    }

    private static string Plural(double value, string unit)
    {
        var rounded = Math.Round(value, 1);
        var whole = Math.Abs(rounded - Math.Round(rounded)) < 0.05;
        var text = whole
            ? Math.Round(rounded).ToString("0", CultureInfo.InvariantCulture)
            : rounded.ToString("0.#", CultureInfo.InvariantCulture);

        return $"{text} {unit}{(whole && Math.Abs(Math.Round(rounded) - 1) < 0.001 ? "" : "s")}";
    }
}
