using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;

namespace Oversee.Core.Workers;

/// <summary>
/// Shared lifecycle for the agent's long-running workers.
/// </summary>
/// <remarks>
/// All five workers share the same shape: announce themselves, run until the
/// host shuts down, and announce that they stopped. Having that in one place
/// means cooperative shutdown is implemented once, and a worker added later
/// cannot forget to honour the cancellation token.
///
/// Treating cancellation during shutdown as normal rather than as an error
/// matters: without it, every stop would log five exceptions and real failures
/// would be lost in the noise.
/// </remarks>
internal abstract class AgentWorker(ILogger logger) : BackgroundService
{
    protected ILogger Logger { get; } = logger;

    /// <summary>Name used in log lines. Usually the worker's own type name.</summary>
    protected abstract string WorkerName { get; }

    protected sealed override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        Logger.LogInformation("{Worker} started", WorkerName);
        try
        {
            await RunAsync(stoppingToken).ConfigureAwait(false);
        }
        catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested)
        {
            // Expected on shutdown, not a failure.
        }
        finally
        {
            Logger.LogInformation("{Worker} stopped", WorkerName);
        }
    }

    /// <summary>
    /// The worker's actual job. The default idles until shutdown, which is what
    /// every worker does until its own behaviour is implemented.
    /// </summary>
    protected virtual Task RunAsync(CancellationToken stoppingToken) =>
        Task.Delay(Timeout.InfiniteTimeSpan, stoppingToken);
}
