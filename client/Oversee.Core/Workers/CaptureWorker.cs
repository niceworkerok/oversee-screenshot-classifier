using Microsoft.Extensions.Logging;
using Oversee.Core.Activity;
using Oversee.Core.Capture;
using Oversee.Core.Policy;
using Oversee.Core.Spool;
using Oversee.Core.Time;
using Oversee.Core.Transparency;

namespace Oversee.Core.Workers;

/// <summary>
/// Takes screenshots on an interval and writes them to the spool.
/// </summary>
/// <remarks>
/// Nothing reaches the network from here. Every capture is written to the
/// spool and the uploader takes it from there, which is what makes a dropped
/// connection cost nothing (<c>specs/spec.md</c> FR-U1).
///
/// Three gates stand in front of every capture, and the order matters.
///
/// The monitoring gate first: no consent, no visible indicator, or
/// withdrawn, and nothing is taken at all. A missing indicator stops the whole
/// agent rather than skipping the capture.
///
/// Then the blocklist — the only thing that now stops a capture being taken.
/// A blocked application in the foreground produces a row with no image,
/// not a missing row — so the timeline shows "skipped because
/// of a privacy rule" rather than a hole a reviewer would read as absence
/// (<c>specs/constitution.md</c> P3). The screenshot is never taken, rather
/// than taken and discarded: the bytes of somebody's password manager should
/// not exist in this process even briefly.
///
/// Then the blank check, per display, after capture. A powered-down monitor or
/// a protected surface comes back as a uniform rectangle, and uploading it
/// would show a reviewer something they could not interpret.
/// </remarks>
internal sealed class CaptureWorker(
    IScreenSource screens,
    IImageEncoder encoder,
    IForegroundWatcher foreground,
    MonitoringGate gate,
    PolicyClient policy,
    SpoolStore spool,
    IClock clock,
    ILogger<CaptureWorker> logger) : AgentWorker(logger)
{
    private readonly Random _jitter = new();

    protected override string WorkerName => nameof(CaptureWorker);

    /// <summary>How many capture moments have been spooled. For tests.</summary>
    internal int MomentsCaptured { get; private set; }

    protected override async Task RunAsync(CancellationToken stoppingToken)
    {
        while (!stoppingToken.IsCancellationRequested)
        {
            // Waited before the first capture, not after. A fresh agent that
            // fired the instant it started would catch the person mid-setup,
            // before they had read anything.
            await clock.Delay(NextInterval(), stoppingToken).ConfigureAwait(false);

            try
            {
                await CaptureOnceAsync(stoppingToken).ConfigureAwait(false);
            }
            catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested)
            {
                throw;
            }
            catch (Exception exception)
            {
                // One bad capture must not end the loop. A display unplugged
                // mid-grab, a transient encoder failure, a locked spool file:
                // none of them is a reason to stop monitoring for the rest of
                // the day.
                Logger.LogWarning(exception, "A capture failed; continuing");
            }
        }
    }

    internal async Task CaptureOnceAsync(CancellationToken cancellationToken)
    {
        var decision = gate.MayCapture();
        if (!decision.IsAllowed)
        {
            if (decision.IsFatal)
            {
                // The indicator is gone. Stopping is the only honest response,
                // and it is the host's job, so this surfaces rather than
                // looping.
                throw new IndicatorUnavailableException(decision.Reason);
            }

            return;
        }

        var rules = policy.Current;
        var groupId = Guid.CreateVersion7(clock.UtcNow);
        var window = foreground.Current();

        var suppression = SuppressionFor(rules, window);
        if (suppression is not null)
        {
            // No screenshot is taken. The row records that the moment happened
            // and why there is no picture.
            spool.AddSuppressed(
                groupId,
                clock.UtcNow,
                reason: "interval",
                suppressed: suppression,
                deviceTimezone: LocalTimezone.IanaName,
                foregroundProcess: window?.ProcessName ?? string.Empty);

            MomentsCaptured++;
            Logger.LogDebug(
                "Capture skipped ({Suppression}); foreground was {Process}",
                suppression,
                window?.ProcessName ?? "unreadable");
            return;
        }

        var displays = screens.EnumerateDisplays();
        var stored = 0;

        foreach (var display in displays)
        {
            cancellationToken.ThrowIfCancellationRequested();

            CapturedFrame frame;
            try
            {
                frame = await screens.CaptureAsync(display, cancellationToken).ConfigureAwait(false);
            }
            catch (ScreenCaptureException failure)
            {
                // A monitor unplugged mid-capture is not a bug. The other
                // displays still make a moment worth having.
                Logger.LogInformation("Display {Index} could not be captured: {Reason}",
                    display.Index, failure.Message);
                continue;
            }

            if (BlankFrameDetector.IsBlank(frame))
            {
                Logger.LogDebug("Display {Index} came back blank; discarded", display.Index);
                continue;
            }

            var encoded = encoder.Encode(frame, rules.ImageLongEdgePx, rules.WebpQuality);

            spool.Add(
                groupId,
                display.Index,
                encoded,
                frame.CapturedAt,
                reason: "interval",
                deviceTimezone: LocalTimezone.IanaName,
                displayCount: displays.Count,
                isForegroundDisplay: display.IsPrimary,
                foregroundProcess: window?.ProcessName ?? string.Empty,
                foregroundTitle: window?.WindowTitle ?? string.Empty);

            stored++;
        }

        if (stored == 0)
        {
            // Every display failed or came back blank. Recorded rather than
            // passed over, so the minute is still on the record with a reason
            // attached to it.
            //
            // "locked" when the agent could not read the foreground, which is
            // what a locked workstation looks like from inside the user's
            // session: the secure desktop is the input desktop, and a process
            // here cannot photograph it. "secure_desktop" otherwise, meaning
            // the screen was readable but every display came back empty.
            var blind = window is null || !window.IsKnown;

            spool.AddSuppressed(
                groupId,
                clock.UtcNow,
                reason: "interval",
                suppressed: blind ? "locked" : "secure_desktop",
                deviceTimezone: LocalTimezone.IanaName,
                foregroundProcess: window?.ProcessName ?? string.Empty);
        }

        MomentsCaptured++;
        spool.EnforceQuota(rules.MaxSpoolBytes);
    }

    /// <summary>
    /// Why this moment must not be photographed, or null to go ahead.
    /// </summary>
    /// <remarks>
    /// Only an administrator's blocklist stops a capture now. An unreadable
    /// foreground used to stop one too, on the reasoning that photographing
    /// something the agent cannot identify is the wrong way to resolve doubt.
    /// The rule changed on 2026-10-11: every minute is attempted, and a
    /// moment with no usable picture is recorded with the reason instead.
    ///
    /// The distinction in that reason matters to whoever reads the timeline.
    /// The blocklist means a rule an administrator wrote matched a named
    /// application. Locked means the agent was blind. Reporting the first
    /// when the second happened tells a reviewer a privacy rule applied when
    /// nothing of the kind did — found when every moment of an end-to-end run
    /// came back as "blocklist" on a machine with nothing in focus.
    /// </remarks>
    private static string? SuppressionFor(AgentPolicy rules, ForegroundWindow? window)
    {
        if (window is null || !window.IsKnown)
        {
            // Not a reason to skip any more. The agent used to refuse to
            // photograph a moment it could not identify; the rule now is that
            // every minute is attempted, so this falls through and the
            // capture itself decides whether there was anything to see.
            return null;
        }

        if (rules.IsBlocked(window.ProcessName))
        {
            return "blocklist";
        }

        return rules.BlockedTitlePatterns.Any(pattern => MatchesTitle(pattern, window.WindowTitle))
            ? "blocklist"
            : null;
    }

    /// <summary>
    /// Whether a window title matches a blocklist pattern.
    /// </summary>
    /// <remarks>
    /// Shell-style wildcards rather than regular expressions, because an
    /// administrator types these into a form and <c>*password*</c> is what
    /// they will reach for. Case-insensitive, since a rule that missed
    /// "Password" because it said "password" would be a privacy failure
    /// rather than a cosmetic one.
    /// </remarks>
    internal static bool MatchesTitle(string pattern, string title)
    {
        if (string.IsNullOrEmpty(pattern))
        {
            return false;
        }

        var parts = pattern.Split('*');
        var position = 0;

        for (var index = 0; index < parts.Length; index++)
        {
            var part = parts[index];
            if (part.Length == 0)
            {
                continue;
            }

            var found = title.IndexOf(part, position, StringComparison.OrdinalIgnoreCase);
            if (found < 0)
            {
                return false;
            }

            // An anchored segment — before the first star or after the last —
            // has to sit at the very start or end, or "*password*" and
            // "password" would mean the same thing.
            if (index == 0 && !pattern.StartsWith('*') && found != 0)
            {
                return false;
            }

            position = found + part.Length;
        }

        if (!pattern.EndsWith('*') && parts[^1].Length > 0 && position != title.Length)
        {
            return false;
        }

        return true;
    }

    /// <summary>
    /// The wait until the next capture, spread around the configured
    /// interval.
    /// </summary>
    /// <remarks>
    /// Jittered so captures do not land on a predictable clock tick. Without
    /// it somebody could learn that pictures happen on the minute and arrange
    /// their day around the gaps, which would make the record a description of
    /// their timing rather than their work.
    /// </remarks>
    private TimeSpan NextInterval()
    {
        if (!policy.HasPolicy)
        {
            // No approved rules, so no interval to follow. Checked again
            // shortly rather than guessed at.
            return TimeSpan.FromSeconds(30);
        }

        var rules = policy.Current;
        var baseInterval = rules.CaptureInterval;
        var spread = baseInterval * (rules.IntervalJitterPct / 100.0);
        var offset = ((_jitter.NextDouble() * 2) - 1) * spread.TotalMilliseconds;

        var interval = baseInterval + TimeSpan.FromMilliseconds(offset);
        var floor = TimeSpan.FromSeconds(rules.MinCaptureGapSeconds);

        return interval < floor ? floor : interval;
    }
}
