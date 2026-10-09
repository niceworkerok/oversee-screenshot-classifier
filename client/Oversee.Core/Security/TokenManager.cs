using Microsoft.Extensions.Logging;
using Oversee.Core.Time;

namespace Oversee.Core.Security;

/// <summary>
/// Exchanges a refresh credential for an access token when one is needed.
/// </summary>
/// <remarks>
/// A seam, so the token manager can be tested without HTTP. The implementation
/// over the generated client is a thin adapter.
/// </remarks>
public interface ITokenRefresher
{
    /// <summary>
    /// Exchange a refresh credential at the server.
    /// </summary>
    /// <exception cref="TokenRefreshRefusedException">
    /// The server refused. <see cref="TokenRefreshRefusedException.IsTerminal"/>
    /// says whether retrying could ever help.
    /// </exception>
    Task<RefreshedTokens> RefreshAsync(string refreshToken, CancellationToken cancellationToken);
}

/// <summary>A new pair from the server.</summary>
public sealed record RefreshedTokens(
    string AccessToken,
    DateTimeOffset AccessExpiresAt,
    string RefreshToken,
    DateTimeOffset RefreshExpiresAt);

/// <summary>
/// The server would not issue a new token.
/// </summary>
/// <param name="message">What to tell the operator.</param>
/// <param name="code">The server's machine-readable code, when there was one.</param>
/// <param name="isTerminal">
/// Whether the agent should stop. A revoked device or a reused credential
/// cannot be fixed by waiting; a 503 can.
/// </param>
public sealed class TokenRefreshRefusedException(
    string message,
    string? code = null,
    bool isTerminal = false)
    : Exception(message)
{
    public string? Code { get; } = code;

    public bool IsTerminal { get; } = isTerminal;
}

/// <summary>
/// Hands out a usable access token, refreshing when necessary.
/// </summary>
/// <remarks>
/// The single-flight behaviour here is not an optimisation. The server rotates
/// the refresh credential on every exchange and treats a second presentation of
/// one as theft, revoking the device. So if the capture uploader, the interval
/// reporter and the heartbeat all hit a 401 at the same moment — which is
/// exactly what happens when an access token expires, since they share it —
/// three concurrent refreshes would mean one success and two reuse attempts,
/// and the agent would revoke its own device. One refresh at a time, with the
/// others awaiting its result, is the only correct behaviour.
///
/// The new credential is persisted before it is returned. If the process dies
/// between the server committing the rotation and the agent storing the
/// replacement, the old credential is all that is left, and using it looks like
/// reuse — so the window between those two events is kept as small as possible.
/// That window cannot be closed entirely; it is inherent to rotation, and the
/// cost when it loses is a re-enrolment rather than silent data loss.
///
/// Nothing here logs a token. The record's ToString is overridden to say
/// nothing, and the log lines below name only the device and the outcome.
/// </remarks>
public sealed class TokenManager
{
    /// <summary>
    /// How early an access token is treated as already expired.
    /// </summary>
    /// <remarks>
    /// A token with two seconds left will be rejected by the time a 250 KB
    /// upload finishes, and the result is a wasted upload on a connection that
    /// may already be the problem.
    /// </remarks>
    public static readonly TimeSpan ExpiryMargin = TimeSpan.FromMinutes(2);

    private readonly ICredentialStore _store;
    private readonly ITokenRefresher _refresher;
    private readonly IClock _clock;
    private readonly ILogger<TokenManager> _logger;

    // Guards the refresh, not the read. Readers of a still-valid token do not
    // contend.
    private readonly SemaphoreSlim _refreshGate = new(1, 1);

    private DeviceCredentials? _credentials;
    private bool _loaded;

    public TokenManager(
        ICredentialStore store,
        ITokenRefresher refresher,
        IClock clock,
        ILogger<TokenManager> logger)
    {
        _store = store;
        _refresher = refresher;
        _clock = clock;
        _logger = logger;
    }

    /// <summary>
    /// How many times the server has actually been asked to refresh.
    /// </summary>
    /// <remarks>
    /// Exposed so a test can show that ten concurrent callers caused one
    /// exchange rather than ten. Without that, single-flight is an assertion in
    /// a comment.
    /// </remarks>
    public int RefreshCount { get; private set; }

    /// <summary>Whether the agent has credentials at all.</summary>
    public bool IsEnrolled => Current() is not null;

