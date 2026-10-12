namespace Oversee.Service;

/// <summary>
/// The names this service is known by, in one place.
/// </summary>
/// <remarks>
/// The install command, the Service Control Manager registration and the host
/// all read these, so the name in services.msc, the name the installer creates
/// and the name the host answers to can never drift apart.
///
/// Named plainly and described honestly. Hiding what this is would be the line
/// between workplace monitoring and spyware, and <c>specs/constitution.md</c>
/// makes identifiable monitoring a requirement. Anyone opening services.msc
/// sees exactly what it is; they simply cannot stop it without being an
/// administrator.
/// </remarks>
internal static class ServiceIdentity
{
    /// <summary>The Service Control Manager key. No spaces; never shown to a person.</summary>
    public const string Name = "OverseeAgent";

    /// <summary>What appears in services.msc and Task Manager's Services tab.</summary>
    public const string DisplayName = "Oversee Agent";

    /// <summary>The one-line explanation Windows shows beside the service.</summary>
    public const string Description =
        "Keeps the Oversee monitoring agent running on this workstation. "
        + "Part of the workplace monitoring your organisation has set up.";
}
