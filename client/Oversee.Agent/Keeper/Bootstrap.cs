using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Security.Principal;

namespace Oversee.Agent.Keeper;

/// <summary>What happened when the single exe tried to set itself up.</summary>
internal enum InstallOutcome
{
    Installed,
    AlreadyInstalled,

    /// <summary>A UAC prompt was raised; the elevated copy does the real work.</summary>
    Elevating,

    /// <summary>The person declined the UAC prompt.</summary>
    Cancelled,
    Failed,
}

/// <summary>
/// Turns one downloaded exe, run once, into an installed, self-healing agent.
/// </summary>
/// <remarks>
/// The flow is: the developer runs the exe; if it is not yet installed and the
/// process is not elevated, it relaunches itself with a UAC prompt; the
/// elevated copy copies the program into Program Files and registers the
/// LocalSystem service, which then launches the agent in the session. From
/// then on the service keeps the agent alive.
///
/// Creating a service needs administrator rights, and Windows offers no silent
/// way to get them — that is the operating system refusing to let a program
/// quietly give itself SYSTEM. So the one UAC prompt is unavoidable, and it is
/// the only thing the person is asked.
///
/// Installed into Program Files on purpose: once there, a standard user cannot
/// replace the binary, so the thing the service launches cannot be swapped for
/// something else without administrator rights.
/// </remarks>
internal static class Bootstrap
{
    public static string InstallDirectory() =>
        Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "Oversee");

    public static string InstalledExe() => Path.Combine(InstallDirectory(), "Oversee.Agent.exe");

    public static bool IsInstalled() => ServiceControl.Exists();

    /// <summary>Set the service up, elevating first if necessary.</summary>
    public static InstallOutcome Install(out string message)
    {
        if (IsInstalled())
        {
            ServiceControl.Start();
            message = "Oversee is already set up on this computer and is running.";
            return InstallOutcome.AlreadyInstalled;
        }

        if (!IsElevated())
        {
            try
            {
                Relaunch("install");
                message = string.Empty;
                return InstallOutcome.Elevating;
            }
            catch (Win32Exception cancelled) when (cancelled.NativeErrorCode == 1223)
            {
                message =
                    "Oversee needs your approval to set itself up so it keeps running. "
                    + "Run it again and choose Yes on the Windows prompt.";
                return InstallOutcome.Cancelled;
            }
        }

        try
        {
            CopyIntoPlace();
        }
        catch (Exception exception) when (exception is IOException or UnauthorizedAccessException)
        {
            ServiceLog.Write($"install copy failed: {exception.Message}");
            message = "Oversee could not copy its files into place: " + exception.Message;
            return InstallOutcome.Failed;
        }

        if (ServiceControl.Create(InstalledExe()) != 0)
        {
            message = "Oversee copied its files but could not register its background service.";
            return InstallOutcome.Failed;
        }

        ServiceControl.Start();
        ServiceLog.Write("installed and started");
        message = "Oversee is set up and now running. It will keep itself running from now on.";
        return InstallOutcome.Installed;
    }

    /// <summary>Remove the service and the installed copy, elevating first.</summary>
    public static InstallOutcome Uninstall(out string message)
    {
        if (!IsElevated())
        {
            try
            {
                Relaunch("uninstall");
                message = string.Empty;
                return InstallOutcome.Elevating;
            }
            catch (Win32Exception cancelled) when (cancelled.NativeErrorCode == 1223)
            {
                message = "Removing Oversee needs administrator approval.";
                return InstallOutcome.Cancelled;
            }
        }

        ServiceControl.Stop();
        ServiceControl.Delete();
        TryRemoveInstallDirectory();
        ServiceLog.Write("uninstalled");
        message = "Oversee has been removed from this computer.";
        return InstallOutcome.Installed;
    }

    private static void CopyIntoPlace()
    {
        var source = Environment.ProcessPath
            ?? throw new IOException("This program has no path of its own to copy from.");
        var sourceDirectory = Path.GetDirectoryName(source)
            ?? throw new IOException("This program's folder could not be determined.");

        Directory.CreateDirectory(InstallDirectory());
        File.Copy(source, InstalledExe(), overwrite: true);

        // The server address lives beside the exe. Without it the installed
        // agent would not know where to connect, so it travels with the copy.
        var config = Path.Combine(sourceDirectory, "oversee.config.json");
        if (File.Exists(config))
        {
            File.Copy(config, Path.Combine(InstallDirectory(), "oversee.config.json"), overwrite: true);
        }
        else
        {
            ServiceLog.Write("no oversee.config.json beside the installer; the agent will stop and say so");
        }
    }

    private static void TryRemoveInstallDirectory()
    {
        // Best effort. The running service is this same exe in Program Files,
        // so its own file cannot be deleted until after it stops; leaving the
        // folder is harmless and the service is already gone.
        try
        {
            if (Directory.Exists(InstallDirectory()))
            {
                Directory.Delete(InstallDirectory(), recursive: true);
            }
        }
        catch (Exception exception) when (exception is IOException or UnauthorizedAccessException)
        {
            ServiceLog.Write($"could not remove {InstallDirectory()}: {exception.Message}");
        }
    }

    private static void Relaunch(string verb)
    {
        var start = new ProcessStartInfo
        {
            FileName = Environment.ProcessPath,
            Arguments = verb,
            UseShellExecute = true,
            Verb = "runas",
            WorkingDirectory = Path.GetDirectoryName(Environment.ProcessPath) ?? Environment.CurrentDirectory,
        };
        Process.Start(start);
    }

    private static bool IsElevated()
    {
        using var identity = WindowsIdentity.GetCurrent();
        return new WindowsPrincipal(identity).IsInRole(WindowsBuiltInRole.Administrator);
    }
}
