using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;

namespace Oversee.Core.Hosting;

/// <summary>
/// Builds the agent's host.
/// </summary>
public static class AgentHost
{
    /// <summary>
    /// Creates a host with every agent service registered.
    /// </summary>
    /// <param name="configureServices">
    /// Runs before <see cref="AddOverseeAgent"/>, so a caller can register a
    /// substitute (a fake clock, for instance) and have the real registration
    /// defer to it.
    /// </param>
    public static IHost Create(
        Action<IServiceCollection>? configureServices = null,
        AgentOptions? options = null)
    {
        var builder = Host.CreateApplicationBuilder();

        configureServices?.Invoke(builder.Services);
        builder.Services.AddOverseeAgent(options);

        return builder.Build();
    }
}
