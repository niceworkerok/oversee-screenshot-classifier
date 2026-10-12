namespace Oversee.Service;

/// <summary>
/// A plain text log under ProgramData, for confirming the service runs.
/// </summary>
/// <remarks>
/// Deliberately simple. The Windows Event Log carries the same lines through
/// ILogger when running under the Service Control Manager, but a file in a
/// known place is what somebody checking a workstation can read with one
/// Get-Content, without opening the Event Viewer. The later steps record
/// relaunches here too.
///
/// Under ProgramData rather than a user profile, because the service runs as
/// LocalSystem and has no profile of its own, and because the file should
/// survive any one person's account being reset.
/// </remarks>
internal static class ServiceLog
{
    private static readonly Lock Gate = new();

    /// <summary>The folder the service keeps its files in, created if absent.</summary>
    public static string LogDirectory()
    {
        var root = Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData);
        var directory = Path.Combine(root, "Oversee", "Service");
        Directory.CreateDirectory(directory);
        return directory;
    }

    /// <summary>The log file itself.</summary>
    public static string LogFilePath() => Path.Combine(LogDirectory(), "service.log");

    /// <summary>Append one timestamped line, swallowing any failure to write.</summary>
    /// <remarks>
    /// A log that cannot be written must never take the service down. If the
    /// file is locked or the directory is unreachable, the line is lost and
    /// the service carries on; the Event Log still has the same information.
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
