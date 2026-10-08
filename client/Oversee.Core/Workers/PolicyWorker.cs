using Microsoft.Extensions.Logging;

namespace Oversee.Core.Workers;

/// <summary>
/// Keeps the agent's capture policy current, and reacts when the device is
/// revoked.
/// </summary>
/// <remarks>
/// Polls the server for the policy document, caches the last known good copy
/// so the agent still works offline, and never widens limits beyond the last
/// policy the server actually served (FR-L1). On revocation it stops capture
/// and purges the spool (FR-A3).
/// </remarks>
internal sealed class PolicyWorker(ILogger<PolicyWorker> logger) : AgentWorker(logger)
{
    protected override string WorkerName => nameof(PolicyWorker);
}
