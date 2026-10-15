using Microsoft.Extensions.Hosting.WindowsServices;
using Oversee.Agent.Keeper;
using Oversee.Core.Capture;

namespace Oversee.Agent;

/// <summary>
/// The one process, three jobs: service, installer, or agent.
/// </summary>
/// <remarks>
/// One downloaded exe does everything, so the first thing it does is work out
/// which job this run is. The Service Control Manager starts it with no window
/// and that is the keeper; a person double-clicking a fresh download installs
/// it; the service launches it again with "agent" to show the tray icon and
/// capture.
///
/// A custom entry point rather than WPF's generated one, because WPF would
/// start its message pump before this decision could be made, and the service
/// must never create a window.
/// </remarks>
internal static class EntryPoint
{
    [STAThread]
    public static int Main(string[] args)
    {
        // First, before WPF. Per-monitor DPI awareness has to be set before any
        // window exists, or Windows refuses it as "already set" and the screen
        // is captured at the logical size — cropped or softened on a scaled
        // display. Doing it here beats WPF to it; the capture pipeline's own
        // Ensure() call then finds it already done.
        DpiAwareness.Ensure();

        // Started by the Service Control Manager: be the keeper, touch no UI.
        if (WindowsServiceHelpers.IsWindowsService())
        {
            KeeperHost.Run();
            return 0;
        }

        var mode = args.Length > 0 ? args[0].ToLowerInvariant() : string.Empty;
        return mode switch
        {
            "agent" => RunAgent(),
            "install" => Finish(Bootstrap.Install(out var m), m),
            "uninstall" => Finish(Bootstrap.Uninstall(out var m), m),
            // A bare double-click: install on first run, otherwise just show the
            // agent (harmless if the service is already running one too — it is
            // the same window the person would expect).
            "" => Bootstrap.IsInstalled() ? RunAgent() : Finish(Bootstrap.Install(out var m), m),
            _ => Unknown(mode),
        };
    }

    private static int RunAgent()
    {
        var app = new App();
        app.InitializeComponent();
        return app.Run();
    }

    private static int Finish(InstallOutcome outcome, string message)
    {
        // Nothing to say while the elevated copy does the work; it will report.
        if (outcome != InstallOutcome.Elevating && !string.IsNullOrEmpty(message))
        {
            Tell(message, outcome == InstallOutcome.Failed);
        }

        return outcome == InstallOutcome.Failed ? 1 : 0;
    }

    private static int Unknown(string mode)
    {
        Tell($"Oversee does not understand the option '{mode}'.", isError: true);
        return 1;
    }

    private static void Tell(string message, bool isError)
    {
        System.Windows.MessageBox.Show(
            message,
            "Oversee",
            System.Windows.MessageBoxButton.OK,
            isError ? System.Windows.MessageBoxImage.Warning : System.Windows.MessageBoxImage.Information);
    }
}
