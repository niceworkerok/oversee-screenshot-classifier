using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;
using Oversee.Agent.Tests.Fakes;
using Oversee.Core.Hosting;
using Oversee.Core.Capture;
using Oversee.Core.Time;
using Oversee.Core.Transparency;
using Oversee.Core.Upload;

namespace Oversee.Agent.Tests;

public class AgentHostTests
{
    /// <summary>
    /// A host whose screen and network are fakes, in its own directory.
    /// </summary>
    /// <remarks>
    /// These tests are about composition and shutdown, not about capturing.
    /// Letting them reach the real screen and a real socket made them slow,
    /// order-dependent through a shared spool directory, and — once the
    /// workers became real — capable of crashing the test host.
    /// </remarks>
    private static IHost Isolated(Action<IServiceCollection>? extra = null)
    {
        var directory = Path.Combine(
            Path.GetTempPath(), "oversee-host-tests", Guid.NewGuid().ToString("N"));

        return AgentHost.Create(
            services =>
            {
                services.AddSingleton<IScreenSource>(new FakeScreenSource());
                services.AddSingleton<IOverseeServer>(new FakeOverseeServer());
                extra?.Invoke(services);
            },
            new AgentOptions("https://localhost", directory));
    }

    [Fact]
    public async Task Host_starts_and_stops_cleanly()
    {
        // The agent runs on someone's workstation and is stopped at logout,
        // at shutdown, and by the installer. A worker that hangs on stop
        // leaves a process holding the spool database open, which is how a
        // restart loses captures.
        using var host = Isolated();

        await host.StartAsync(CancellationToken.None);
        await host.StopAsync(CancellationToken.None);
    }

    [Fact]
    public async Task Host_stops_within_a_reasonable_time()
    {
        using var host = Isolated();
        await host.StartAsync(CancellationToken.None);

        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(5));
        await host.StopAsync(timeout.Token);

        Assert.False(timeout.IsCancellationRequested, "shutdown took longer than 5 seconds");
    }

    [Fact]
    public void Host_registers_every_worker()
    {
        // specs/design.md §7.2 names five; the live-frame sender is the sixth,
        // split out in V16 because it deliberately does not use the spool. A
        // missing one shows up as "captures stopped happening" rather than as
        // an error.
        using var host = Isolated();

        var workers = host.Services.GetServices<IHostedService>().ToList();

        Assert.Equal(6, workers.Count);
    }

    [Fact]
    public void Host_provides_the_real_clock_by_default()
    {
        using var host = Isolated();

        Assert.IsType<SystemClock>(host.Services.GetRequiredService<IClock>());
    }

    [Fact]
    public void A_caller_can_substitute_the_clock()
    {
        // This is what lets the whole pipeline be tested without waiting out
        // real capture intervals.
        var fake = new FakeClock();

        using var host = Isolated(services => services.AddSingleton<IClock>(fake));

        Assert.Same(fake, host.Services.GetRequiredService<IClock>());
    }

    [Fact]
    public void A_host_with_no_indicator_refuses_to_capture()
    {
        // The shell is what supplies the real tray icon, and a shell with a bug
        // in its startup must not quietly monitor somebody. This is the
        // failure that replaced an unresolvable dependency at startup: the
        // agent composes, the gate reports what is missing, and nothing is
        // captured.
        using var host = Isolated();

        var decision = host.Services.GetRequiredService<MonitoringGate>().MayCapture();

        Assert.False(decision.IsAllowed);
        Assert.Equal(CaptureVerdict.IndicatorMissing, decision.Verdict);
        Assert.IsType<NoIndicator>(host.Services.GetRequiredService<IMonitoringIndicator>());
    }

    [Fact]
    public void The_shells_indicator_is_the_one_the_gate_asks()
    {
        // One container, not two. The shell registers its tray icon and the
        // capture worker's gate has to be asking that same object — a UI copy
        // and a worker copy is how an icon ends up saying "paused" while
        // screenshots are still being taken.
        var indicator = new FakeIndicator();

        using var host = Isolated(
            services => services.AddSingleton<IMonitoringIndicator>(indicator));

        var gate = host.Services.GetRequiredService<MonitoringGate>();
        Assert.Equal(CaptureVerdict.IndicatorMissing, gate.MayCapture().Verdict);

        indicator.Show(IndicatorState.Recording);

        Assert.NotEqual(CaptureVerdict.IndicatorMissing, gate.MayCapture().Verdict);
        Assert.Same(indicator, host.Services.GetRequiredService<IMonitoringIndicator>());
    }

    [Fact]
    public async Task Starting_twice_is_not_required_to_work_but_disposal_is_safe()
    {
        // Guards against a worker that throws on dispose, which would surface
        // as a crash dialog on logout.
        var host = Isolated();
        await host.StartAsync(CancellationToken.None);
        await host.StopAsync(CancellationToken.None);

        host.Dispose();
        host.Dispose();
    }
}
