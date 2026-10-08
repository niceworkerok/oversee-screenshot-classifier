using System.Windows;
using Microsoft.Extensions.Hosting;
using Oversee.Core.Hosting;

namespace Oversee.Agent;

/// <summary>
/// The desktop shell. Owns the window and tray UI; owns no capture logic.
/// </summary>
/// <remarks>
/// Everything that captures, spools or uploads lives in Oversee.Core so it can
/// be tested headless. This class exists to start that host, show the user
/// what is happening, and shut the host down cleanly on logout.
/// </remarks>
public partial class App : Application
{
    private IHost? _host;

    protected override async void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);

        _host = AgentHost.Create();
        await _host.StartAsync().ConfigureAwait(true);
    }

    protected override async void OnExit(ExitEventArgs e)
    {
        if (_host is not null)
        {
            // A clean stop matters: the spool database must be closed properly
            // or a restart can find it locked, and captures would be lost.
            await _host.StopAsync(TimeSpan.FromSeconds(10)).ConfigureAwait(true);
            _host.Dispose();
            _host = null;
        }

        base.OnExit(e);
    }
}
