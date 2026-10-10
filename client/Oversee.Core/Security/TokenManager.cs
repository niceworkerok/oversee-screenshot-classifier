using Microsoft.Extensions.Logging;

namespace Oversee.Core.Security;

/// <summary>
/// Holds the device's token and hands it to whatever is making a request.
/// </summary>
/// <remarks>
/// Almost nothing, now, and that is the point. This class used to coordinate
/// token refresh across six workers: the access token lasted fifteen minutes,
/// every worker shared it, so they all hit a 401 in the same second, and all
/// of them had to be held behind one gate while exactly one exchange happened
/// — because the server treated a second exchange of a one-use credential as
/// theft and revoked the device. An agent that got the gate wrong withdrew its
/// own workstation.
///
/// With one non-expiring token there is nothing to coordinate. What remains is
/// reading the credential once, keeping it, and forgetting it when the device
/// is withdrawn. The reasoning behind that trade is in <c>specs/plan.md</c> C2.
///
/// Nothing here logs the token. The credential record's ToString is overridden
/// to say nothing, and the lines below name only the device.
/// </remarks>
public sealed class TokenManager
{
    private readonly ICredentialStore _store;
    private readonly ILogger<TokenManager> _logger;

    private DeviceCredentials? _credentials;
    private bool _loaded;

    public TokenManager(ICredentialStore store, ILogger<TokenManager> logger)
    {
        _store = store;
        _logger = logger;
    }

    /// <summary>Whether this machine has credentials at all.</summary>
    public bool IsEnrolled => Current() is not null;

    /// <summary>
    /// Take the credentials enrolment just produced, without a round trip to
    /// disk to read back what we already have.
    /// </summary>
    public void Adopt(DeviceCredentials credentials)
    {
        ArgumentNullException.ThrowIfNull(credentials);

        _credentials = credentials;
        _loaded = true;
    }

    /// <summary>
    /// The token to put on a request.
    /// </summary>
    /// <exception cref="NotEnrolledException">
    /// This machine has never enrolled, or its credentials were discarded
    /// because the device was withdrawn.
    /// </exception>
    public string AccessToken()
    {
        var credentials = Current();

        if (credentials is null)
        {
            throw new NotEnrolledException(
                "This agent has no credentials. It must enrol before it can send anything.");
        }

        return credentials.Token;
    }

    /// <summary>
    /// Forget the credentials, because the device was withdrawn.
    /// </summary>
    /// <remarks>
    /// Deleted rather than kept and ignored. A withdrawn device's token is of
    /// no further use to this agent, and leaving a working bearer credential
    /// on a machine nobody is monitoring any more is the sort of thing that
    /// turns up in an audit years later.
    /// </remarks>
    public void Discard(string reason)
    {
        _store.Delete();
        _credentials = null;
        _loaded = true;

        _logger.LogWarning("Discarded this device's credentials: {Reason}", reason);
    }

    private DeviceCredentials? Current()
    {
        if (_loaded)
        {
            return _credentials;
        }

        _credentials = _store.Load();
        _loaded = true;
        return _credentials;
    }
}

/// <summary>This machine has no credentials, so it cannot talk to the server.</summary>
public sealed class NotEnrolledException(string message) : Exception(message);
