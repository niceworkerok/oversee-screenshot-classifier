using System.IO;

namespace Oversee.Agent.Keeper;

/// <summary>
/// A plain text log under ProgramData, for confirming the keeper runs.
/// </summary>
/// <remarks>
/// The Windows Event Log carries the same lines through ILogger when running
/// under the Service Control Manager, but a file in a known place is what
/// somebody checking a workstation can read with one Get-Content. Under
/// ProgramData because the service runs as LocalSystem and has no profile of
/// its own.
/// </remarks>
internal static class ServiceLog
{
    private static readonly Lock Gate = new();

    public static string LogDirectory()
    {
        var root = Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData);
        var directory = Path.Combine(root, "Oversee", "Service");
        Directory.CreateDirectory(directory);
        return directory;
    }

    public static string LogFilePath() => Path.Combine(LogDirectory(), "service.log");

    /// <summary>Append one timestamped line, swallowing any failure to write.</summary>
    /// <remarks>
    /// A log that cannot be written must never take the keeper down. If the
    /// file is locked the line is lost and the keeper carries on; the Event Log
    /// still has it.
    /// </remarks>
    public static void Write(string message)
    {
        var line = $"{DateTimeOffset.Now:yyyy-MM-dd HH:mm:ss zzz}  {message}{Environment.NewLine}";
        lock (Gate)
        {
            try
            {
                File.AppendAllText(LogFilePath(), line);
            }
            catch (IOException)
            {
            }
            catch (UnauthorizedAccessException)
            {
            }
        }
    }
}
