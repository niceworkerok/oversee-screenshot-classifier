namespace Oversee.Core.Security;

/// <summary>
/// What the agent needs to talk to the server, and nothing else.
/// </summary>
/// <remarks>
/// One token, issued at enrolment, sent on every request. It does not expire;
/// withdrawing the device on the server is what ends it, and that takes effect
/// on the device's next request.
///
/// This used to be a short-lived access token plus a rotating refresh
/// credential. What that bought, what it cost, and why it was dropped is in
/// <c>specs/plan.md</c> C2 and in the server's <c>apps/devices/auth.py</c>.
/// The short version: the rotation was detectable theft protection, and
/// coordinating six workers around a one-use credential was the most delicate
/// code in this agent.
///
/// Still a secret worth protecting. The store below encrypts it to this
/// machine and restricts who can read the file, and nothing here is ever
/// written to a log.
/// </remarks>
/// <param name="DeviceId">The device's identifier on the server.</param>
/// <param name="Token">
/// The bearer token. Issued once and never retrievable again, so a machine
/// that loses it has to enrol again.
/// </param>
/// <param name="ServerBaseUrl">
/// Stored with the token because it is only valid against the server that
/// issued it, and an agent pointed at a different one should fail clearly
/// rather than send somebody's screen to the wrong place.
/// </param>
public sealed record DeviceCredentials(Guid DeviceId, string Token, string ServerBaseUrl)
{
    /// <summary>
    /// Deliberately says nothing. The default record ToString would print
    /// every property, and this type is the one thing in the agent that must
    /// never reach a log.
    /// </summary>
    public override string ToString() => $"credentials for device {DeviceId}";
}
