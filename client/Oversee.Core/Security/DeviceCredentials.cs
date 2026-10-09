namespace Oversee.Core.Security;

/// <summary>
/// What the agent needs to talk to the server, and nothing else.
/// </summary>
/// <remarks>
/// The refresh token is the long-lived secret: the access token expires in
/// minutes, the refresh credential lasts weeks and can mint new access tokens.
/// That is why the store below protects the whole record and why nothing here
/// is ever written to a log.
/// </remarks>
/// <param name="DeviceId">The device's identifier on the server.</param>
/// <param name="AccessToken">Short-lived bearer token.</param>
/// <param name="AccessExpiresAt">When it stops working.</param>
/// <param name="RefreshToken">
/// Exchanged exactly once. Presenting it twice revokes the device, so losing
/// the replacement is as serious as losing this.
/// </param>
/// <param name="RefreshExpiresAt">When the device must enrol again.</param>
/// <param name="ServerBaseUrl">
/// Stored with the credentials because they are only valid against the server
/// that issued them, and an agent pointed at a different one should fail
/// clearly rather than send somebody's screen to the wrong place.
/// </param>
public sealed record DeviceCredentials(
    Guid DeviceId,
    string AccessToken,
    DateTimeOffset AccessExpiresAt,
    string RefreshToken,
    DateTimeOffset RefreshExpiresAt,
    string ServerBaseUrl)
{
    /// <summary>
    /// Whether the access token is past, or close enough to be worthless.
    /// </summary>
    /// <remarks>
    /// The margin matters. A token that expires in two seconds will be
    /// rejected by the time a 250 KB upload finishes, and the result is a
    /// wasted upload on a connection that may already be the problem.
    /// </remarks>
    public bool AccessTokenIsStale(DateTimeOffset now, TimeSpan margin) =>
        now + margin >= AccessExpiresAt;

    public bool RefreshTokenIsExpired(DateTimeOffset now) => now >= RefreshExpiresAt;

    /// <summary>
    /// Deliberately says nothing. The default record ToString would print
    /// every property, and this type is the one thing in the agent that must
    /// never reach a log.
    /// </summary>
    public override string ToString() => $"credentials for device {DeviceId}";
}
