namespace Oversee.Agent.Keeper;

/// <summary>
/// The names the keeper service is known by, in one place.
/// </summary>
/// <remarks>
/// Named plainly and described honestly. Hiding what this is would be the line
/// between workplace monitoring and spyware, which the constitution forbids,
/// and a random name defeats no administrator who can already list every
/// service in full. Anyone opening services.msc sees exactly what it is; they
/// simply cannot stop it without being an administrator.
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
