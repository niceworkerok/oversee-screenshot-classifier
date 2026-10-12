using System.ComponentModel;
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

    // The supervisor's stop and resume do not need to land instantly, so the
    // server is asked every ten seconds rather than every one. That is the
    // whole network cost of the feature: one tiny request every ten seconds.
    private const int TicksBetweenStatePolls = 10;

    private readonly ILogger<KeeperService> _log;
    private readonly SessionAgent _agent;
    private readonly KeeperStateClient _state;

    private IntPtr _process = IntPtr.Zero;
    private uint _session = NativeMethods.InvalidSession;
    private DateTimeOffset _startedAt;
    private int _quickExits;
    private DateTimeOffset _nextAttempt = DateTimeOffset.MinValue;
    private int _ticks;
    private RunState _wanted = RunState.Run;

    public KeeperService(ILogger<KeeperService> log)
    {
        _log = log;
        // The keeper and the agent are the same executable; relaunch this one.
        _agent = new SessionAgent(log, Environment.ProcessPath ?? string.Empty);
        _state = new KeeperStateClient(log);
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
                await SuperviseAsync(stoppingToken).ConfigureAwait(false);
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
        _state.Dispose();
        ServiceLog.Write("keeper stopping");
    }

    private async Task SuperviseAsync(CancellationToken token)
    {
        _ticks++;

        if (_ticks % TicksBetweenStatus == 0)
        {
            ServiceLog.Write(_process != IntPtr.Zero
                ? $"watching agent in session {_session}"
                : "no agent to watch yet");
        }

        // Ask the server what the supervisor wants, starting on the first tick
        // so a machine that booted while paused does not flash the agent up
        // before it learns it should be stopped.
        if (_ticks % TicksBetweenStatePolls == 1)
        {
            var polled = await _state.FetchAsync(token).ConfigureAwait(false);
            if (polled != RunState.Unknown && polled != _wanted)
            {
                _wanted = polled;
                ServiceLog.Write(_wanted == RunState.Stopped
                    ? "supervisor paused this machine; stopping the agent"
                    : "supervisor resumed this machine; starting the agent");
            }
        }

        var active = NativeMethods.WTSGetActiveConsoleSessionId();
        if (active == NativeMethods.InvalidSession)
        {
            DropHandle();
            return;
        }

        // Paused by a supervisor. Keep the agent stopped — end it if it is
        // running, and relaunch nothing — until the state flips back.
        if (_wanted == RunState.Stopped)
        {
            StopAgentsInSession(active);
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

    /// <summary>
    /// End any agent in the session and stop tracking it, for a supervisor's pause.
    /// </summary>
    /// <remarks>
    /// A hard termination, which for a deliberate pause is the right cost: every
    /// screenshot already taken is in the spool on disk and uploads when the
    /// machine resumes, so nothing captured is lost. The one thing that does not
    /// survive is the activity interval open at the moment of the pause, and a
    /// truncated interval at the point someone chose to stop is exactly what
    /// happened. Run every tick while paused, so an agent started by any other
    /// means is taken back down too.
    /// </remarks>
    private void StopAgentsInSession(uint session)
    {
        foreach (var process in Process.GetProcessesByName("Oversee.Agent"))
        {
            try
            {
                if ((uint)process.SessionId == session)
                {
                    process.Kill();
                }
            }
            catch (Exception exception) when (exception is InvalidOperationException or Win32Exception)
            {
                // Already gone, or could not be ended. Nothing to do: the next
                // tick looks again.
            }
            finally
            {
                process.Dispose();
            }
        }

        DropHandle();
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
