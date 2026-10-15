using System.Net.Http;
using System.Net.Http.Headers;
using System.Text.Json;
using System.Threading;
using Microsoft.Extensions.Logging;
using Oversee.Core.Security;

namespace Oversee.Agent.Keeper;

/// <summary>What a supervisor wants this machine's agent to be doing.</summary>
internal enum RunState
{
    Run,
    Stopped,

    /// <summary>
    /// The server could not be asked, or has not been enrolled with yet. The
    /// keeper treats this as "keep doing what you were doing" rather than
    /// guessing, so a network blip never pauses or resumes a machine on its own.
    /// </summary>
    Unknown,
}

/// <summary>
/// Asks the server whether a supervisor has paused this machine.
/// </summary>
/// <remarks>
/// The keeper is its own process and does not share the agent's host, so it
/// makes this one small call itself. The token and the server address both come
/// from the same credential store the agent enrolled into — which the keeper,
/// running as LocalSystem, is allowed to read — so there is nothing to
/// configure separately.
/// </remarks>
internal sealed class KeeperStateClient : IDisposable
{
    private readonly ILogger _log;
    private readonly HttpClient _http = new() { Timeout = TimeSpan.FromSeconds(15) };
    private string _lastNote = string.Empty;

    public KeeperStateClient(ILogger log) => _log = log;

    public async Task<RunState> FetchAsync(CancellationToken cancellationToken)
    {
        DeviceCredentials? credentials;
        try
        {
            credentials = new DpapiCredentialStore(AgentPaths.DataDirectory()).Load();
        }
        catch (CredentialStoreException)
        {
            // Unreadable credentials are the agent's problem to surface, not a
            // reason for the keeper to change what it is doing.
            Note("state check: the stored credentials could not be read");
            return RunState.Unknown;
        }

        if (credentials is null)
        {
            // Not enrolled yet. The agent has to run for that to happen, so the
            // keeper leaves it running.
            Note("state check: not enrolled yet, leaving the agent running");
            return RunState.Unknown;
        }

        try
        {
            var url = $"{credentials.ServerBaseUrl.TrimEnd('/')}/api/v1/agent/state";
            using var request = new HttpRequestMessage(HttpMethod.Get, url);
            request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", credentials.Token);

            using var response = await _http.SendAsync(request, cancellationToken).ConfigureAwait(false);
            if (!response.IsSuccessStatusCode)
            {
                Note($"state check: server returned HTTP {(int)response.StatusCode}");
                return RunState.Unknown;
            }

            var body = await response.Content.ReadAsStringAsync(cancellationToken).ConfigureAwait(false);
            using var document = JsonDocument.Parse(body);
            var value = document.RootElement.GetProperty("run_state").GetString();
            Note($"state check: server says {value}");
            return value switch
            {
                "stopped" => RunState.Stopped,
                "run" => RunState.Run,
                _ => RunState.Unknown,
            };
        }
        catch (Exception exception)
            when (exception is HttpRequestException
                or TaskCanceledException
                or JsonException
                or KeyNotFoundException
                or InvalidOperationException)
        {
            Note($"state check: could not reach {credentials.ServerBaseUrl} ({exception.GetType().Name})");
            return RunState.Unknown;
        }
    }

    /// <summary>
    /// Write a line to the service log, but only when it changes.
    /// </summary>
    /// <remarks>
    /// The keeper asks every ten seconds, so writing each answer would bury the
    /// log. Writing only transitions — run to stopped, reachable to unreachable
    /// — leaves a short trail that says exactly what the keeper is seeing, which
    /// is what "stop did not work" needs to be diagnosable at all.
    /// </remarks>
    private void Note(string message)
    {
        if (message != _lastNote)
        {
            _lastNote = message;
            _log.LogInformation("{Note}", message);
            ServiceLog.Write(message);
        }
    }

    public void Dispose() => _http.Dispose();
}
