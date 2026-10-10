using System.Net.Http;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.DependencyInjection.Extensions;
using Microsoft.Extensions.Logging;
using Oversee.Core.Activity;
using Oversee.Core.Capture;
using Oversee.Core.Policy;
using Oversee.Core.Security;
using Oversee.Core.Spool;
using Oversee.Core.Time;
using Oversee.Core.Transparency;
using Oversee.Core.Upload;
using Oversee.Core.Workers;

namespace Oversee.Core.Hosting;

/// <summary>
/// Registers the agent's services in one place.
/// </summary>
/// <remarks>
/// The WPF application and the test suite both call this, so what runs on a
/// workstation is what the tests exercise. If the two built their own service
/// graphs, a passing test would say nothing about the shipped agent.
///
/// Everything uses TryAdd, so a caller can substitute a part before calling
/// this and have the real registration defer to it. That is how the tests
/// swap in a fake screen, a fake clock and a fake server without a parallel
/// composition root.
/// </remarks>
public static class AgentServiceCollectionExtensions
{
    public static IServiceCollection AddOverseeAgent(
        this IServiceCollection services,
        AgentOptions? options = null)
    {
        ArgumentNullException.ThrowIfNull(services);

        var settings = options ?? new AgentOptions(
            ServerBaseUrl: "https://localhost",
            DataDirectory: Path.Combine(Path.GetTempPath(), "Oversee", "Agent"));

        services.TryAddSingleton(settings);
        services.TryAddSingleton<IClock, SystemClock>();

        // Capture. The selector is what makes a better path droppable in
        // later without the workers knowing (specs/plan.md V16b).
        services.TryAddSingleton<IScreenSource>(_ =>
            new ScreenSourceSelector(new BitBltScreenSource()).Resolve());
        services.TryAddSingleton<IImageEncoder, WebPEncoder>();

        // Observation.
        services.TryAddSingleton<IForegroundWatcher, Win32ForegroundWatcher>();
        services.TryAddSingleton<IIdleDetector, Win32IdleDetector>();
        services.TryAddSingleton<ISessionWatcher, Win32SessionWatcher>();

        // Local storage. All three protect their files the same way; see
        // ProtectedFile for what that is and is not worth.
        services.TryAddSingleton<ICredentialStore>(
            _ => new DpapiCredentialStore(settings.DataDirectory));
        services.TryAddSingleton<IPolicyCache>(
            _ => new DpapiPolicyCache(settings.DataDirectory));
        services.TryAddSingleton<IPauseLedger>(
            _ => new DpapiPauseLedger(settings.DataDirectory));
        services.TryAddSingleton(provider =>
            new SpoolStore(settings.DataDirectory, provider.GetRequiredService<IClock>()));

        // One HttpClient for the agent's lifetime. A client per request
        // exhausts sockets on a machine that runs for weeks.
        services.TryAddSingleton(_ => new HttpClient { Timeout = TimeSpan.FromSeconds(60) });

        services.TryAddSingleton<BackoffPolicy>(_ => new BackoffPolicy());

        // OverseeServer is three things at once — the API, the policy source
        // and the token refresher — so it is registered once and resolved
        // under each interface. Separate instances would mean separate
        // HttpClients and separate single-flight gates, and the second of
        // those would defeat the reuse protection entirely.
        services.TryAddSingleton(provider => new OverseeServer(
            provider.GetRequiredService<HttpClient>(),
            settings.ServerBaseUrl,
            provider.GetRequiredService<TokenManager>(),
            provider.GetRequiredService<ILogger<OverseeServer>>()));
        services.TryAddSingleton<IOverseeServer>(p => p.GetRequiredService<OverseeServer>());
        services.TryAddSingleton<IPolicySource>(p => p.GetRequiredService<OverseeServer>());

        // The refresh endpoint is the one call that must not carry a token, so
        // it lives on its own client. Putting it on OverseeServer made the
        // token manager depend on the server and the server on the token
        // manager — a cycle the container resolved by recursing until the
        // stack overflowed, which crashed the agent before it showed a window.
        services.TryAddSingleton<ITokenRefresher>(provider => new TokenRefreshClient(
            provider.GetRequiredService<HttpClient>(), settings.ServerBaseUrl));

        // The shell supplies the real one — a tray icon needs a UI framework
        // that Oversee.Core must not reference. TryAdd means a shell that
        // registers its own wins, and a composition that forgot gets an agent
        // that refuses to capture and says so.
        services.TryAddSingleton<IMonitoringIndicator, NoIndicator>();

        services.TryAddSingleton<TokenManager>();
        services.TryAddSingleton<PolicyClient>();
        services.TryAddSingleton<MonitoringGate>();
        services.TryAddSingleton<PauseController>();

        // Order of registration does not imply order of execution; the workers
        // coordinate through the spool and the policy, not through startup
        // sequence. See specs/design.md §7.2.
        services.AddHostedService<PolicyWorker>();
        services.AddHostedService<ActivityWorker>();
        services.AddHostedService<CaptureWorker>();
        services.AddHostedService<UploadWorker>();
        services.AddHostedService<LiveFrameWorker>();
        services.AddHostedService<TelemetryWorker>();

        return services;
    }
}
