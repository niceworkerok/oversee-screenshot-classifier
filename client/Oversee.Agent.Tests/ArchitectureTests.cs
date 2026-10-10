using System.Reflection;
using Oversee.Core.Hosting;

namespace Oversee.Agent.Tests;

/// <summary>
/// Structural rules that are cheaper to enforce here than in code review.
/// </summary>
public class ArchitectureTests
{
    private static readonly string[] UiAssemblies =
    [
        "PresentationFramework",
        "PresentationCore",
        "WindowsBase",
        "System.Xaml",
        // WinForms as well as WPF. The tray icon needs it, which means the
        // shell references it, and the pipeline must not start doing so
        // quietly through a shared helper.
        "System.Windows.Forms",
    ];

    private static Assembly CoreAssembly => typeof(AgentHost).Assembly;

    [Fact]
    public void Core_does_not_use_any_ui_framework()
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

        var violations = referenced.Intersect(UiAssemblies, StringComparer.OrdinalIgnoreCase);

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

    [Fact]
    public void Core_never_decodes_an_image()
    {
        // This is what makes the suppressed ImageSharp advisories acceptable.
        // All five of them are reachable only through a decoder — four need a
        // TIFF, the fifth needs an embedded ICC profile — and the agent is
        // supposed to only ever encode, wrapping a BGRA buffer that came off
        // the screen. Directory.Build.props says so in writing; this is the
        // test that stops that comment from quietly becoming a lie.
        //
        // Checked against the compiled IL rather than the source, so a decode
        // reached through a helper or an extension method is still caught.
        var decodeEntryPoints = new[]
        {
            "Load",
            "LoadAsync",
            "Identify",
            "IdentifyAsync",
            "Decode",
            "DecodeAsync",
        };

        var violations = new List<string>();

        foreach (var type in CoreAssembly.GetTypes())
        {
            var methods = type.GetMethods(
                BindingFlags.Public
                | BindingFlags.NonPublic
                | BindingFlags.Instance
                | BindingFlags.Static
                | BindingFlags.DeclaredOnly);

            foreach (var method in methods)
            {
                var body = method.GetMethodBody();
                if (body is null)
                {
                    continue;
                }

                foreach (var name in CalledMethodNames(method, body))
                {
                    if (decodeEntryPoints.Contains(name, StringComparer.Ordinal))
                    {
                        violations.Add($"{type.Name}.{method.Name} calls {name}");
                    }
                }
            }
        }

        Assert.Empty(violations);
    }

    /// <summary>
    /// Names of the methods a method body calls, read out of its IL.
    /// </summary>
    /// <remarks>
    /// Crude on purpose: it walks the bytes looking for call and callvirt
    /// opcodes and resolves their metadata tokens. A full IL reader would be
    /// better but is a dependency, and this is enough to answer the one
    /// question asked of it.
    /// </remarks>
    private static IEnumerable<string> CalledMethodNames(MethodInfo method, MethodBody body)
    {
        const byte Call = 0x28;
        const byte Callvirt = 0x6F;

        var il = body.GetILAsByteArray();
        if (il is null)
        {
            yield break;
        }

        var module = method.Module;
        var generics = method.DeclaringType?.GetGenericArguments() ?? [];

        for (var i = 0; i + 4 < il.Length; i++)
        {
            if (il[i] != Call && il[i] != Callvirt)
            {
                continue;
            }

            var token = BitConverter.ToInt32(il, i + 1);
            MethodBase? called = null;
            try
            {
                called = module.ResolveMethod(token, generics, null);
            }
            catch (Exception)
            {
                // A token that is not a method reference, or one this crude
                // scan mistook for an opcode. Either way there is nothing to
                // report.
            }

            // Only calls into the imaging library count. Matching on the
            // method name alone was too crude: it flagged
            // ICredentialStore.Load, which has nothing to do with images, and
            // a guard that cries wolf gets deleted.
            var declaringAssembly = called?.DeclaringType?.Assembly.GetName().Name;
            if (called is not null && ImagingAssemblies.Contains(declaringAssembly, StringComparer.OrdinalIgnoreCase))
            {
                yield return called.Name;
            }
        }
    }

    /// <summary>The assemblies whose decoders the suppressed advisories live in.</summary>
    private static readonly string[] ImagingAssemblies = ["SixLabors.ImageSharp"];
}
