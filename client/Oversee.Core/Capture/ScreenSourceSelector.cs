namespace Oversee.Core.Capture;

/// <summary>
/// Picks the best capture path this machine can actually run.
/// </summary>
/// <remarks>
/// Candidates are offered in order of preference and the first available one
/// wins. Availability is asked rather than discovered by catching an
/// exception, because "this machine is too old for the modern path" is a
/// normal condition on a mixed fleet and should select the fallback quietly
/// rather than log an error on every capture.
///
/// The chosen source is remembered. Re-deciding per capture would mean a
/// machine could silently drift between paths mid-day, and a reviewer
/// comparing two screenshots would have no way to know why they differ.
/// Because the choice is sticky, the decision is recorded so an operator can
/// see which path a device settled on — a fleet that quietly fell back is a
/// thing worth knowing about.
/// </remarks>
public sealed class ScreenSourceSelector
{
    private readonly IReadOnlyList<IScreenSource> _candidates;
    private IScreenSource? _chosen;

    /// <summary>
    /// The capture path this machine should use.
    /// </summary>
    /// <remarks>
    /// The one place that names the candidates and their order. Both the
    /// service registration and the setup window that enumerates displays
    /// before enrolling go through here, so adding the modern capture API in
    /// V16b changes this line and nothing else. Two copies of this list
    /// would be two things to remember.
    /// </remarks>
    public static IScreenSource ForThisMachine() =>
        new ScreenSourceSelector(new BitBltScreenSource()).Resolve();

    public ScreenSourceSelector(params IScreenSource[] candidates)
    {
        ArgumentNullException.ThrowIfNull(candidates);
        if (candidates.Length == 0)
        {
            throw new ArgumentException(
                "At least one capture source is needed.",
                nameof(candidates));
        }

        _candidates = candidates;
    }

    /// <summary>
    /// The sources that were offered, in preference order. Exposed so a
    /// diagnostic can report what was considered, not only what won.
    /// </summary>
    public IReadOnlyList<string> Candidates => [.. _candidates.Select(source => source.Name)];

    /// <summary>
    /// The source in use, chosen on first call and kept.
    /// </summary>
    /// <exception cref="ScreenCaptureException">
    /// No candidate can run here. Fatal and worth saying so plainly: an agent
    /// that cannot capture anything should report that rather than run quietly
    /// producing nothing, because a silent agent and a working one look the
    /// same from the dashboard.
    /// </exception>
    public IScreenSource Resolve()
    {
        if (_chosen is not null)
        {
            return _chosen;
        }

        foreach (var candidate in _candidates)
        {
            if (!candidate.IsAvailable)
            {
                continue;
            }

            _chosen = candidate;
            return candidate;
        }

        throw new ScreenCaptureException(
            "No screen capture path is available on this machine. Tried: "
            + string.Join(", ", Candidates));
    }

    /// <summary>
    /// Whether a less preferred source was selected, and so what was skipped.
    /// </summary>
    /// <remarks>
    /// For the heartbeat and the device page. A fleet that fell back has
    /// different capture behaviour from one that did not — most visibly,
    /// protected content comes back blank — and that is an explanation an
    /// operator will want before they have to ask for it.
    /// </remarks>
    public IReadOnlyList<string> SkippedInFavourOfFallback()
    {
        var chosen = Resolve();
        return
        [
            .. _candidates
                .TakeWhile(candidate => !ReferenceEquals(candidate, chosen))
                .Select(candidate => candidate.Name)
        ];
    }
}
