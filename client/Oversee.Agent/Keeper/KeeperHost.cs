using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Hosting.WindowsServices;

namespace Oversee.Agent.Keeper;

/// <summary>
/// Runs this process as the keeper service.
/// </summary>
/// <remarks>
/// Reached only when the Service Control Manager started the process, so it is
/// safe to hand the lifetime to the SCM. No WPF is touched on this path; the
/// service has no desktop.
/// </remarks>
internal static class KeeperHost
{
    public static void Run()
    {
        var builder = Host.CreateApplicationBuilder();
        builder.Services.AddWindowsService(options => options.ServiceName = ServiceIdentity.Name);
        builder.Services.AddHostedService<KeeperService>();
        builder.Build().Run();
    }
}
