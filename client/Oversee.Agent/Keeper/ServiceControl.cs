using System.Diagnostics;
using System.IO;

namespace Oversee.Agent.Keeper;

/// <summary>
/// Registers and removes the service through the Service Control Manager.
/// </summary>
/// <remarks>
/// sc.exe rather than a hand-written installer, because the SCM is what
/// actually enforces the promise: a service under LocalSystem that a standard
/// user cannot stop. The binPath is just this executable — no arguments —
/// because the process tells it is a service from the SCM itself
/// (WindowsServiceHelpers.IsWindowsService), which avoids sc.exe's awkward
/// quoting of a path-with-arguments.
/// </remarks>
internal static class ServiceControl
{
    /// <summary>Whether the service is registered.</summary>
    public static bool Exists() => Run(quiet: true, "query", ServiceIdentity.Name) == 0;

    /// <summary>Create the service pointing at this executable, and set it up.</summary>
    public static int Create(string executable)
    {
        var created = Run(
            quiet: false,
            "create", ServiceIdentity.Name,
            "binPath=", executable,
            "obj=", "LocalSystem",
            "start=", "auto",
            "DisplayName=", ServiceIdentity.DisplayName);
        if (created != 0)
        {
            return created;
        }

        Run(quiet: true, "description", ServiceIdentity.Name, ServiceIdentity.Description);

        // Restart on crash, so a fault recovers without anyone logging in.
        Run(
            quiet: true,
            "failure", ServiceIdentity.Name,
            "reset=", "86400",
            "actions=", "restart/5000/restart/5000/restart/5000");
        return 0;
    }

    public static int Start() => Run(quiet: true, "start", ServiceIdentity.Name);

    public static int Stop() => Run(quiet: true, "stop", ServiceIdentity.Name);

    public static int Delete() => Run(quiet: true, "delete", ServiceIdentity.Name);

    /// <summary>
    /// Run sc.exe with the given arguments.
    /// </summary>
    /// <remarks>
    /// ArgumentList rather than a joined string, so a space in the path is
    /// quoted correctly. sc.exe's convention is a key ending in "=" followed by
    /// its value as a separate token, which is exactly how these arrive.
    /// </remarks>
    private static int Run(bool quiet, params string[] arguments)
    {
        var start = new ProcessStartInfo("sc.exe")
        {
            UseShellExecute = false,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            CreateNoWindow = true,
        };
        foreach (var argument in arguments)
        {
            start.ArgumentList.Add(argument);
        }

        try
        {
            using var process = Process.Start(start);
            if (process is null)
            {
                return 1;
            }

            var output = process.StandardOutput.ReadToEnd();
            process.StandardError.ReadToEnd();
            process.WaitForExit();

            if (!quiet && !string.IsNullOrWhiteSpace(output))
            {
                ServiceLog.Write(output.Trim());
            }

            return process.ExitCode;
        }
        catch (Exception exception) when (exception is System.ComponentModel.Win32Exception or IOException)
        {
            ServiceLog.Write($"sc.exe could not be run: {exception.Message}");
            return 1;
        }
    }
}
