using Oversee.Core.Activity;

namespace Oversee.Agent.Tests;

/// <summary>
/// The state machine that turns observations into reported time.
/// </summary>
/// <remarks>
/// This is where a reported day is either honest or not, so the tests are
/// written as claims about somebody's day rather than about method calls. The
/// property that matters most is in <see cref="AScriptedHour"/>: the durations
/// have to add up to the elapsed time, because a total that does not is a total
/// nobody can defend to the person it describes.
/// </remarks>
public class IntervalBuilderTests
{
    private static readonly DateTimeOffset NineAm = new(2026, 10, 8, 9, 0, 0, TimeSpan.Zero);
    private static readonly TimeSpan IdleThreshold = TimeSpan.FromMinutes(5);

    private static ActivitySample Working(
        DateTimeOffset at,
        string process = "Code.exe",
        string title = "services.py - oversee",
        TimeSpan? idleFor = null) =>
        new(at, new ForegroundWindow(process, title), idleFor ?? TimeSpan.Zero, SessionState.Active);

    private static ActivitySample Idle(DateTimeOffset at, TimeSpan idleFor) =>
        new(at, new ForegroundWindow("Code.exe", "services.py - oversee"), idleFor, SessionState.Active);

    private static ActivitySample Locked(DateTimeOffset at) =>
        new(at, null, TimeSpan.Zero, SessionState.Locked);

    private static IntervalBuilder NewBuilder() => new(IdleThreshold);

    public class SwitchingApplications
    {
        [Fact]
        public void The_first_sample_opens_an_interval_and_reports_nothing()
        {
            // Nothing is known about a stretch until it ends.
            var builder = NewBuilder();

            var completed = builder.Observe(Working(NineAm));

            Assert.Empty(completed);
            Assert.True(builder.HasOpenInterval);
            Assert.Equal(IntervalKind.Foreground, builder.CurrentKind);
        }

        [Fact]
        public void Staying_in_one_application_reports_nothing()
        {
            var builder = NewBuilder();
            builder.Observe(Working(NineAm));

            var completed = builder.Observe(Working(NineAm.AddMinutes(2)));

            Assert.Empty(completed);
        }

        [Fact]
        public void An_app_switch_closes_one_interval_and_opens_another()
        {
            var builder = NewBuilder();
            builder.Observe(Working(NineAm, "Code.exe"));

            var completed = builder.Observe(Working(NineAm.AddMinutes(20), "firefox.exe"));

            var closed = Assert.Single(completed);
            Assert.Equal(IntervalKind.Foreground, closed.Kind);
            Assert.Equal("Code.exe", closed.ForegroundProcess);
            Assert.Equal(TimeSpan.FromMinutes(20), closed.Duration);
            Assert.Equal(IntervalKind.Foreground, builder.CurrentKind);
        }

        [Fact]
        public void The_next_interval_starts_exactly_where_the_last_ended()
        {
            // Contiguity. Any space between the two would be unattributed time
            // that the server reports as a gap and nobody can explain.
            var builder = NewBuilder();
            builder.Observe(Working(NineAm, "Code.exe"));
            var first = builder.Observe(Working(NineAm.AddMinutes(20), "firefox.exe"))[0];

            var second = builder.Observe(Working(NineAm.AddMinutes(25), "slack.exe"))[0];

            Assert.Equal(first.EndedAt, second.StartedAt);
        }

        [Fact]
        public void A_title_change_within_one_application_is_a_new_interval()
        {
            // Switching browser tab is a change of what somebody is doing, and
            // the title is what the rules match on. Treating it as the same
            // stretch would attribute an hour of one tab to another.
            var builder = NewBuilder();
            builder.Observe(Working(NineAm, "chrome.exe", "pull request - github"));

            var completed = builder.Observe(
                Working(NineAm.AddMinutes(10), "chrome.exe", "news"));

            var closed = Assert.Single(completed);
            Assert.Equal("pull request - github", closed.ForegroundTitle);
        }

        [Fact]
        public void Every_interval_gets_its_own_identifier()
        {
            var builder = NewBuilder();
            builder.Observe(Working(NineAm, "Code.exe"));
            var first = builder.Observe(Working(NineAm.AddMinutes(5), "firefox.exe"))[0];
            var second = builder.Observe(Working(NineAm.AddMinutes(10), "slack.exe"))[0];

            Assert.NotEqual(first.ClientIntervalId, second.ClientIntervalId);
            Assert.NotEqual(Guid.Empty, first.ClientIntervalId);
        }

