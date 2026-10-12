using System.Diagnostics;
using System.Security.Principal;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;

namespace Oversee.Agent.Keeper;

/// <summary>
/// Keeps the agent running in the person's session, and cannot be ended by them.
/// </summary>
/// <remarks>
/// The self-heal. The service runs as LocalSystem, which a standard user
/// cannot stop, and every second it checks that the agent is present in the
/// active desktop session. End the agent in Task Manager and it is back within
/// a second or two; log in and it starts; after a reboot the service starts
/// itself and does the same. The only thing the person can kill — the agent —
/// reappears, and what brings it back is out of their reach.
///
/// It does not kill the agent when the service itself stops, because that is a
/// reboot or an administrator's action, and ending the agent then would only
/// open a gap the next boot immediately closes.
/// </remarks>
internal sealed class KeeperService : BackgroundService
{
    private static readonly TimeSpan Poll = TimeSpan.FromSeconds(1);
    private static readonly TimeSpan QuickExit = TimeSpan.FromSeconds(5);
    private static readonly TimeSpan MaxBackoff = TimeSpan.FromSeconds(60);
    private const int TicksBetweenStatus = 300;

    private readonly ILogger<KeeperService> _log;
    private readonly SessionAgent _agent;

    private IntPtr _process = IntPtr.Zero;
    private uint _session = NativeMethods.InvalidSession;
    private DateTimeOffset _startedAt;
    private int _quickExits;
    private DateTimeOffset _nextAttempt = DateTimeOffset.MinValue;
    private int _ticks;

    public KeeperService(ILogger<KeeperService> log)
    {
        _log = log;
        // The keeper and the agent are the same executable; relaunch this one.
        _agent = new SessionAgent(log, Environment.ProcessPath ?? string.Empty);
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        _log.LogInformation("Keeper started as {Identity}, watching {Agent}.", CurrentIdentity(), _agent.AgentExe);
        ServiceLog.Write($"keeper started as {CurrentIdentity()}; watching {_agent.AgentExe}");

        using var timer = new PeriodicTimer(Poll);
        do
        {
            try
            {
                Supervise();
            }
            catch (Exception exception) when (exception is not OperationCanceledException)
            {
                // One bad tick must never stop the loop; that would hand the
                // person the kill switch back.
                _log.LogError(exception, "A supervision tick failed");
            }
        }
        while (await TickAsync(timer, stoppingToken).ConfigureAwait(false));

        DropHandle();
        ServiceLog.Write("keeper stopping");
    }

    private void Supervise()
    {
        if (++_ticks % TicksBetweenStatus == 0)
        {
            ServiceLog.Write(_process != IntPtr.Zero
                ? $"watching agent in session {_session}"
                : "no agent to watch yet");
        }

        var active = NativeMethods.WTSGetActiveConsoleSessionId();
        if (active == NativeMethods.InvalidSession)
        {
            DropHandle();
            return;
        }

        // The console moved to a different session; our handle is for the old
        // one. Forget it and let the dup guard decide on the new session.
        if (_process != IntPtr.Zero && _session != active)
        {
            DropHandle();
        }

        if (_process != IntPtr.Zero)
        {
            if (SessionAgent.IsRunning(_process))
            {
                return;
            }

            var ranFor = DateTimeOffset.UtcNow - _startedAt;
            DropHandle();

            if (ranFor < QuickExit)
            {
                _quickExits++;
                _nextAttempt = DateTimeOffset.UtcNow + Backoff();
                _log.LogWarning("Agent exited after {Seconds:F1}s; backing off.", ranFor.TotalSeconds);
                ServiceLog.Write($"agent exited after {ranFor.TotalSeconds:F1}s; backing off {Backoff().TotalSeconds:F0}s");
            }
            else
            {
                _quickExits = 0;
                ServiceLog.Write("agent exited; relaunching");
            }
        }

        if (DateTimeOffset.UtcNow < _nextAttempt)
        {
            return;
        }

        // Do not start a second one. Only count agents in the active session,
        // which excludes this service's own process in session 0.
        if (AgentAlreadyInSession(active))
        {
            return;
        }

        var handle = _agent.Launch(active);
        if (handle != IntPtr.Zero)
        {
            _process = handle;
            _session = active;
            _startedAt = DateTimeOffset.UtcNow;
            _log.LogInformation("Launched the agent into session {Session}.", active);
            ServiceLog.Write($"launched agent into session {active}");
        }
    }

    private TimeSpan Backoff()
    {
        var seconds = Math.Min(MaxBackoff.TotalSeconds, 5 * Math.Pow(2, Math.Max(0, _quickExits - 1)));
        return TimeSpan.FromSeconds(seconds);
    }

    private void DropHandle()
    {
        if (_process != IntPtr.Zero)
        {
            NativeMethods.CloseHandle(_process);
            _process = IntPtr.Zero;
            _session = NativeMethods.InvalidSession;
        }
    }

    private static bool AgentAlreadyInSession(uint session)
    {
        foreach (var process in Process.GetProcessesByName("Oversee.Agent"))
        {
            try
            {
                if ((uint)process.SessionId == session)
                {
                    return true;
                }
            }
            catch (InvalidOperationException)
            {
                // Exited between the listing and the read. Not in the session.
            }
            finally
            {
                process.Dispose();
            }
        }

        return false;
    }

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
