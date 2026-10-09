using System.Net.Http;
using System.Reflection;
using Oversee.Api;

namespace Oversee.Agent.Tests;

/// <summary>
/// The generated HTTP client, checked for shape rather than behaviour.
///
/// Nothing here calls a server. These tests exist because a generation that
/// silently dropped an operation, or renamed one, would still compile — and the
/// failure would only appear when the agent tried to upload something. The
/// contract these assert against is server/openapi/schema.json, and the server
/// suite has a matching test that the schema still describes the running code.
/// </summary>
public class GeneratedClientTests
{
    /// <summary>
    /// Every call the agent has to be able to make. Named on the server views
    /// so these names are chosen rather than derived from a URL, which means
    /// renaming one is a visible edit in two places.
    /// </summary>
    private static readonly string[] RequiredOperations =
    [
        "EnrollDeviceAsync",
        "GetPolicyAsync",
        "RecordConsentAsync",
        "UploadCaptureAsync",
        "SendLiveFrameAsync",
        "ReportIntervalsAsync",
        "SendHeartbeatAsync",
        "RefreshTokenAsync",
    ];

    private static Assembly ApiAssembly => typeof(OverseeClient).Assembly;

    [Theory]
    [InlineData("EnrollDeviceAsync")]
    [InlineData("GetPolicyAsync")]
    [InlineData("RecordConsentAsync")]
    [InlineData("UploadCaptureAsync")]
    [InlineData("SendLiveFrameAsync")]
    [InlineData("ReportIntervalsAsync")]
    [InlineData("SendHeartbeatAsync")]
    [InlineData("RefreshTokenAsync")]
    public void The_client_exposes_the_operation(string name)
    {
        var operation = typeof(IOverseeClient)
            .GetMethods()
            .FirstOrDefault(m => m.Name == name);

        Assert.NotNull(operation);
    }

    [Fact]
    public void The_client_exposes_nothing_beyond_the_contract()
    {
        // A surprise method means the schema grew an operation nobody meant to
        // publish, which on a monitoring API is worth noticing.
        var operations = typeof(IOverseeClient)
            .GetMethods()
            .Select(m => m.Name)
            .Distinct()
            .ToArray();

        Assert.Equal(
            RequiredOperations.OrderBy(n => n, StringComparer.Ordinal),
            operations.OrderBy(n => n, StringComparer.Ordinal));
    }

    [Fact]
    public void The_client_takes_an_http_client_rather_than_making_one()
    {
        // So the agent supplies it from IHttpClientFactory and attaches the
        // device access token there. A client that built its own HttpClient
        // would leave nowhere to put the token, and would leak sockets.
        var constructor = typeof(OverseeClient).GetConstructors().Single();

        Assert.Equal(
            [typeof(string), typeof(HttpClient)],
            constructor.GetParameters().Select(p => p.ParameterType));
    }

    [Fact]
    public void The_client_is_an_interface_the_agent_can_fake()
    {
        // The capture and upload workers are tested without a server, which
        // needs a seam. A concrete-only client would force those tests to spin
        // up HTTP.
        Assert.True(typeof(IOverseeClient).IsInterface);
        Assert.True(typeof(IOverseeClient).IsAssignableFrom(typeof(OverseeClient)));
    }

    [Fact]
    public void The_contract_carries_no_windows_dependency()
    {
        // Oversee.Api is plain net10.0 so the contract builds and is testable
        // anywhere, including a Linux runner. A Windows reference creeping in
        // here would make the HTTP layer untestable off Windows.
        var windowsReferences = ApiAssembly
            .GetReferencedAssemblies()
            .Select(a => a.Name)
            .Where(name =>
                name is not null
                && (name.StartsWith("PresentationFramework", StringComparison.OrdinalIgnoreCase)
                    || name.StartsWith("WindowsBase", StringComparison.OrdinalIgnoreCase)
                    || name.StartsWith("System.Windows", StringComparison.OrdinalIgnoreCase)))
            .ToArray();

        Assert.Empty(windowsReferences);
    }

    [Fact]
    public void A_capture_upload_accepts_a_file_and_a_digest()
    {
        // The two parameters that make an upload verifiable: the bytes, and the
        // digest the server checks them against. If a schema change dropped
        // either, the agent would compile and then be refused at runtime.
        var upload = typeof(IOverseeClient)
            .GetMethods()
            .First(m => m.Name == "UploadCaptureAsync");

        var parameters = upload.GetParameters().Select(p => p.Name).ToArray();

        Assert.Contains("image", parameters);
        Assert.Contains("sha256", parameters);
        Assert.Contains("group_id", parameters);
    }

    [Fact]
    public void A_refusal_is_raised_as_a_typed_exception()
    {
        // The agent branches on the server's machine-readable error code, so it
        // needs the status and body rather than a bare message.
        var exception = typeof(OverseeApiException);

        Assert.NotNull(exception.GetProperty("StatusCode"));
        Assert.NotNull(exception.GetProperty("Response"));
    }
}