        [Fact]
        public void A_foreground_interval_always_names_its_application()
        {
            // The server refuses one that does not, so producing one would be
            // an interval silently dropped at the far end.
            var builder = NewBuilder();
            builder.Observe(Working(NineAm, "Code.exe"));

            var closed = builder.Observe(Working(NineAm.AddMinutes(5), "firefox.exe"))[0];

            Assert.NotEmpty(closed.ForegroundProcess);
        }
    }

    public class GoingIdle
    {
        [Fact]
        public void Six_idle_minutes_produce_an_idle_interval_of_the_right_length()
        {
            var builder = NewBuilder();
            builder.Observe(Working(NineAm));

            // Six minutes later, having touched nothing for all six. Input
            // stopped at 09:00, which is where the foreground stretch began, so
            // the whole six minutes is idle and there was never any work to
            // report.
            var completed = builder.Observe(Idle(NineAm.AddMinutes(6), TimeSpan.FromMinutes(6)));
            var flushed = builder.Flush(NineAm.AddMinutes(6));

            Assert.Empty(completed);
            var idle = Assert.Single(flushed);
            Assert.Equal(IntervalKind.Idle, idle.Kind);
            Assert.Equal(TimeSpan.FromMinutes(6), idle.Duration);
            Assert.Equal(NineAm, idle.StartedAt);
        }

        [Fact]
        public void Idle_time_is_not_credited_to_the_application_that_was_open()
        {
            // The correction that matters most. The agent only learns about
            // idleness after the threshold has passed, so without going back to
            // the moment input stopped, every idle stretch in the day is
            // credited to whatever was on screen — three hours of an empty
            // chair reported as three hours of coding.
            var builder = NewBuilder();
            builder.Observe(Working(NineAm));

            // Twenty minutes of work, then ten minutes away. Discovered at
            // 09:30, by which point the machine has been idle for ten minutes.
            var completed = builder.Observe(
                Idle(NineAm.AddMinutes(30), TimeSpan.FromMinutes(10)));

            var work = Assert.Single(completed);
            Assert.Equal(IntervalKind.Foreground, work.Kind);
            Assert.Equal(TimeSpan.FromMinutes(20), work.Duration);
            Assert.Equal(NineAm.AddMinutes(20), work.EndedAt);
        }

        [Fact]
        public void The_idle_interval_begins_when_input_stopped()
        {
            var builder = NewBuilder();
            builder.Observe(Working(NineAm));
            builder.Observe(Idle(NineAm.AddMinutes(30), TimeSpan.FromMinutes(10)));

            var idle = Assert.Single(builder.Flush(NineAm.AddMinutes(30)));

            Assert.Equal(IntervalKind.Idle, idle.Kind);
            Assert.Equal(NineAm.AddMinutes(20), idle.StartedAt);
            Assert.Equal(TimeSpan.FromMinutes(10), idle.Duration);
        }

        [Fact]
        public void Correction_never_reaches_back_past_the_open_interval()
        {
            // Time before the open interval belongs to one already reported,
            // and rewriting it would emit something that overlaps a sent
            // interval — which the server refuses outright.
            var builder = NewBuilder();
            builder.Observe(Working(NineAm, "Code.exe"));
            builder.Observe(Working(NineAm.AddMinutes(20), "firefox.exe"));

            // Now idle, and claiming input stopped an hour ago — before the
            // firefox interval even opened. Clamped to that interval's start,
            // which leaves it zero-length and so unreported rather than
            // overlapping the Code.exe interval already handed over.
            var completed = builder.Observe(
                Idle(NineAm.AddMinutes(25), TimeSpan.FromMinutes(60)));
            var idle = Assert.Single(builder.Flush(NineAm.AddMinutes(25)));

            Assert.Empty(completed);
            Assert.Equal(NineAm.AddMinutes(20), idle.StartedAt);
            Assert.Equal(TimeSpan.FromMinutes(5), idle.Duration);
        }

        [Fact]
        public void A_short_pause_in_typing_is_not_idle()
        {
            // An idle threshold that fired on every pause would shred the day
            // into hundreds of intervals and report a developer who thinks
            // before typing as absent.
            var builder = NewBuilder();
            builder.Observe(Working(NineAm));

            var completed = builder.Observe(
                Working(NineAm.AddMinutes(2), idleFor: TimeSpan.FromMinutes(2)));

            Assert.Empty(completed);
            Assert.Equal(IntervalKind.Foreground, builder.CurrentKind);
        }

