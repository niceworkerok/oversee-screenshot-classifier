using System.Diagnostics;
using System.Security.Principal;

namespace Oversee.Service;

/// <summary>
/// Registers and removes the service with the Service Control Manager.
/// </summary>
/// <remarks>
/// sc.exe rather than a hand-written installer, because the SCM is the thing
/// that actually enforces what this feature promises: a service under
/// LocalSystem that a standard user cannot stop. Creating or deleting one
/// needs administrator rights, so each command checks for them first and says
/// so in a sentence rather than failing with sc.exe's bare "Access is denied".
///
/// This is here for development and will be driven by the installer in step 4.
/// It is kept because it is also the honest way to remove the service by hand.
/// </remarks>
internal static class ServiceControl
{
    public static int Install()
    {
        if (!IsElevated())
        {
            return NeedsAdmin("install");
        }

        var executable = Environment.ProcessPath;
        if (string.IsNullOrWhiteSpace(executable))
        {
            Console.Error.WriteLine("Cannot find this program's own path, so it cannot install itself.");
            return 1;
        }

        // LocalSystem is what puts it beyond a standard user's reach; auto
        // brings it back after every reboot.
        var created = Sc(
            "create", ServiceIdentity.Name,
            "binPath=", executable,
            "obj=", "LocalSystem",
            "start=", "auto",
            "DisplayName=", ServiceIdentity.DisplayName);
        if (created != 0)
        {
            Console.Error.WriteLine("Could not create the service. It may already be installed.");
            return created;
        }

        Sc("description", ServiceIdentity.Name, ServiceIdentity.Description);

        // Restart on crash, so a fault recovers without anyone logging in.
        // reset= 86400 forgets the failure count after a quiet day.
        Sc(
            "failure", ServiceIdentity.Name,
            "reset=", "86400",
            "actions=", "restart/5000/restart/5000/restart/5000");

        var started = Sc("start", ServiceIdentity.Name);
        Console.WriteLine(started == 0
            ? $"Installed and started '{ServiceIdentity.DisplayName}'."
            : $"Installed '{ServiceIdentity.DisplayName}'. It will start on the next boot.");
        return 0;
    }

    public static int Uninstall()
    {
        if (!IsElevated())
        {
            return NeedsAdmin("uninstall");
        }

        // Stop first; a running service cannot be deleted. A failure here is
        // fine — it usually means it was not running.
        Sc("stop", ServiceIdentity.Name);
        var deleted = Sc("delete", ServiceIdentity.Name);
        Console.WriteLine(deleted == 0
            ? $"Removed '{ServiceIdentity.DisplayName}'."
            : "Could not remove the service. It may not be installed.");
        return deleted;
    }

    public static int Status() => Sc("query", ServiceIdentity.Name);

    private static int NeedsAdmin(string verb)
    {
        Console.Error.WriteLine(
            $"Oversee needs administrator rights to {verb} its service. "
            + "Run this from an elevated prompt (right-click the terminal, Run as administrator).");
        return 1;
    }

    private static bool IsElevated()
    {
        using var identity = WindowsIdentity.GetCurrent();
        return new WindowsPrincipal(identity).IsInRole(WindowsBuiltInRole.Administrator);
    }

    /// <summary>
    /// Run sc.exe with the given arguments, echoing what it says.
    /// </summary>
    /// <remarks>
    /// ArgumentList rather than a joined string, so a space in the executable
    /// path is quoted correctly. sc.exe's own convention is a key with a
    /// trailing "=" followed by the value as a separate token ("binPath="
    /// then the path), which is exactly how these come through.
    /// </remarks>
    private static int Sc(params string[] arguments)
    {
        var start = new ProcessStartInfo("sc.exe")
        {
            UseShellExecute = false,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
        };
        foreach (var argument in arguments)
        {
            start.ArgumentList.Add(argument);
        }

        using var process = Process.Start(start);
        if (process is null)
        {
            Console.Error.WriteLine("Could not run sc.exe to manage the service.");
            return 1;
        }

        var output = process.StandardOutput.ReadToEnd();
        var error = process.StandardError.ReadToEnd();
        process.WaitForExit();

        if (!string.IsNullOrWhiteSpace(output))
        {
            Console.Write(output);
        }

        if (process.ExitCode != 0 && !string.IsNullOrWhiteSpace(error))
        {
            Console.Error.Write(error);
        }

        return process.ExitCode;
    }
}
