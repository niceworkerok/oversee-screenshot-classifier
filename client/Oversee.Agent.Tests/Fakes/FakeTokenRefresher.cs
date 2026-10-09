using Oversee.Core.Security;

namespace Oversee.Agent.Tests.Fakes;

/// <summary>
/// A stand-in for the server's refresh endpoint.
/// </summary>
/// <remarks>
/// Counts the tokens it is handed, which is how the single-flight test shows
/// its point: the server revokes a device that presents the same refresh
/// credential twice, so what matters is not merely that fewer calls happen but
/// that the same credential is never presented more than once.
/// </remarks>
internal sealed class FakeTokenRefresher : ITokenRefresher
{
    private readonly SemaphoreSlim _released = new(0);
    private int _issued;

    /// <summary>Every refresh credential this has been asked to exchange.</summary>
    public List<string> Presented { get; } = [];

    /// <summary>Set to make the server refuse.</summary>
    public TokenRefreshRefusedException? Refusal { get; set; }

    /// <summary>
    /// When true, calls block until <see cref="Release"/>, so a test can pile
    /// several callers onto one in-flight exchange.
    /// </summary>
    public bool Block { get; set; }

    public DateTimeOffset Now { get; set; } = new(2026, 10, 8, 9, 0, 0, TimeSpan.Zero);

    public int CallCount => Presented.Count;

    public async Task<RefreshedTokens> RefreshAsync(
        string refreshToken,
        CancellationToken cancellationToken)
    {
        lock (Presented)
        {
            Presented.Add(refreshToken);
        }

        if (Block)
        {
            await _released.WaitAsync(cancellationToken).ConfigureAwait(false);
        }

        if (Refusal is not null)
        {
            throw Refusal;
        }

        var number = Interlocked.Increment(ref _issued);
        return new RefreshedTokens(
            $"access-{number}",
            Now.AddMinutes(15),
            $"refresh-{number}",
            Now.AddDays(30));
    }

    /// <summary>Let one blocked call proceed.</summary>
    public void Release() => _released.Release();
}
