using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Hosting.WindowsServices;
using Oversee.Service;

// One argument decides what this run is. install/uninstall/status talk to the
// Service Control Manager and exit; no argument (or "run") is what the SCM
// itself invokes, and starts the service.
var command = args.Length > 0 ? args[0].ToLowerInvariant() : "run";

switch (command)
{
    case "install":
        return ServiceControl.Install();
    case "uninstall":
        return ServiceControl.Uninstall();
    case "status":
        return ServiceControl.Status();
    case "run":
        break;
    default:
        await Console.Error.WriteLineAsync(
            $"Unknown command '{command}'. Use install, uninstall, status, "
            + "or no argument to run as a service.");
        return 1;
}

var builder = Host.CreateApplicationBuilder(args);

// Names the service to Windows and switches the host from a console lifetime
// to the SCM's. Running the exe directly from a terminal still works for
// debugging: this is a no-op unless Windows actually started it as a service.
builder.Services.AddWindowsService(options => options.ServiceName = ServiceIdentity.Name);
builder.Services.AddHostedService<KeeperService>();

var host = builder.Build();
host.Run();
return 0;
