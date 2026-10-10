using System.Net.Http;
using Oversee.Api;
using Oversee.Core.Security;

namespace Oversee.Core.Upload;

/// <summary>
/// Calls the one endpoint that must not carry an access token.
/// </summary>
/// <remarks>
/// Separate from <see cref="OverseeServer"/> on purpose, and the reason is
/// structural rather than tidiness. Every other call needs a token, which
/// means asking the token manager for one; the refresh call is what the token
/// manager uses to get a token in the first place. Putting both on one class
/// makes the token manager depend on the server and the server depend on the
/// token manager, and a container resolving that cycle through factory
/// lambdas recurses until the stack overflows — the agent crashes before it
/// shows a window.
///
/// Found exactly that way: the host would not start, and the test host died
/// without an exception. Splitting the unauthenticated call out removes the
/// cycle rather than papering over it with a lazy resolve.
/// </remarks>
public sealed class TokenRefreshClient(HttpClient http, string baseUrl) : ITokenRefresher
{
    private readonly OverseeClient _client = new(baseUrl.TrimEnd('/'), http);

    public async Task<RefreshedTokens> RefreshAsync(
        string refreshToken,
        CancellationToken cancellationToken)
    {
        try
        {
            var response = await _client
                .RefreshTokenAsync(
                    new RefreshRequest { Refresh_token = refreshToken },
                    cancellationToken)
                .ConfigureAwait(false);

            return new RefreshedTokens(
                response.Access_token,
                response.Access_expires_at,
                response.Refresh_token,
                response.Refresh_expires_at);
        }
        catch (OverseeApiException api)
        {
            var code = OverseeServer.CodeFrom(api);

            throw new TokenRefreshRefusedException(
                api.Message,
                code,
                // Terminal means the device must enrol again: a reused
                // credential or a revoked device. Anything else is worth
                // another attempt, because the credential itself is still
                // good.
                isTerminal: Refusals.ResponseTo(code, api.StatusCode)
                    is RefusalResponse.StopAgent);
        }
        catch (Exception exception) when (exception is HttpRequestException
                                              or TaskCanceledException)
        {
            // Not terminal. The server may simply be unreachable, and the
            // credential has not been spent.
            throw new TokenRefreshRefusedException(
                $"The server could not be reached to refresh the token: {exception.Message}",
                code: "unreachable",
                isTerminal: false);
        }
    }
}