        [Fact]
        public void Coming_back_ends_the_idle_interval()
        {
            var builder = NewBuilder();
            builder.Observe(Working(NineAm));
            builder.Observe(Idle(NineAm.AddMinutes(30), TimeSpan.FromMinutes(10)));

            var completed = builder.Observe(Working(NineAm.AddMinutes(31)));

            var idle = Assert.Single(completed);
            Assert.Equal(IntervalKind.Idle, idle.Kind);
            Assert.Equal(NineAm.AddMinutes(31), idle.EndedAt);
            Assert.Equal(IntervalKind.Foreground, builder.CurrentKind);
        }

        [Fact]
        public void An_idle_interval_names_no_application()
        {
            // Nobody was using one. Carrying the last window forward would let
            // a report credit idle time to an application.
            var builder = NewBuilder();
            builder.Observe(Working(NineAm));
            builder.Observe(Idle(NineAm.AddMinutes(30), TimeSpan.FromMinutes(10)));

            var idle = Assert.Single(builder.Flush(NineAm.AddMinutes(30)));

            Assert.Empty(idle.ForegroundProcess);
            Assert.Empty(idle.ForegroundTitle);
        }
    }

    public class LockingAndPausing
    {
        [Fact]
        public void A_locked_session_produces_an_interval_not_a_gap()
        {
            // A hole in the timeline cannot be told from a broken agent, which
            // is why every state the agent can observe gets reported as itself
            // (specs/constitution.md P3).
            var builder = NewBuilder();
            builder.Observe(Working(NineAm));
            builder.Observe(Locked(NineAm.AddMinutes(10)));

            // Thirty minutes, which the builder reports as two fifteen-minute
            // pieces rather than one oversized interval.
            var locked = builder.Flush(NineAm.AddMinutes(40));

            Assert.All(locked, i => Assert.Equal(IntervalKind.Locked, i.Kind));
            Assert.Equal(
                TimeSpan.FromMinutes(30),
                locked.Aggregate(TimeSpan.Zero, (sum, i) => sum + i.Duration));
            Assert.Equal(NineAm.AddMinutes(10), locked[0].StartedAt);
            Assert.Equal(NineAm.AddMinutes(40), locked[^1].EndedAt);
        }

        [Fact]
        public void A_disconnected_remote_session_is_also_locked()
        {
            // The desktop still has windows on it, but nobody is looking.
            var builder = NewBuilder();
            builder.Observe(Working(NineAm));

            builder.Observe(new ActivitySample(
                NineAm.AddMinutes(10), null, TimeSpan.Zero, SessionState.Disconnected));

            Assert.Equal(IntervalKind.Locked, builder.CurrentKind);
        }

        [Fact]
        public void Locking_outranks_idleness()
        {
            // Somebody who locked the machine and walked away is not "idle at
            // their desk", and the lock is the more specific fact.
            var builder = NewBuilder();
            builder.Observe(Working(NineAm));

            builder.Observe(new ActivitySample(
                NineAm.AddMinutes(10), null, TimeSpan.FromHours(1), SessionState.Locked));

            Assert.Equal(IntervalKind.Locked, builder.CurrentKind);
        }

        [Fact]
        public void A_pause_outranks_everything_else()
        {
            // It is a decision the person made, within an allowance an
            // administrator set, so it is not an observation to be overridden.
            var builder = NewBuilder();
            builder.Observe(Working(NineAm));

            builder.Observe(new ActivitySample(
                NineAm.AddMinutes(10),
                new ForegroundWindow("Code.exe", "services.py"),
                TimeSpan.FromHours(1),
                SessionState.Locked,
                Paused: true));

            Assert.Equal(IntervalKind.Paused, builder.CurrentKind);
        }

        [Fact]
        public void A_pause_names_no_application()
        {
            var builder = NewBuilder();
            builder.Observe(new ActivitySample(
                NineAm,
                new ForegroundWindow("keepass.exe", "passwords"),
                TimeSpan.Zero,
                SessionState.Active,
                Paused: true));

            var paused = Assert.Single(builder.Flush(NineAm.AddMinutes(10)));

            Assert.Equal(IntervalKind.Paused, paused.Kind);
            Assert.Empty(paused.ForegroundProcess);
        }

