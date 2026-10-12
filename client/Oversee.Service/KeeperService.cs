using System.Security.Principal;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;

namespace Oversee.Service;

/// <summary>
/// The part of Oversee that the person at the keyboard cannot end.
/// </summary>
/// <remarks>
/// Running as a Windows service under LocalSystem is the reason this exists: a
/// standard user is refused when they try to end it in Task Manager, where
/// ending the agent itself takes one click.
///
/// For now it only writes a heartbeat, so step 1 can be checked on a real
/// machine: install it, watch the log fill, and confirm a non-administrator
/// cannot stop it. Step 2 replaces the heartbeat with its real work —
/// launching the session agent and relaunching it whenever the person closes
/// it.
/// </remarks>
internal sealed class KeeperService : BackgroundService
{
    // Often enough to see it is alive, rarely enough that the log does not
    // grow for no reason while it has nothing else to do.
    private static readonly TimeSpan Heartbeat = TimeSpan.FromSeconds(30);

    private readonly ILogger<KeeperService> _log;

    public KeeperService(ILogger<KeeperService> log) => _log = log;

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        var identity = CurrentIdentity();
        _log.LogInformation("Oversee Agent service started, running as {Identity}.", identity);
        ServiceLog.Write($"service started, running as {identity}");

        using var timer = new PeriodicTimer(Heartbeat);
        do
        {
            ServiceLog.Write($"alive as {identity}");
        }
        while (await TickAsync(timer, stoppingToken).ConfigureAwait(false));

        _log.LogInformation("Oversee Agent service stopping.");
        ServiceLog.Write("service stopping");
    }

    /// <summary>Wait for the next beat, treating cancellation as a clean stop.</summary>
    private static async Task<bool> TickAsync(PeriodicTimer timer, CancellationToken token)
    {
        try
        {
            return await timer.WaitForNextTickAsync(token).ConfigureAwait(false);
        }
        catch (OperationCanceledException)
        {
            return false;
        }
    }

    /// <summary>
    /// Which account the service is running under, written to the log as proof.
    /// </summary>
    /// <remarks>
    /// The point of the whole step is that this says NT AUTHORITY\SYSTEM. A
    /// service that quietly ran as the logged-in user would be killable by
    /// that user, so recording the identity is how the log shows the
    /// protection is real.
    /// </remarks>
    private static string CurrentIdentity()
    {
        try
        {
            using var identity = WindowsIdentity.GetCurrent();
            return identity.Name;
        }
        catch (Exception exception) when (exception is not OutOfMemoryException)
        {
            return "unknown";
        }
    }
}
