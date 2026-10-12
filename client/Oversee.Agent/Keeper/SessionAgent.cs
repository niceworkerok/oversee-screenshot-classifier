using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using Microsoft.Extensions.Logging;

namespace Oversee.Agent.Keeper;

/// <summary>
/// Starts the agent in a person's desktop session, from the session-0 service.
/// </summary>
/// <remarks>
/// The agent and the keeper are the same executable in two modes, so this
/// launches this very program again with the <c>agent</c> argument. The
/// sequence is fixed: WTSQueryUserToken gets the token of whoever is at the
/// console, DuplicateTokenEx turns it into the primary token CreateProcessAsUser
/// requires, CreateEnvironmentBlock gives the agent that user's environment
/// rather than SYSTEM's, and the desktop is named winsta0\default so the tray
/// icon actually appears.
/// </remarks>
internal sealed class SessionAgent
{
    private readonly ILogger _log;

    public SessionAgent(ILogger log, string agentExe)
    {
        _log = log;
        AgentExe = agentExe;
    }

    /// <summary>The executable launched into the session — this program itself.</summary>
    public string AgentExe { get; }

    /// <summary>
    /// Launch into one session. Returns the process handle, or zero if it could
    /// not start — which includes the ordinary case of no one being logged in.
    /// </summary>
    public IntPtr Launch(uint sessionId)
    {
        if (!File.Exists(AgentExe))
        {
            _log.LogError("The agent executable is missing: {Path}", AgentExe);
            return IntPtr.Zero;
        }

        var userToken = IntPtr.Zero;
        var primaryToken = IntPtr.Zero;
        var environment = IntPtr.Zero;
        try
        {
            if (!NativeMethods.WTSQueryUserToken(sessionId, out userToken))
            {
                // Usually "no one is signed in yet". Debug, not warning, so a
                // logged-off machine does not fill the log.
                _log.LogDebug(
                    "No user token for session {Session} ({Error})", sessionId, Marshal.GetLastWin32Error());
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
                lpDesktop = @"winsta0\default",
            };

            // The "agent" argument makes the launched copy run as the UI agent
            // rather than re-entering the installer. The command line must lead
            // with the program itself.
            var commandLine = $"\"{AgentExe}\" agent";

            var started = NativeMethods.CreateProcessAsUser(
                primaryToken,
                AgentExe,
                commandLine,
                IntPtr.Zero,
                IntPtr.Zero,
                false,
                NativeMethods.CreateUnicodeEnvironment,
                environment,
                Path.GetDirectoryName(AgentExe),
                ref startup,
                out var process);

            if (!started)
            {
                _log.LogWarning("CreateProcessAsUser failed ({Error})", Marshal.GetLastWin32Error());
                return IntPtr.Zero;
            }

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

    public static bool IsRunning(IntPtr processHandle) =>
        NativeMethods.WaitForSingleObject(processHandle, 0) == NativeMethods.WaitTimeout;
}