        [Fact]
        public void An_unreadable_foreground_is_unknown_rather_than_a_gap()
        {
            // A UAC prompt. The agent was running and could not see what was in
            // front, which is a different fact from not running at all.
            var builder = NewBuilder();
            builder.Observe(Working(NineAm));

            builder.Observe(new ActivitySample(
                NineAm.AddMinutes(5), null, TimeSpan.Zero, SessionState.Active));

            Assert.Equal(IntervalKind.Unknown, builder.CurrentKind);
        }
    }

    public class SplittingLongStretches
    {
        [Fact]
        public void A_stretch_longer_than_the_limit_is_split()
        {
            // A machine idle overnight would otherwise produce one interval
            // longer than the server accepts, and report nothing until morning.
            var builder = NewBuilder();
            builder.Observe(Working(NineAm));

            var completed = builder.Observe(Working(NineAm.AddMinutes(40)));

            Assert.Equal(2, completed.Count);
            Assert.All(completed, i => Assert.Equal(IntervalBuilder.MaxIntervalLength, i.Duration));
        }

        [Fact]
        public void The_split_pieces_are_contiguous()
        {
            var builder = NewBuilder();
            builder.Observe(Working(NineAm));

            var completed = builder.Observe(Working(NineAm.AddMinutes(40)));

            Assert.Equal(NineAm, completed[0].StartedAt);
            Assert.Equal(completed[0].EndedAt, completed[1].StartedAt);
        }

        [Fact]
        public void No_interval_exceeds_the_servers_ceiling()
        {
            // The server refuses anything over 24 hours outright.
            var builder = NewBuilder();
            builder.Observe(Locked(NineAm));

            var flushed = builder.Flush(NineAm.AddDays(2));

            Assert.All(flushed, i => Assert.True(i.Duration <= IntervalBuilder.MaxIntervalLength));
            Assert.True(flushed.Count > 1);
        }

        [Fact]
        public void A_long_flush_stays_contiguous_and_sums_to_the_whole()
        {
            var builder = NewBuilder();
            builder.Observe(Locked(NineAm));
            var until = NineAm.AddHours(8);

            var flushed = builder.Flush(until);

            Assert.Equal(NineAm, flushed[0].StartedAt);
            Assert.Equal(until, flushed[^1].EndedAt);
            Assert.Equal(TimeSpan.FromHours(8), flushed.Aggregate(TimeSpan.Zero, (t, i) => t + i.Duration));
        }
    }

    public class Flushing
    {
        [Fact]
        public void A_flush_closes_the_open_interval()
        {
            // Without it the last stretch of every working day is lost
            // silently, and the timeline shows a gap nobody can explain.
            var builder = NewBuilder();
            builder.Observe(Working(NineAm));

            var flushed = builder.Flush(NineAm.AddMinutes(10));

            Assert.Equal(TimeSpan.FromMinutes(10), Assert.Single(flushed).Duration);
            Assert.False(builder.HasOpenInterval);
        }

        [Fact]
        public void Flushing_twice_reports_nothing_the_second_time()
        {
            var builder = NewBuilder();
            builder.Observe(Working(NineAm));
            builder.Flush(NineAm.AddMinutes(10));

            Assert.Empty(builder.Flush(NineAm.AddMinutes(20)));
        }

        [Fact]
        public void Flushing_with_nothing_open_reports_nothing()
        {
            Assert.Empty(NewBuilder().Flush(NineAm));
        }

        [Fact]
        public void A_flush_at_the_instant_a_state_changed_reports_nothing()
        {
            // An interval of no length is not a measurement, and the server
            // refuses one.
            var builder = NewBuilder();
            builder.Observe(Working(NineAm));

            Assert.Empty(builder.Flush(NineAm));
        }
    }

    public class WhenTheClockMisbehaves
    {
        [Fact]
        public void A_backwards_clock_restarts_rather_than_emitting_a_negative_interval()
        {
            // A time sync or a VM resuming from a snapshot. An interval with a
            // negative duration is one the server rejects and nothing can
            // repair, so the builder gives up on the open stretch and starts
            // again from the new time.
            var builder = NewBuilder();
            builder.Observe(Working(NineAm));
            builder.Observe(Working(NineAm.AddMinutes(10)));

            var completed = builder.Observe(Working(NineAm.AddMinutes(-30)));

            Assert.All(completed, i => Assert.True(i.Duration > TimeSpan.Zero));
            Assert.True(builder.HasOpenInterval);
        }

