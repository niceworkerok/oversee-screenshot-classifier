using System.Reflection;
using Oversee.Core.Hosting;

namespace Oversee.Agent.Tests;

/// <summary>
/// Structural rules that are cheaper to enforce here than in code review.
/// </summary>
public class ArchitectureTests
{
    private static readonly string[] WpfAssemblies =
    [
        "PresentationFramework",
        "PresentationCore",
        "WindowsBase",
        "System.Xaml",
    ];

    private static Assembly CoreAssembly => typeof(AgentHost).Assembly;

    [Fact]
    public void Core_does_not_use_wpf()
    {
        // The whole capture pipeline has to run headless in CI against a fake
        // screen source. A MessageBox in an error path inside Oversee.Core
        // would make that impossible, and the failure would surface as a hung
        // CI job rather than a clear error.
        //
        // This checks emitted assembly references, so it catches code that
        // actually uses a WPF type. Setting <UseWPF> in the csproj without
        // using anything is not caught and does no harm on its own: the moment
        // a line of UI code is added, this test fails. Verified by adding such
        // a line and watching it fail.
        var referenced = CoreAssembly
            .GetReferencedAssemblies()
            .Select(a => a.Name)
            .Where(name => name is not null)
            .ToArray();

        var violations = referenced.Intersect(WpfAssemblies, StringComparer.OrdinalIgnoreCase);

        Assert.Empty(violations);
    }

    [Fact]
    public void Core_does_not_depend_on_the_agent_executable()
    {
        // Dependencies point one way: the WPF shell uses the pipeline, never
        // the reverse.
        var referenced = CoreAssembly.GetReferencedAssemblies().Select(a => a.Name);

        Assert.DoesNotContain("Oversee.Agent", referenced);
    }

    [Fact]
    public void Tests_can_load_core_without_a_desktop_session()
    {
        // If this test runs at all, Oversee.Core loaded in a plain test host.
        Assert.NotNull(CoreAssembly.FullName);
    }
}
