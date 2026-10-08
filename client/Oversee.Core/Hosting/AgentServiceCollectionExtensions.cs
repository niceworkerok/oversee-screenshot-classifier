using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.DependencyInjection.Extensions;
using Oversee.Core.Time;
using Oversee.Core.Workers;

namespace Oversee.Core.Hosting;

/// <summary>
/// Registers the agent's services in one place.
/// </summary>
/// <remarks>
/// The WPF application and the test suite both call this, so what runs on a
/// workstation is what the tests exercise. If the two built their own service
/// graphs, a passing test would say nothing about the shipped agent.
/// </remarks>
public static class AgentServiceCollectionExtensions
{
    public static IServiceCollection AddOverseeAgent(this IServiceCollection services)
    {
        ArgumentNullException.ThrowIfNull(services);

        // TryAdd, so a test can substitute a fake clock before calling this.
        services.TryAddSingleton<IClock, SystemClock>();

        // Order of registration does not imply order of execution; the workers
        // coordinate through the spool and the policy, not through startup
        // sequence. See specs/design.md §7.2.
        services.AddHostedService<PolicyWorker>();
        services.AddHostedService<ActivityWorker>();
        services.AddHostedService<CaptureWorker>();
        services.AddHostedService<UploadWorker>();
        services.AddHostedService<TelemetryWorker>();

        return services;
    }
}
