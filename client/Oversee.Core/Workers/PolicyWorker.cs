using Microsoft.Extensions.Logging;
using Oversee.Core.Policy;
using Oversee.Core.Time;
using Oversee.Core.Transparency;
using Oversee.Core.Upload;

namespace Oversee.Core.Workers;

/// <summary>
/// Keeps the agent's rules current.
/// </summary>
/// <remarks>
/// Polling is how a rule change reaches a fleet. An administrator adds an
/// application to the blocklist, and every agent picks it up at its next poll
/// — so the interval is the worst-case delay before a machine stops capturing
/// something it should not, which is why it is measured in minutes rather than
/// hours.
/// </remarks>
internal sealed class PolicyWorker(
    PolicyClient policy,
    MonitoringGate gate,
    IClock clock,
    ILogger<PolicyWorker> logger) : AgentWorker(logger)
{
    /// <summary>
    /// How often to poll before a policy has ever been fetched.
    /// </summary>
    /// <remarks>
    /// Shorter than the configured interval, because until the first poll
    /// succeeds the agent has no rules and is doing nothing. Waiting the full
    /// production interval to find that out would leave a freshly enrolled
    /// machine idle for minutes.
    /// </remarks>
    private static readonly TimeSpan UnconfiguredRetry = TimeSpan.FromSeconds(30);

    protected override string WorkerName => nameof(PolicyWorker);

    internal int Polls { get; private set; }

    protected override async Task RunAsync(CancellationToken stoppingToken)
    {
        while (!stoppingToken.IsCancellationRequested)
        {
            await PollOnceAsync(stoppingToken).ConfigureAwait(false);

            var wait = policy.HasPolicy ? policy.Current.PolicyPollInterval : UnconfiguredRetry;
            await clock.Delay(wait, stoppingToken).ConfigureAwait(false);
        }
    }

    internal async Task PollOnceAsync(CancellationToken cancellationToken)
    {
        try
        {
            await policy.RefreshAsync(cancellationToken).ConfigureAwait(false);
            Polls++;

        }
        catch (NoPolicyException)
        {
            // No cache and no server. Already logged by the policy client, and
            // the gate refuses capture on its own, so there is nothing to add.
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
        {
            throw;
        }
        catch (ServerRefusedException refusal) when (OverseeServer.IsCredentialRejection(refusal))
        {
            // The policy client lets this one through on purpose. The cached
            // rules stay in force while the shell enrols again.
            gate.DeviceUnknown(refusal.ToString());
        }
        catch (Exception exception)
        {
            Logger.LogDebug(exception, "A policy poll failed; the cached rules stay in force");
        }
    }
}
