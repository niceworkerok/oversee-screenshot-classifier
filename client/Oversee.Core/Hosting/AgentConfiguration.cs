using System.Text.Json;
using System.Text.Json.Serialization;

namespace Oversee.Core.Hosting;

/// <summary>
/// The one thing the agent cannot work out for itself: which server it
/// belongs to.
/// </summary>
/// <remarks>
/// A file beside the executable rather than a box somebody types into. The
/// address is the same for everyone in the organisation and is the
/// administrator's decision, not the monitored person's — asking them for it
/// invited a typo on their first day and made the setup window look like a
/// configuration screen when it is really a consent screen.
///
/// Everything about *how* the agent behaves still comes from the policy the
/// server serves. This file holds one value, and deliberately nothing else: a
/// setting here is a setting nobody approved.
/// </remarks>
public sealed record AgentConfiguration
{
    /// <summary>What the file is called, next to the agent's executable.</summary>
    public const string FileName = "oversee.config.json";

    /// <summary>The Oversee server, with scheme and no trailing slash.</summary>
    /// <remarks>
    /// Not a required member, deliberately. C# required members make makes the
    /// deserialiser throw before Load can look at the value, and the sentence
    /// it throws is about JSON rather than about what belongs in this file.
    /// The checks below own the message instead.
    /// </remarks>
    [JsonPropertyName("serverBaseUrl")]
    public string ServerBaseUrl { get; init; } = "";

    /// <summary>The organisation key this machine enrols with.</summary>
    /// <remarks>
    /// Here rather than typed into a window, so installing the agent is
    /// copying a folder and running it. The person at the machine sees the
    /// monitoring notice and nothing else, which is the only thing they were
    /// ever meant to be asked about.
    ///
    /// What is given up is per-machine authorisation: anything holding this
    /// key may enrol until an administrator rotates it. For company-owned
    /// machines on one network that is the right trade, and `specs/plan.md`
    /// F1a records it.
    /// </remarks>
    [JsonPropertyName("enrolmentKey")]
    public string EnrolmentKey { get; init; } = "";

    /// <summary>Where the agent looks for it.</summary>
    public static string DefaultPath => Path.Combine(AppContext.BaseDirectory, FileName);

    /// <summary>
    /// Read the configuration, or explain why it cannot be used.
    /// </summary>
    /// <remarks>
    /// There is no default and no fallback. An agent that invented a server
    /// address would either do nothing or, far worse, send somebody's screen
    /// somewhere nobody chose — so every failure here stops the agent with a
    /// sentence naming the file and showing what belongs in it.
    /// </remarks>
    /// <exception cref="AgentConfigurationException">
    /// The file is missing, unreadable, malformed, or names an address the
    /// agent will not talk to.
    /// </exception>
    public static AgentConfiguration Load(string? path = null)
    {
        var file = path ?? DefaultPath;

        if (!File.Exists(file))
        {
            throw new AgentConfigurationException(
                $"Oversee has not been told which server to use. Create {file} containing: "
                + Example);
        }

        AgentConfiguration? configuration;
        try
        {
            configuration = JsonSerializer.Deserialize<AgentConfiguration>(
                File.ReadAllText(file),
                new JsonSerializerOptions { PropertyNameCaseInsensitive = true });
        }
        catch (Exception exception) when (exception is JsonException or IOException)
        {
            throw new AgentConfigurationException(
                $"{file} could not be read: {exception.Message} It should contain: {Example}");
        }

        if (configuration is null || string.IsNullOrWhiteSpace(configuration.ServerBaseUrl))
        {
            throw new AgentConfigurationException(
                $"{file} does not name a server. It should contain: {Example}");
        }

        if (string.IsNullOrWhiteSpace(configuration.EnrolmentKey))
        {
            throw new AgentConfigurationException(
                $"{file} has no enrolment key, so this computer cannot join. Ask your "
                + $"administrator for one — they get it from `manage.py setup`. The file "
                + $"should contain: {Example}");
        }

        var trimmed = configuration.ServerBaseUrl.Trim().TrimEnd('/');

        // The same rule the rest of the agent applies, enforced at the point
        // the address enters the process. Plain HTTP to a real host would put
        // screenshots and a bearer token on the network in the clear, and that
        // must not be something a configuration file can ask for.
        if (!AgentOptions.IsAcceptableTransport(trimmed))
        {
            throw new AgentConfigurationException(
                $"{file} names '{trimmed}', which Oversee will not connect to. It sends "
                + "screenshots and an access token, so the address must be HTTPS — or "
                + "localhost while you are developing.");
        }

        return configuration with { ServerBaseUrl = trimmed };
    }

    private const string Example =
        """{ "serverBaseUrl": "https://oversee.example.com", "enrolmentKey": "..." }""";
}

/// <summary>
/// The agent has not been told where to connect, or was told something it
/// will not use.
/// </summary>
/// <remarks>
/// Fatal by design. The alternatives are to guess an address or to run doing
/// nothing while looking like it works, and both are worse than stopping with
/// an explanation somebody can act on.
/// </remarks>
public sealed class AgentConfigurationException(string message) : Exception(message);
