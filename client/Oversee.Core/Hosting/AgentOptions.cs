namespace Oversee.Core.Hosting;

/// <summary>
/// The handful of things the agent cannot work out for itself.
/// </summary>
/// <remarks>
/// Deliberately short. Everything about *how* the agent behaves — intervals,
/// quality, retention, what is blocked — comes from the policy the server
/// serves, because an agent with its own settings is an agent monitoring on
/// terms nobody approved. What is left here is only where to find the server
/// and where to keep local files.
/// </remarks>
/// <param name="ServerBaseUrl">
/// The Oversee server, with scheme. The agent refuses plain HTTP outside
/// loopback: it carries screenshots and a bearer credential, and a downgrade
/// is not something a monitored person can be asked to notice.
/// </param>
/// <param name="DataDirectory">
/// Where the spool, credentials, cached policy and pause ledger live. Under
/// ProgramData so they survive a profile reset and so the restrictive ACL can
/// actually be applied.
/// </param>
public sealed record AgentOptions(string ServerBaseUrl, string DataDirectory)
{
    /// <summary>
    /// Whether the configured server address is one the agent will talk to.
    /// </summary>
    /// <remarks>
    /// HTTPS, or loopback for development. Allowing plain HTTP to a real host
    /// would mean screenshots and a bearer token crossing a network in the
    /// clear, and the agent must not be talked into that by a configuration
    /// file (<c>specs/plan.md</c> V25).
    /// </remarks>
    public bool IsTransportAcceptable => IsAcceptableTransport(ServerBaseUrl);

    /// <summary>
    /// The same rule, for the one caller that has an address but no options yet.
    /// </summary>
    /// <remarks>
    /// Enrolment is that caller: the person types the server address into the
    /// setup window, and a plain-HTTP address has to be refused before the
    /// enrolment code is spent rather than after. Static so the rule lives in
    /// one place — two copies of a security check are one copy and a
    /// liability.
    ///
    /// Loopback is allowed only over HTTP or HTTPS. The earlier version
    /// allowed any scheme on loopback, which would have accepted addresses
    /// the HTTP client cannot use anyway.
    /// </remarks>
    public static bool IsAcceptableTransport(string? serverBaseUrl) =>
        Uri.TryCreate(serverBaseUrl, UriKind.Absolute, out var uri)
        && (uri.Scheme == Uri.UriSchemeHttps
            || (uri.Scheme == Uri.UriSchemeHttp && uri.IsLoopback));

    /// <summary>Why the address was refused, for a message somebody reads.</summary>
    public string TransportProblem =>
        !Uri.TryCreate(ServerBaseUrl, UriKind.Absolute, out _)
            ? $"'{ServerBaseUrl}' is not a valid server address."
            : $"'{ServerBaseUrl}' is not secure. Oversee only connects over HTTPS, because it "
              + "sends screenshots and an access token.";
}
