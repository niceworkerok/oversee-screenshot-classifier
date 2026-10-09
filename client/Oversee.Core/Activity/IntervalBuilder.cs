namespace Oversee.Core.Activity;

/// <summary>
/// Turns a stream of samples into closed, contiguous intervals.
/// </summary>
/// <remarks>
/// Fed a sample at a time. While the state is unchanged nothing comes out;
/// when it changes, the open interval is closed exactly where the next one
/// begins and handed back. Contiguity is not a nicety — it is what makes the
/// durations sum to the elapsed wall-clock time with no unattributed
/// remainder, which is what the server checks and what
/// <c>specs/spec.md</c> FR-T1 requires. A reported day that does not add up is
/// a day nobody can defend to the person it describes.
///
/// Two things here are subtler than they look.
///
/// The first is idle attribution. <see cref="IIdleDetector"/> reports how long
/// the machine has been untouched, not whether it is idle, because the agent
/// only discovers idleness after the threshold has already elapsed. Polling
/// every ten seconds against a five-minute threshold means that by the time
/// the agent knows, it has already logged five minutes of apparent work in
/// whatever happened to be in front. So when idleness is recognised, the open
/// interval is truncated back to the moment input actually stopped and the
/// idle interval starts there. Without that correction every idle stretch in
/// the day is credited to the application that was on screen, which is the
/// single easiest way for this product to lie about somebody.
///
/// The second is that long stretches are split. A machine left idle overnight
/// would otherwise produce one interval longer than the server accepts, and
/// nothing would be reported until the person came back. Splitting keeps each
/// interval inside the limit and gets data moving while the state persists;
/// adjacent intervals of the same kind are not a problem, because touching
/// ends are a handover rather than an overlap.
///
/// Not thread-safe. One sampling loop owns one builder.
/// </remarks>
public sealed class IntervalBuilder
{
    /// <summary>
    /// Longest interval this will emit before splitting.
    /// </summary>
    /// <remarks>
    /// Well under the server's 24-hour ceiling, and short enough that a
    /// machine idle overnight reports steadily rather than in one lump the
    /// next morning.
    /// </remarks>
    public static readonly TimeSpan MaxIntervalLength = TimeSpan.FromMinutes(15);

    private readonly TimeSpan _idleThreshold;
    private readonly Func<Guid> _newId;

    private State? _open;

    /// <param name="idleThreshold">
    /// How long without input counts as idle. Comes from the server's policy,
    /// never from a constant here.
    /// </param>
    /// <param name="newId">
    /// Supplies interval identifiers. Injected so a test can make them
    /// predictable; defaults to a fresh GUID.
    /// </param>
    public IntervalBuilder(TimeSpan idleThreshold, Func<Guid>? newId = null)
    {
        if (idleThreshold <= TimeSpan.Zero)
        {
            throw new ArgumentOutOfRangeException(
                nameof(idleThreshold),
                "An idle threshold of zero would call every pause in typing idle.");
        }

        _idleThreshold = idleThreshold;
        _newId = newId ?? (() => Guid.NewGuid());
    }

    /// <summary>Whether a stretch is currently open.</summary>
    public bool HasOpenInterval => _open is not null;

    /// <summary>
    /// The kind currently being accumulated, for diagnostics.
    /// </summary>
    public IntervalKind? CurrentKind => _open?.Kind;

    /// <summary>
    /// Offer one observation. Returns the intervals it completed, usually none.
    /// </summary>
    public IReadOnlyList<ObservedInterval> Observe(ActivitySample sample)
    {
        ArgumentNullException.ThrowIfNull(sample);

        var (kind, process, title) = Classify(sample);

        if (_open is null)
        {
            _open = new State(kind, sample.At, process, title);
            return [];
        }

        if (sample.At < _open.StartedAt)
        {
            // The clock went backwards — a time sync, or a VM resuming from a
            // snapshot. Refusing it would be worse than restarting: an
            // interval with a negative duration is one the server rejects and
            // nothing can repair.
            var restarted = _open;
            _open = new State(kind, sample.At, process, title);
            return restarted.StartedAt == restarted.LastSeenAt
                ? []
                : [Close(restarted, restarted.LastSeenAt)];
        }

        var completed = new List<ObservedInterval>();

        if (kind == _open.Kind && process == _open.Process && title == _open.Title)
        {
            // Same state. Split only if this stretch has run long enough that
            // holding it open would delay reporting or breach the server's
            // ceiling.
            while (sample.At - _open.StartedAt >= MaxIntervalLength)
            {
                var boundary = _open.StartedAt + MaxIntervalLength;
                completed.Add(Close(_open, boundary));
                _open = new State(kind, boundary, process, title);
            }

            _open.LastSeenAt = sample.At;
            return completed;
        }

        // The state changed. Where the boundary falls is the interesting part.
        var boundaryAt = BoundaryFor(sample, kind);

        // A boundary landing on the open interval's own start means the
        // previous state had no measurable duration. That happens when
        // idleness is recognised and the correction reaches all the way back
        // to where the stretch began: the person was already away when it
        // opened. Emitting it would produce a zero-length interval, which the
        // server refuses outright and which says nothing anyway.
        if (boundaryAt > _open.StartedAt)
        {
            completed.Add(Close(_open, boundaryAt));
        }

        _open = new State(kind, boundaryAt, process, title) { LastSeenAt = sample.At };
        return completed;
    }