    /// <summary>
    /// Store the credentials a fresh enrolment produced.
    /// </summary>
    public void Adopt(DeviceCredentials credentials)
    {
        ArgumentNullException.ThrowIfNull(credentials);

        _store.Save(credentials);
        _credentials = credentials;
        _loaded = true;

        _logger.LogInformation(
            "Device {DeviceId} enrolled; credentials stored",
            credentials.DeviceId);
    }

    /// <summary>
    /// A usable access token, refreshing first if the current one is stale.
    /// </summary>
    /// <exception cref="NotEnrolledException">The agent has never enrolled.</exception>
    /// <exception cref="TokenRefreshRefusedException">The server refused.</exception>
    public async Task<string> GetAccessTokenAsync(CancellationToken cancellationToken)
    {
        var credentials = Current()
            ?? throw new NotEnrolledException(
                "This agent has no credentials. It must enrol before it can send anything.");

        if (!credentials.AccessTokenIsStale(_clock.UtcNow, ExpiryMargin))
        {
            return credentials.AccessToken;
        }

        await RefreshAsync(credentials.AccessToken, cancellationToken).ConfigureAwait(false);
        return Current()!.AccessToken;
    }

    /// <summary>
    /// Refresh because a request was refused with 401, or because the token is
    /// stale.
    /// </summary>
    /// <remarks>
    /// The caller passes the token it was using. If somebody else has already
    /// refreshed past it, this returns immediately without touching the server
    /// — which is what stops a burst of 401s from a shared expired token
    /// becoming a burst of exchanges.
    /// </remarks>
    public async Task RefreshAsync(string? staleToken, CancellationToken cancellationToken)
    {
        await _refreshGate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            var credentials = Current()
                ?? throw new NotEnrolledException(
                    "This agent has no credentials. It must enrol before it can send anything.");

            // Someone refreshed while this caller waited for the gate. The
            // token it complained about is already history.
            if (staleToken is not null && credentials.AccessToken != staleToken)
            {
                _logger.LogDebug(
                    "Device {DeviceId} already has a newer access token; not refreshing again",
                    credentials.DeviceId);
                return;
            }

            if (credentials.RefreshTokenIsExpired(_clock.UtcNow))
            {
                // Said plainly rather than attempted. The server would refuse
                // it, and asking would spend the credential and make the
                // failure look like reuse.
                throw new TokenRefreshRefusedException(
                    "The refresh credential has expired. The device must enrol again.",
                    code: "refresh_expired",
                    isTerminal: true);
            }

            RefreshCount++;
            var refreshed = await _refresher
                .RefreshAsync(credentials.RefreshToken, cancellationToken)
                .ConfigureAwait(false);

            var updated = credentials with
            {
                AccessToken = refreshed.AccessToken,
                AccessExpiresAt = refreshed.AccessExpiresAt,
                RefreshToken = refreshed.RefreshToken,
                RefreshExpiresAt = refreshed.RefreshExpiresAt,
            };

            // Persisted before it is handed out. A crash after this point costs
            // nothing; a crash before it costs a re-enrolment.
            _store.Save(updated);
            _credentials = updated;

            _logger.LogInformation(
                "Device {DeviceId} refreshed its access token; valid until {ExpiresAt:o}",
                updated.DeviceId,
                updated.AccessExpiresAt);
        }
        catch (TokenRefreshRefusedException refusal)
        {
            _logger.LogWarning(
                "Device {DeviceId} was refused a new token: {Code} (terminal: {Terminal})",
                _credentials?.DeviceId,
                refusal.Code ?? "unknown",
                refusal.IsTerminal);
            throw;
        }
        finally
        {
            _refreshGate.Release();
        }
    }

    /// <summary>
    /// Forget and erase the credentials, because the device was withdrawn.
    /// </summary>
    public void Discard(string reason)
    {
        var deviceId = _credentials?.DeviceId;

        _store.Delete();
        _credentials = null;
        _loaded = true;

        _logger.LogWarning(
            "Device {DeviceId} discarded its credentials: {Reason}",
            deviceId,
            reason);
    }

    private DeviceCredentials? Current()
    {
        if (_loaded)
        {
            return _credentials;
        }

        // Loaded once, lazily, so constructing the manager cannot throw and a
        // store that fails is surfaced at the point something needs a token.
        _credentials = _store.Load();
        _loaded = true;
        return _credentials;
    }
}

/// <summary>The agent has no credentials and must enrol.</summary>
public sealed class NotEnrolledException(string message) : Exception(message);
