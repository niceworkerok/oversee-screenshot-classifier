using System.Net.Http;
using Microsoft.Extensions.Logging;
using Oversee.Core.Capture;
using Oversee.Core.Security;
using Oversee.Core.Time;
using Oversee.Core.Transparency;
using Oversee.Core.Upload;

namespace Oversee.Core.Hosting;

/// <summary>
/// Turns an enrolment code into stored credentials.
/// </summary>
/// <remarks>
/// Lives here rather than in the shell for two reasons. It is the one place
/// that decides what gets persisted after a successful enrolment, which is
/// worth testing; and it runs before the host exists, so it cannot be a worker.
///
/// The server address is settled here and nowhere else. It arrives typed into
/// the setup window, is checked, and is then stored alongside the credentials —
/// because the credentials are only valid against the server that issued them,
/// and an agent later pointed somewhere else should fail clearly rather than
/// send somebody's screen to the wrong place. Every run after the first reads
/// the address back out of the credential store.
/// </remarks>
public sealed class DeviceEnroller
{
    private readonly ICredentialStore _store;
    private readonly IScreenSource _screen;
    private readonly Func<string, IOverseeServer> _serverFor;
    private readonly ILogger<DeviceEnroller> _logger;

    /// <param name="serverFor">
    /// Builds a client for the address the person typed. A factory because the
    /// address is not known until they type it, and because a test needs to
    /// stand in for the server without HTTP.
    /// </param>
    public DeviceEnroller(
        ICredentialStore store,
        IScreenSource screen,
        Func<string, IOverseeServer> serverFor,
        ILogger<DeviceEnroller> logger)
    {
        _store = store;
        _screen = screen;
        _serverFor = serverFor;
        _logger = logger;
    }

    /// <summary>
    /// The enroller the agent actually uses, over HTTP.
    /// </summary>
    /// <remarks>
    /// The token manager handed to the client is a throwaway and is never
    /// consulted: enrolment is the one call that carries no access token,
    /// because it is how the device gets one. It exists only because the client
    /// takes one for every other call.
    /// </remarks>
    public static DeviceEnroller Real(
        HttpClient http,
        ICredentialStore store,
        IScreenSource screen,
        IClock clock,
        ILoggerFactory loggers) =>
        new(
            store,
            screen,
            url => new OverseeServer(
                http,
                url,
                new TokenManager(
                    store,
                    new TokenRefreshClient(http, url),
                    clock,
                    loggers.CreateLogger<TokenManager>()),
                loggers.CreateLogger<OverseeServer>()),
            loggers.CreateLogger<DeviceEnroller>());

    /// <summary>
    /// Redeem a code and store what comes back.
    /// </summary>
    /// <returns>
    /// Whether the device is now able to connect, and the refusal code if not.
    /// </returns>
    public async Task<EnrolmentOutcome> EnrolAsync(
        string serverBaseUrl,
        string enrolmentCode,
        CancellationToken cancellationToken)
    {
        // Refused before the code is spent. A code works once, so sending it
        // over plain HTTP and only then objecting would cost the person a trip
        // back to their administrator.
        if (!AgentOptions.IsAcceptableTransport(serverBaseUrl))
        {
            _logger.LogWarning(
                "Refused to enrol against {Server}: Oversee only connects over HTTPS",
                serverBaseUrl);
            return new EnrolmentOutcome(Succeeded: false, Code: "tls_error");
        }

        var address = serverBaseUrl.TrimEnd('/');

        EnrolmentResult result;
        try
        {
            result = await _serverFor(address)
                .EnrolAsync(enrolmentCode, MachineDescription.Of(_screen), cancellationToken)
                .ConfigureAwait(false);
        }
        catch (ServerRefusedException refusal)
        {
            _logger.LogWarning("Enrolment refused: {Refusal}", refusal);
            return new EnrolmentOutcome(Succeeded: false, Code: refusal.Code ?? "unknown");
        }

        try
        {
            _store.Save(new DeviceCredentials(
                result.DeviceId,
                result.AccessToken,
                result.AccessExpiresAt,
                result.RefreshToken,
                result.RefreshExpiresAt,
                address));
        }
        catch (CredentialStoreException unstorable)
        {
            // The device now exists on the server and the code has been spent,
            // but this machine cannot prove who it is. Reported with its own
            // code because the obvious next action — retyping the code — is
            // the wrong one: it will be refused as already used.
            _logger.LogError(
                unstorable,
                "Device {DeviceId} enrolled but its credentials could not be stored",
                result.DeviceId);
            return new EnrolmentOutcome(Succeeded: false, Code: "local_storage_failed");
        }

        _logger.LogInformation(
            "Enrolled as device {DeviceId} ({Status}) against {Server}",
            result.DeviceId,
            result.DeviceStatus,
            address);

        return new EnrolmentOutcome(Succeeded: true, Code: null);
    }

    /// <summary>
    /// The server this agent is already enrolled against, or null.
    /// </summary>
    /// <remarks>
    /// Read from the credentials rather than from configuration, so there is
    /// one answer rather than two that can disagree.
    /// </remarks>
    public string? EnrolledServer() => _store.Load()?.ServerBaseUrl;
}