        [Fact]
        public void What_was_known_good_is_still_reported()
        {
            var builder = NewBuilder();
            builder.Observe(Working(NineAm));
            builder.Observe(Working(NineAm.AddMinutes(10)));

            var completed = builder.Observe(Working(NineAm.AddMinutes(-30)));

            var salvaged = Assert.Single(completed);
            Assert.Equal(NineAm, salvaged.StartedAt);
            Assert.Equal(TimeSpan.FromMinutes(10), salvaged.Duration);
        }
    }

    public class AScriptedHour
    {
        /// <summary>
        /// The acceptance criterion: a scripted hour produces intervals whose
        /// durations sum to that hour.
        /// </summary>
        /// <remarks>
        /// Sampled every ten seconds, as the agent will, rather than only at
        /// the moments something changes — so the test exercises the same
        /// polling behaviour the real loop has.
        /// </remarks>
        private static List<ObservedInterval> RunHour(out DateTimeOffset finishedAt)
        {
            var builder = new IntervalBuilder(IdleThreshold);
            var intervals = new List<ObservedInterval>();
            var step = TimeSpan.FromSeconds(10);
            finishedAt = NineAm.AddHours(1);

            for (var at = NineAm; at < finishedAt; at += step)
            {
                var minute = (at - NineAm).TotalMinutes;

                ActivitySample sample;
                if (minute < 20)
                {
                    // Twenty minutes in an editor.
                    sample = Working(at, "Code.exe", "services.py - oversee");
                }
                else if (minute < 30)
                {
                    // Ten minutes away from the desk. Idle is only recognised
                    // once the threshold has passed, which is the whole point.
                    sample = Idle(at, at - NineAm.AddMinutes(20));
                }
                else if (minute < 45)
                {
                    // Fifteen minutes in a browser.
                    sample = Working(at, "firefox.exe", "docs");
                }
                else
                {
                    // Locked for the last quarter of an hour.
                    sample = Locked(at);
                }

                intervals.AddRange(builder.Observe(sample));
            }

            intervals.AddRange(builder.Flush(finishedAt));
            return intervals;
        }

        [Fact]
        public void The_durations_sum_to_the_hour()
        {
            var intervals = RunHour(out var finishedAt);

            var total = intervals.Aggregate(TimeSpan.Zero, (sum, i) => sum + i.Duration);

            Assert.Equal(TimeSpan.FromHours(1), total);
            Assert.Equal(NineAm, intervals[0].StartedAt);
            Assert.Equal(finishedAt, intervals[^1].EndedAt);
        }

        [Fact]
        public void There_are_no_gaps_between_them()
        {
            // The property the sum depends on. Checked separately because a
            // sum can come out right while the pieces overlap one way and gap
            // the other.
            var intervals = RunHour(out _);

            foreach (var (earlier, later) in intervals.Zip(intervals.Skip(1)))
            {
                Assert.Equal(earlier.EndedAt, later.StartedAt);
            }
        }

        [Fact]
        public void None_of_them_overlaps()
        {
            // The server refuses an overlap, because it would double-count a
            // second of somebody's day.
            var intervals = RunHour(out _);

            Assert.All(intervals, i => Assert.True(i.EndedAt > i.StartedAt));
            foreach (var (earlier, later) in intervals.Zip(intervals.Skip(1)))
            {
                Assert.True(later.StartedAt >= earlier.EndedAt);
            }
        }

        [Fact]
        public void The_time_lands_in_the_right_places()
        {
            // The figures a supervisor would read: twenty minutes coding, ten
            // idle, fifteen browsing, fifteen locked.
            var intervals = RunHour(out _);

            TimeSpan TotalOf(Func<ObservedInterval, bool> match) =>
                intervals.Where(match).Aggregate(TimeSpan.Zero, (sum, i) => sum + i.Duration);

            Assert.Equal(TimeSpan.FromMinutes(20), TotalOf(i => i.ForegroundProcess == "Code.exe"));
            Assert.Equal(TimeSpan.FromMinutes(10), TotalOf(i => i.Kind == IntervalKind.Idle));
            Assert.Equal(TimeSpan.FromMinutes(15), TotalOf(i => i.ForegroundProcess == "firefox.exe"));
            Assert.Equal(TimeSpan.FromMinutes(15), TotalOf(i => i.Kind == IntervalKind.Locked));
        }

