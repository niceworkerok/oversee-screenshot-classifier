using System.IO;
using System.Net.Http;
using System.Windows;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Logging.Abstractions;
using Oversee.Agent.Tray;
using Oversee.Agent.Views;
using Oversee.Core.Capture;
using Oversee.Core.Hosting;
using Oversee.Core.Policy;
using Oversee.Core.Security;
using Oversee.Core.Time;
using Oversee.Core.Transparency;
using Oversee.Core.Upload;

namespace Oversee.Agent;

/// <summary>
/// The desktop shell. Owns the tray icon and the windows; owns no capture
/// logic.
/// </summary>
/// <remarks>
/// Everything that captures, spools or uploads lives in Oversee.Core so it can
/// be tested headless, and an architecture test keeps it that way. This class
/// shows the person what is happening, gives them the controls the product
/// promises, and starts the host that does the work.
///
/// The indicator comes up before anything else and the agent shuts down if it
/// cannot be shown. That ordering is the point rather than a detail: there is
/// no moment in this agent's life where it is running without a visible sign of
/// it (specs/constitution.md P1).
///
/// One container, not two. The tray icon is registered into the host as the
/// monitoring indicator, so the gate the capture worker asks and the icon the
/// person looks at are the same object. The alternative — a UI copy and a
/// worker copy — is how an icon ends up saying "not monitoring" while
/// screenshots are still being taken.
/// </remarks>
public partial class App : Application
{
    private readonly IClock _clock = new SystemClock();

    private ILoggerFactory _loggers = NullLoggerFactory.Instance;
    private HttpClient? _http;
    private IScreenSource? _screen;
    private ICredentialStore? _credentials;
    private DeviceEnroller? _enroller;
    private IHost? _host;
    private string _data = string.Empty;

    private TrayIconController? _tray;
    private MonitoringGate? _gate;
    private PolicyClient? _policy;
    private IOverseeServer? _server;
    private string _registeredName = string.Empty;