    /// <summary>
    /// Close whatever is open, because the agent is stopping or the day is
    /// being flushed.
    /// </summary>
    /// <remarks>
    /// Without this the final stretch is simply lost, and it is lost silently:
    /// the timeline shows a gap at the end of every working day and nobody can
    /// tell it from the agent having crashed.
    /// </remarks>
    public IReadOnlyList<ObservedInterval> Flush(DateTimeOffset at)
    {
        if (_open is null)
        {
            return [];
        }

        var open = _open;
        _open = null;

        // An interval of no length is not a measurement. It happens when a
        // flush lands on the instant a state changed.
        if (at <= open.StartedAt)
        {
            return [];
        }

        var completed = new List<ObservedInterval>();
        var cursor = open.StartedAt;
        while (at - cursor > MaxIntervalLength)
        {
            var boundary = cursor + MaxIntervalLength;
            completed.Add(new ObservedInterval(
                _newId(), open.Kind, cursor, boundary, open.Process, open.Title));
            cursor = boundary;
        }

        completed.Add(new ObservedInterval(
            _newId(), open.Kind, cursor, at, open.Process, open.Title));
        return completed;
    }

    /// <summary>
    /// When the previous state actually ended.
    /// </summary>
    /// <remarks>
    /// Usually the sample's own time. The exception is becoming idle, where
    /// the truth is earlier: input stopped <c>IdleFor</c> ago, and everything
    /// since then belongs to idle rather than to whatever was on screen.
    /// </remarks>
    private DateTimeOffset BoundaryFor(ActivitySample sample, IntervalKind kind)
    {
        if (kind != IntervalKind.Idle || _open is null)
        {
            return sample.At;
        }

        var inputStopped = sample.At - sample.IdleFor;

        // Never before the open interval began. If input stopped earlier than
        // that, the earlier time belongs to an interval already reported and
        // cannot be rewritten; clamping keeps the sequence contiguous instead
        // of emitting an interval that overlaps one already sent.
        return inputStopped <= _open.StartedAt ? _open.StartedAt : inputStopped;
    }

    private (IntervalKind Kind, string Process, string Title) Classify(ActivitySample sample)
    {
        // Precedence, most authoritative first. Pause is a decision the person
        // made, so it outranks every observation; a locked session means they
        // are not there whatever the idle timer says; idle outranks the
        // foreground window, because a window stays in front of an empty
        // chair.
        if (sample.Paused)
        {
            return (IntervalKind.Paused, string.Empty, string.Empty);
        }

        if (sample.Session is SessionState.Locked or SessionState.Disconnected)
        {
            return (IntervalKind.Locked, string.Empty, string.Empty);
        }

        if (sample.IdleFor >= _idleThreshold)
        {
            return (IntervalKind.Idle, string.Empty, string.Empty);
        }

        if (sample.Foreground is { IsKnown: true } window)
        {
            return (IntervalKind.Foreground, window.ProcessName, window.WindowTitle);
        }

        // Running, but could not see what was in front. Reported as itself, so
        // it is not mistaken for a gap.
        return (IntervalKind.Unknown, string.Empty, string.Empty);
    }

    private ObservedInterval Close(State state, DateTimeOffset endedAt) =>
        new(_newId(), state.Kind, state.StartedAt, endedAt, state.Process, state.Title);

    private sealed class State(
        IntervalKind kind,
        DateTimeOffset startedAt,
        string process,
        string title)
    {
        public IntervalKind Kind { get; } = kind;

        public DateTimeOffset StartedAt { get; } = startedAt;

        public string Process { get; } = process;

        public string Title { get; } = title;

        /// <summary>
        /// The most recent sample that confirmed this state. Used when a
        /// backwards clock forces the open interval to be closed where it was
        /// last known good rather than at a time that is now in the future.
        /// </summary>
        public DateTimeOffset LastSeenAt { get; set; } = startedAt;
    }
}
