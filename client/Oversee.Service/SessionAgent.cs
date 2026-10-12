using System.ComponentModel;
using System.Runtime.InteropServices;
using Microsoft.Extensions.Logging;
using Oversee.Service.Interop;

namespace Oversee.Service;

/// <summary>
/// Starts the agent in a person's desktop session, from the session-0 service.
/// </summary>
/// <remarks>
/// The sequence is fixed and each step has a reason. WTSQueryUserToken gets the
/// token of whoever is at the console; DuplicateTokenEx turns it into a primary
/// token, which is the only kind CreateProcessAsUser accepts; CreateEnvironmentBlock
/// builds that user's environment so the agent sees their TEMP and profile
/// rather than SYSTEM's; and the desktop is named winsta0\default so the tray
/// icon actually appears. Miss any one and the launch either fails or puts the
/// agent somewhere no one can see.
/// </remarks>
internal sealed class SessionAgent
{
    private readonly ILogger _log;

    public SessionAgent(ILogger log, string agentPath)
    {
        _log = log;
        AgentPath = agentPath;
    }

    /// <summary>The executable this launches.</summary>
    public string AgentPath { get; }

    /// <summary>
    /// Where the agent sits by default: beside this service's own executable,
    /// which is how step 4's installer lays them out.
    /// </summary>
    /// <remarks>
    /// Overridable with OVERSEE_AGENT_PATH, so the two can be built into
    /// separate bin folders and still find each other while testing.
    /// </remarks>
    public static string DefaultAgentPath()
    {
        var overridden = Environment.GetEnvironmentVariable("OVERSEE_AGENT_PATH");
        if (!string.IsNullOrWhiteSpace(overridden))
        {
            return overridden;
        }

        return Path.Combine(AppContext.BaseDirectory, "Oversee.Agent.exe");
    }

    /// <summary>
    /// Launch into one session. Returns the process handle, or zero if it could
    /// not start — which includes the ordinary case of no one being logged in.
    /// </summary>
    /// <remarks>
    /// The caller owns the returned handle and closes it. A zero return is not
    /// an error to shout about: at the login screen there is simply no user
    /// token to borrow, and the supervision loop just tries again next tick.
    /// </remarks>
    public IntPtr Launch(uint sessionId)
    {
        if (!File.Exists(AgentPath))
        {
            _log.LogError("The agent is not where the service expects it: {Path}", AgentPath);
            return IntPtr.Zero;
        }

        var userToken = IntPtr.Zero;
        var primaryToken = IntPtr.Zero;
        var environment = IntPtr.Zero;
        try
        {
            if (!NativeMethods.WTSQueryUserToken(sessionId, out userToken))
            {
                // Usually "no one is signed in to this session yet". Debug, not
                // warning, so a logged-off machine does not fill the log.
                _log.LogDebug(
                    "No user token for session {Session} ({Error})",
                    sessionId,
                    Marshal.GetLastWin32Error());
                return IntPtr.Zero;
            }

            if (!NativeMethods.DuplicateTokenEx(
                    userToken,
                    NativeMethods.LaunchTokenAccess,
                    IntPtr.Zero,
                    NativeMethods.SecurityImpersonationLevel.SecurityIdentification,
                    NativeMethods.TokenType.TokenPrimary,
                    out primaryToken))
            {
                _log.LogWarning("Could not duplicate the user token ({Error})", Marshal.GetLastWin32Error());
                return IntPtr.Zero;
            }

            if (!NativeMethods.CreateEnvironmentBlock(out environment, primaryToken, false))
            {
                _log.LogWarning("Could not build the user environment ({Error})", Marshal.GetLastWin32Error());
                environment = IntPtr.Zero;
                return IntPtr.Zero;
            }

            var startup = new NativeMethods.StartupInfo
            {
                cb = Marshal.SizeOf<NativeMethods.StartupInfo>(),
                // The interactive desktop. Without this the process starts on a
                // desktop no one is looking at and the indicator never shows.
                lpDesktop = @"winsta0\default",
            };

            var started = NativeMethods.CreateProcessAsUser(
                primaryToken,
                AgentPath,
                null,
                IntPtr.Zero,
                IntPtr.Zero,
                false,
                NativeMethods.CreateUnicodeEnvironment,
                environment,
                Path.GetDirectoryName(AgentPath),
                ref startup,
                out var process);

            if (!started)
            {
                _log.LogWarning("CreateProcessAsUser failed ({Error})", Marshal.GetLastWin32Error());
                return IntPtr.Zero;
            }

            // The thread handle is of no use here; the process handle is kept so
            // the loop can tell when the agent exits.
            NativeMethods.CloseHandle(process.hThread);
            return process.hProcess;
        }
        catch (Win32Exception exception)
        {
            _log.LogError(exception, "Launching the agent threw");
            return IntPtr.Zero;
        }
        finally
        {
            if (environment != IntPtr.Zero)
            {
                NativeMethods.DestroyEnvironmentBlock(environment);
            }

            if (primaryToken != IntPtr.Zero)
            {
                NativeMethods.CloseHandle(primaryToken);
            }

            if (userToken != IntPtr.Zero)
            {
                NativeMethods.CloseHandle(userToken);
            }
        }
    }

    /// <summary>Whether a process handle still refers to a running process.</summary>
    public static bool IsRunning(IntPtr processHandle) =>
        NativeMethods.WaitForSingleObject(processHandle, 0) == NativeMethods.WaitTimeout;
}