        [Fact]
        public void The_idle_stretch_is_not_credited_to_the_editor()
        {
            // The same correction as the unit test above, but seen through a
            // whole hour: without it the editor would show thirty minutes
            // instead of twenty.
            var intervals = RunHour(out _);

            var coding = intervals
                .Where(i => i.ForegroundProcess == "Code.exe")
                .Aggregate(TimeSpan.Zero, (sum, i) => sum + i.Duration);

            Assert.Equal(TimeSpan.FromMinutes(20), coding);
            Assert.NotEqual(TimeSpan.FromMinutes(30), coding);
        }

        [Fact]
        public void Every_interval_would_be_accepted_by_the_server()
        {
            // The rules the server enforces, checked here so a refusal is
            // found at this end rather than as a rejected batch on a
            // workstation.
            var intervals = RunHour(out _);

            Assert.All(intervals, interval =>
            {
                Assert.True(interval.EndedAt > interval.StartedAt, "ends after it starts");
                Assert.True(interval.Duration <= TimeSpan.FromHours(24), "within the ceiling");
                Assert.NotEqual(Guid.Empty, interval.ClientIntervalId);

                if (interval.Kind == IntervalKind.Foreground)
                {
                    Assert.NotEmpty(interval.ForegroundProcess);
                }
                else
                {
                    Assert.Empty(interval.ForegroundProcess);
                }
            });

            Assert.Equal(
                intervals.Count,
                intervals.Select(i => i.ClientIntervalId).Distinct().Count());
        }
    }

    public class TheKindsMatchTheServer
    {
        /// <summary>
        /// The kinds the server accepts, written out.
        /// </summary>
        /// <remarks>
        /// This used to compare against an enum generated from the published
        /// OpenAPI schema. The generator is gone (specs/plan.md C4), so the
        /// list is written here and asserted against on the server too, in
        /// tests/test_activity_ingest.py. Two tests naming the same five
        /// strings is a cruder guard than a shared schema, but it fails on
        /// exactly the change that matters — one side adding a kind the other
        /// has never heard of — and it costs nothing to run.
        /// </remarks>
        private static readonly string[] ServerKinds =
            ["foreground", "idle", "locked", "paused", "unknown"];

        [Fact]
        public void Every_kind_the_agent_can_produce_exists_on_the_server()
        {
            var agentKinds = Enum.GetNames<IntervalKind>()
                .Select(name => name.ToLowerInvariant())
                .OrderBy(name => name, StringComparer.Ordinal);

            Assert.Equal(ServerKinds.OrderBy(name => name, StringComparer.Ordinal), agentKinds);
        }

        [Fact]
        public void The_wire_name_is_the_lowercased_enum_name()
        {
            // How the kind is actually serialised, so renaming the enum
            // without thinking changes what the server receives.
            foreach (var kind in Enum.GetValues<IntervalKind>())
            {
                Assert.Contains(kind.ToString().ToLowerInvariant(), ServerKinds);
            }
        }
    }

    public class RefusingNonsense
    {
        [Fact]
        public void No_interval_of_zero_length_is_ever_emitted()
        {
            // The server refuses one outright, so emitting it would be an
            // interval silently dropped at the far end. It arises when
            // idleness is recognised and the correction reaches all the way
            // back to where the open stretch began.
            var builder = new IntervalBuilder(TimeSpan.FromMinutes(5));
            var emitted = new List<ObservedInterval>();

            emitted.AddRange(builder.Observe(new ActivitySample(
                NineAm, new ForegroundWindow("Code.exe", "x"), TimeSpan.Zero, SessionState.Active)));

            // Idle, and input stopped exactly when this stretch opened.
            emitted.AddRange(builder.Observe(new ActivitySample(
                NineAm.AddMinutes(6),
                new ForegroundWindow("Code.exe", "x"),
                TimeSpan.FromMinutes(6),
                SessionState.Active)));

            emitted.AddRange(builder.Flush(NineAm.AddMinutes(6)));

            Assert.NotEmpty(emitted);
            Assert.All(emitted, i => Assert.True(
                i.Duration > TimeSpan.Zero,
                $"{i} has no duration"));
        }

        [Fact]
        public void An_idle_threshold_of_zero_is_refused()
        {
            // It would call every pause in typing idle and shred the day into
            // hundreds of intervals.
            Assert.Throws<ArgumentOutOfRangeException>(() => new IntervalBuilder(TimeSpan.Zero));
        }

        [Fact]
        public void A_negative_idle_threshold_is_refused()
        {
            Assert.Throws<ArgumentOutOfRangeException>(
                () => new IntervalBuilder(TimeSpan.FromMinutes(-5)));
        }
    }
}
