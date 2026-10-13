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
/// The Oversee server, with scheme. The agent refuses plain HTTP to a public
/// host — it carries screenshots and a bearer credential, and sending those
/// across the internet in the clear is not something a configuration file may
/// ask for. Plain HTTP is allowed to a private address (loopback or a LAN
/// range), which is the deliberate trade for an office deployment where the
/// server has no certificate and everything stays on the local network.
/// </param>
/// <param name="DataDirectory">
/// Where the spool, credentials and cached policy live. Under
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
    /// Enrolment is that caller: a plain-HTTP public address has to be refused
    /// before the device joins rather than after. Static so the rule lives in
    /// one place — two copies of a security check are one copy and a liability.
    ///
    /// HTTPS is accepted anywhere. Plain HTTP is accepted only to a private
    /// address — loopback, or a LAN range — because that traffic never leaves
    /// the local network. A plain-HTTP public host is still refused: that is
    /// the case where screenshots would cross the internet in the clear.
    /// </remarks>
    public static bool IsAcceptableTransport(string? serverBaseUrl) =>
        Uri.TryCreate(serverBaseUrl, UriKind.Absolute, out var uri)
        && (uri.Scheme == Uri.UriSchemeHttps
            || (uri.Scheme == Uri.UriSchemeHttp && IsPrivateHost(uri)));

    /// <summary>
    /// Whether the address is on the local machine or a private LAN, where
    /// plain HTTP stays on the local network rather than crossing the internet.
    /// </summary>
    /// <remarks>
    /// Only a literal IP address counts. A hostname is not classified — it
    /// could resolve anywhere — so <c>http://</c> to a name is still refused,
    /// and an office deployment uses the server's LAN IP, which is exactly what
    /// the download page bakes into the config.
    /// </remarks>
    private static bool IsPrivateHost(Uri uri)
    {
        if (!System.Net.IPAddress.TryParse(uri.Host, out var ip))
        {
            return false;
        }

        if (System.Net.IPAddress.IsLoopback(ip))
        {
            return true;
        }

        var bytes = ip.GetAddressBytes();
        if (ip.AddressFamily == System.Net.Sockets.AddressFamily.InterNetwork)
        {
            // RFC 1918 private ranges, plus link-local 169.254.0.0/16.
            return bytes[0] == 10
                || (bytes[0] == 172 && bytes[1] is >= 16 and <= 31)
                || (bytes[0] == 192 && bytes[1] == 168)
                || (bytes[0] == 169 && bytes[1] == 254);
        }

        if (ip.AddressFamily == System.Net.Sockets.AddressFamily.InterNetworkV6)
        {
            // Unique-local fc00::/7 and link-local fe80::/10.
            return (bytes[0] & 0xFE) == 0xFC || (bytes[0] == 0xFE && (bytes[1] & 0xC0) == 0x80);
        }

        return false;
    }

    /// <summary>Why the address was refused, for a message somebody reads.</summary>
    public string TransportProblem =>
        !Uri.TryCreate(ServerBaseUrl, UriKind.Absolute, out _)
            ? $"'{ServerBaseUrl}' is not a valid server address."
            : $"'{ServerBaseUrl}' is not secure. Oversee connects over HTTPS to a public server, "
              + "or over http only to a private LAN address, because it sends screenshots and "
              + "an access token.";
}
