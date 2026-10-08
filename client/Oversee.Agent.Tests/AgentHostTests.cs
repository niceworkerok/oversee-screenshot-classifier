using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;
using Oversee.Agent.Tests.Fakes;
using Oversee.Core.Hosting;
using Oversee.Core.Time;

namespace Oversee.Agent.Tests;

public class AgentHostTests
{
    [Fact]
    public async Task Host_starts_and_stops_cleanly()
    {
        // The agent runs on someone's workstation and is stopped at logout,
        // at shutdown, and by the installer. A worker that hangs on stop
        // leaves a process holding the spool database open, which is how a
        // restart loses captures.
        using var host = AgentHost.Create();

        await host.StartAsync(CancellationToken.None);
        await host.StopAsync(CancellationToken.None);
    }

    [Fact]
    public async Task Host_stops_within_a_reasonable_time()
    {
        using var host = AgentHost.Create();
        await host.StartAsync(CancellationToken.None);

        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(5));
        await host.StopAsync(timeout.Token);

        Assert.False(timeout.IsCancellationRequested, "shutdown took longer than 5 seconds");
    }

    [Fact]
    public void Host_registers_all_five_workers()
    {
        // specs/design.md §7.2 names five workers. A missing one is the kind
        // of omission that shows up as "captures stopped happening" rather
        // than as an error.
        using var host = AgentHost.Create();

        var workers = host.Services.GetServices<IHostedService>().ToList();

        Assert.Equal(5, workers.Count);
    }

    [Fact]
    public void Host_provides_the_real_clock_by_default()
    {
        using var host = AgentHost.Create();

        Assert.IsType<SystemClock>(host.Services.GetRequiredService<IClock>());
    }

    [Fact]
    public void A_caller_can_substitute_the_clock()
    {
        // This is what lets the whole pipeline be tested without waiting out
        // real capture intervals.
        var fake = new FakeClock();

        using var host = AgentHost.Create(services => services.AddSingleton<IClock>(fake));

        Assert.Same(fake, host.Services.GetRequiredService<IClock>());
    }

    [Fact]
    public async Task Starting_twice_is_not_required_to_work_but_disposal_is_safe()
    {
        // Guards against a worker that throws on dispose, which would surface
        // as a crash dialog on logout.
        var host = AgentHost.Create();
        await host.StartAsync(CancellationToken.None);
        await host.StopAsync(CancellationToken.None);

        host.Dispose();
        host.Dispose();
    }
}