    protected override void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);

        _data = AgentPaths.DataDirectory();
        _loggers = LoggerFactory.Create(
            builder => builder.AddDebug().SetMinimumLevel(LogLevel.Debug));

        _http = new HttpClient { Timeout = TimeSpan.FromSeconds(60) };
        _screen = ScreenSourceSelector.ForThisMachine();
        _credentials = new DpapiCredentialStore(_data);
        _enroller = DeviceEnroller.Real(_http, _credentials, _screen, _loggers);

        _tray = new TrayIconController(changeName: ChangeRegisteredName);

        try
        {
            // Before anything else. An agent that cannot show its indicator
            // must not reach the point of capturing, and the only honest
            // response is to stop.
            _tray.Show(IndicatorState.Stopped);
        }
        catch (IndicatorUnavailableException unavailable)
        {
            MessageBox.Show(
                unavailable.Message,
                "Oversee cannot start",
                MessageBoxButton.OK,
                MessageBoxImage.Error);
            Shutdown(1);
            return;
        }

        PromoteIndicator();

        // The rest is asynchronous — enrolment and the first policy fetch both
        // talk to the server — so it continues on the dispatcher rather than
        // blocking the UI thread inside OnStartup.
        _ = StartAsync();
    }

    /// <summary>
    /// Ask Windows to keep the indicator on the taskbar.
    /// </summary>
    /// <remarks>
    /// After the icon exists, because Windows only records a taskbar
    /// preference for an icon it has already seen.
    /// </remarks>
    private void PromoteIndicator()
    {
        var log = _loggers.CreateLogger<App>();
        var executable = Environment.ProcessPath;

        if (string.IsNullOrWhiteSpace(executable))
        {
            log.LogWarning(
                "This process has no executable path, so the indicator's taskbar preference "
                + "cannot be set.");
            return;
        }

        var promotion = IndicatorPromotion.Promote(executable);
        log.LogInformation("{Promotion}", IndicatorPromotion.Describe(promotion));
    }

    /// <summary>
    /// Get from "running with an indicator" to "monitoring", or stop visibly.
    /// </summary>
    /// <remarks>
    /// Every exit from this method leaves the person with an indicator that
    /// tells them the truth. There is no path that ends with a hidden agent and
    /// none that ends with capture before the notice has been accepted.
    /// </remarks>
    private async Task StartAsync()
    {
        var log = _loggers.CreateLogger<App>();

        try
        {
            // Where this agent belongs, from the file beside the executable.
            // Nothing else runs until this is known: an agent that invented an
            // address would either do nothing or send somebody's screen
            // somewhere nobody chose.
            AgentConfiguration configuration;
            try
            {
                configuration = AgentConfiguration.Load();
            }
            catch (AgentConfigurationException unconfigured)
            {
                log.LogError(unconfigured, "The agent is not configured");
                StopVisibly(unconfigured.Message);
                return;
            }

            // Three outcomes, not two. Already enrolled; never enrolled, so
            // offer setup; or enrolled with credentials that cannot be read,
            // which must not be answered by offering a fresh setup — that
            // would hide tampering behind a new enrolment.
            if (!TryReadEnrolledServer(log, out var server))
            {
                return;
            }

            // Enrolled, but against somewhere else. Refused rather than
            // silently re-pointed: the credentials are only valid where they
            // were issued, and quietly sending this screen to a different
            // server is the worst thing this agent could do.
            if (server is not null
                && !server.Equals(configuration.ServerBaseUrl, StringComparison.OrdinalIgnoreCase))
            {
                log.LogError(
                    "Enrolled against {Enrolled} but configured for {Configured}",
                    server,
                    configuration.ServerBaseUrl);

                StopVisibly(
                    $"This computer was set up against {server}, but Oversee is now configured "
                    + $"for {configuration.ServerBaseUrl}. It will not connect to either until "
                    + "an administrator removes this computer and sets it up again.");
                return;
            }

            server ??= await SetUpAsync(configuration, log).ConfigureAwait(true);

            if (server is null)
            {
                // Left running and visibly stopped rather than exiting. An
                // agent that vanished when setup was cancelled would look like
                // one that had been removed.
                _tray!.Show(IndicatorState.Stopped);
                return;
            }

            var outcome = await BringUpAsync(server, log).ConfigureAwait(true);

            if (outcome == StartupResult.CredentialsRejected)
            {
                // The server does not know this device. Its credentials have
                // been discarded, so join again and try once more. Once, not
                // in a loop: a server that rejects a freshly issued token is
                // broken in a way more enrolments will not fix.
                server = await SetUpAsync(configuration, log).ConfigureAwait(true);
                outcome = server is null
                    ? StartupResult.Stopped
                    : await BringUpAsync(server, log).ConfigureAwait(true);
            }

            if (outcome != StartupResult.Running)
            {
                _tray!.Show(IndicatorState.Stopped);
                return;
            }

            log.LogInformation(
                "Agent started against {Server} using {Source}", server, _screen!.Name);
        }
        catch (Exception exception)
        {
            // Nothing above is allowed to take the process down. The indicator
            // stays up saying the agent is stopped, which is true, and the
            // reason goes to the log.
            log.LogError(exception, "The agent could not start");
            StopVisibly(
                "Oversee could not start. Tell your administrator what this says: "
                + exception.Message);
        }
    }

    /// <summary>
    /// The server this machine already belongs to, read from its credentials.
    /// </summary>
    /// <returns>
    /// False when the credentials exist but cannot be read, which is a stop
    /// rather than a reason to start over.
    /// </returns>
    private bool TryReadEnrolledServer(ILogger log, out string? server)
    {
        try
        {
            server = _enroller!.EnrolledServer();
            return true;
        }
        catch (CredentialStoreException unreadable)
        {
            log.LogError(unreadable, "The stored credentials could not be read");
            StopVisibly(
                "Oversee is set up on this computer but its saved credentials cannot be read, "
                + "so it will not connect. Ask your administrator to remove this computer and "
                + "set it up again.");
            server = null;
            return false;
        }
    }

    /// <summary>
    /// Join the server, and return the address it was joined against.
    /// </summary>
    /// <remarks>
    /// The address and the key come from the configuration file an
    /// administrator placed beside the executable, so installing the agent is
    /// copying a folder and running it.
    ///
    /// Exactly one thing is offered to the person here: their name, before the
    /// machine joins. It can be dismissed — the agent starts either way, and
    /// a machine with no name beside it reads as "not given" rather than
    /// pretending. The one thing they are genuinely asked is the monitoring
    /// notice, which comes next and which nothing is captured before
    /// (specs/constitution.md P1).
    /// </remarks>
    private async Task<string?> SetUpAsync(AgentConfiguration configuration, ILogger log)
    {
        var registration = new RegisterWindow(Environment.UserName);
        registration.ShowDialog();
        _registeredName = registration.RegisteredName ?? string.Empty;

        var outcome = await _enroller!
            .EnrolAsync(
                configuration.ServerBaseUrl,
                _registeredName,
                CancellationToken.None)
            .ConfigureAwait(true);

        if (outcome.Succeeded)
        {
            log.LogInformation("Enrolled against {Server}", configuration.ServerBaseUrl);
            return _enroller.EnrolledServer();
        }

        // Shown rather than only logged. Nobody is watching a log file on a
        // workstation, and an agent that silently fails to enrol looks exactly
        // like one that is working.
        log.LogError("Enrolment refused: {Code}", outcome.Code);
        StopVisibly(EnrolmentMessages.For(outcome.Code).Message);
        return null;
    }

    /// <summary>How far startup got.</summary>
    private enum StartupResult
    {
        Running,
        Stopped,

        /// <summary>
        /// The server does not recognise this device's token. The stored
        /// credentials have been discarded by the time this is returned.
        /// </summary>
        CredentialsRejected,
    }

    /// <summary>
    /// Build the host, fetch the rules, and start the workers.
    /// </summary>
    private async Task<StartupResult> BringUpAsync(string server, ILogger log)
    {
        if (_host is not null)
        {
            // Second attempt. The first host holds an HTTP client and a view
            // of credentials that are now gone.
            await _host.StopAsync(TimeSpan.FromSeconds(5)).ConfigureAwait(true);
            _host.Dispose();
            _host = null;
        }

        _host = AgentHost.Create(
            services =>
            {
                // The shell's own instances, so the host shares them rather
                // than building a second screen source, a second HTTP client
                // and a second view of the credentials.
                services.AddSingleton(_http!);
                services.AddSingleton(_screen!);
                services.AddSingleton(_credentials!);
                services.AddSingleton(_clock);

                // The real indicator. Without this the host resolves
                // NoIndicator and refuses to capture, which is the right
                // behaviour for a shell that forgot and the wrong one here.
                services.AddSingleton<IMonitoringIndicator>(_tray!);
            },
            new AgentOptions(server, _data));

        _policy = _host.Services.GetRequiredService<PolicyClient>();
        _gate = _host.Services.GetRequiredService<MonitoringGate>();
        _server = _host.Services.GetRequiredService<IOverseeServer>();

        // One policy fetch before any worker starts, so nothing captures under
        // rules nobody approved. It is also the first authenticated call, so
        // it is where a dead token shows up.
        try
        {
            await _policy.RefreshAsync(CancellationToken.None).ConfigureAwait(true);
        }
        catch (ServerRefusedException refusal) when (OverseeServer.IsCredentialRejection(refusal))
        {
            // The server does not know this token. Nothing the agent holds can
            // fix that, and what it used to do was retry with it for ever: a
            // silent loop of 401s behind a tray icon claiming to be recording.
            // Throw the credentials away so the caller can join again.
            //
            // Workable only because enrolment is open. A revoked device
            // answers with its own code and still stops — re-enrolling past a
            // revocation would undo an administrator's decision.
            log.LogWarning(refusal, "This device's credentials were rejected; enrolling again");
            _credentials!.Delete();
            return StartupResult.CredentialsRejected;
        }
        catch (NoPolicyException missing)
        {
            // No rules and nothing cached. Capturing on invented defaults is
            // the one thing the policy client exists to prevent, so the agent
            // sits visibly stopped until the server answers.
            log.LogError(missing, "No policy is available");
            StopVisibly(missing.Message);
            return StartupResult.Stopped;
        }

        await _host.StartAsync().ConfigureAwait(true);
        Refresh();
        return StartupResult.Running;
    }

    /// <summary>
    /// Change the name shown beside this machine, at any time.
    /// </summary>
    /// <remarks>
    /// Reachable from the tray for ever, not only at setup, because the person
    /// at a machine on its first day is often not the person using it a month
    /// later — and a stale name beside somebody.s screenshots is worse than
    /// none, because it looks like an answer.
    /// </remarks>
    private async void ChangeRegisteredName()
    {
        if (_server is null)
        {
            MessageBox.Show(
                "This computer has not joined a server yet, so there is nothing to tell.",
                "Oversee",
                MessageBoxButton.OK,
                MessageBoxImage.Information);
            return;
        }

        var window = new RegisterWindow(_registeredName);
        window.ShowDialog();
        if (window.RegisteredName is not { } name)
        {
            return;
        }

        try
        {
            await _server.SetRegisteredUsernameAsync(name, CancellationToken.None)
                .ConfigureAwait(true);
            _registeredName = name;
        }
        catch (Exception exception)
        {
            // Told rather than swallowed. Somebody who just typed their name
            // and saw nothing happen would reasonably assume it worked.
            MessageBox.Show(
                "Oversee could not tell the server your name. It will keep the old one until "
                + "you try again. " + exception.Message,
                "Oversee",
                MessageBoxButton.OK,
                MessageBoxImage.Warning);
        }
    }

    /// <summary>
    /// Put the indicator in whatever state the gate says it should be.
    /// </summary>
    /// <remarks>
    /// Driven by the gate rather than set at each call site, so the icon cannot
    /// disagree with whether capture is actually happening. An icon saying
    /// "recording" while nothing is captured would be a lie in the one place
    /// the person can see.
    /// </remarks>
    private void Refresh()
    {
        if (_gate is null)
        {
            return;
        }

        var decision = _gate.MayCapture();

        try
        {
            _tray!.Show(decision.Indicator);
        }
        catch (IndicatorUnavailableException)
        {
            Shutdown(1);
        }
    }

    /// <summary>
    /// Say what went wrong, and stay up showing that nothing is being captured.
    /// </summary>
    private void StopVisibly(string message)
    {
        try
        {
            _tray?.Show(IndicatorState.Stopped);
        }
        catch (IndicatorUnavailableException)
        {
            // Already the worse failure, and already being reported.
        }

        MessageBox.Show(message, "Oversee", MessageBoxButton.OK, MessageBoxImage.Warning);
    }

    protected override void OnExit(ExitEventArgs e)
    {
        // Stopped rather than abandoned. The workers close the open activity
        // interval and flush on the way out, and without that the last stretch
        // of every working day is a gap nobody can explain.
        if (_host is not null)
        {
            try
            {
                _host.StopAsync(TimeSpan.FromSeconds(10)).GetAwaiter().GetResult();
            }
            catch (Exception exception)
            {
                System.Diagnostics.Debug.WriteLine(exception);
            }

            _host.Dispose();
        }

        _tray?.Dispose();
        _http?.Dispose();
        _loggers.Dispose();

        base.OnExit(e);
    }
}

/// <summary>Where the agent keeps its files.</summary>
internal static class AgentPaths
{
    /// <summary>
    /// Under ProgramData rather than the user's profile.
    /// </summary>
    /// <remarks>
    /// The credential store protects its files with machine-scope DPAPI and an
    /// ACL allowing only SYSTEM and Administrators, which only works somewhere
    /// the agent can set that ACL. It also means the spool and credentials
    /// survive a profile being reset.
    /// </remarks>
    public static string DataDirectory()
    {
        var root = Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData);
        var directory = Path.Combine(root, "Oversee", "Agent");
        Directory.CreateDirectory(directory);
        return directory;
    }
}

