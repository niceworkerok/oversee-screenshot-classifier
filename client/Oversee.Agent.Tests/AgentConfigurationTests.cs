using Oversee.Core.Hosting;

namespace Oversee.Agent.Tests;

/// <summary>
/// The file that tells the agent which server it belongs to.
/// </summary>
/// <remarks>
/// Small, and worth testing anyway: it is the first thing the agent reads and
/// the only thing standing between a typo and an agent that either does
/// nothing or sends somebody's screen somewhere nobody chose. Every failure
/// has to arrive as a sentence an administrator can act on rather than as a
/// stack trace.
/// </remarks>
public class AgentConfigurationTests : IDisposable
{
    private readonly string _directory = Path.Combine(
        Path.GetTempPath(), "oversee-config-tests", Guid.NewGuid().ToString("N"));

    private string Write(string contents)
    {
        Directory.CreateDirectory(_directory);
        var path = Path.Combine(_directory, AgentConfiguration.FileName);
        File.WriteAllText(path, contents);
        return path;
    }

    [Fact]
    public void Reads_the_server_address()
    {
        var path = Write("""{ "serverBaseUrl": "https://oversee.example.com/", "enrolmentKey": "k" }""");

        // Trailing slash gone, because every caller builds paths onto this and
        // a doubled slash is a 404 that looks like an outage.
        Assert.Equal("https://oversee.example.com", AgentConfiguration.Load(path).ServerBaseUrl);
    }

    [Fact]
    public void Allows_loopback_over_plain_http_for_development()
    {
        var path = Write("""{ "serverBaseUrl": "http://127.0.0.1:8000", "enrolmentKey": "k" }""");

        Assert.Equal("http://127.0.0.1:8000", AgentConfiguration.Load(path).ServerBaseUrl);
    }

    [Fact]
    public void Refuses_plain_http_to_a_real_host()
    {
        // Not a preference. The agent sends screenshots and a bearer token,
        // and a configuration file must not be able to put those on a network
        // in the clear.
        var path = Write("""{ "serverBaseUrl": "http://oversee.example.com", "enrolmentKey": "k" }""");

        var refused = Assert.Throws<AgentConfigurationException>(() => AgentConfiguration.Load(path));
        Assert.Contains("HTTPS", refused.Message, StringComparison.Ordinal);
    }

    [Fact]
    public void Reads_the_enrolment_key()
    {
        var path = Write(
            """{ "serverBaseUrl": "https://oversee.example.com", "enrolmentKey": "s3cret" }""");

        Assert.Equal("s3cret", AgentConfiguration.Load(path).EnrolmentKey);
    }

    [Fact]
    public void Refuses_a_file_with_no_enrolment_key()
    {
        // The key is what lets this machine join without anybody typing
        // anything. Starting without one would leave an agent that looks like
        // it is working and silently never enrols.
        var path = Write("""{ "serverBaseUrl": "https://oversee.example.com" }""");

        var refused = Assert.Throws<AgentConfigurationException>(() => AgentConfiguration.Load(path));

        Assert.Contains("enrolment key", refused.Message, StringComparison.Ordinal);
        Assert.Contains("administrator", refused.Message, StringComparison.Ordinal);
    }

    [Fact]
    public void Says_what_to_create_when_the_file_is_missing()
    {
        var missing = Path.Combine(_directory, AgentConfiguration.FileName);

        var refused = Assert.Throws<AgentConfigurationException>(() => AgentConfiguration.Load(missing));

        // The message has to carry both halves: where the file goes, and what
        // belongs in it.
        Assert.Contains(missing, refused.Message, StringComparison.Ordinal);
        Assert.Contains("serverBaseUrl", refused.Message, StringComparison.Ordinal);
    }

    [Theory]
    [InlineData("not json at all")]
    [InlineData("{ }")]
    [InlineData("""{ "serverBaseUrl": "   " }""")]
    public void Explains_a_file_it_cannot_use(string contents)
    {
        var path = Write(contents);

        var refused = Assert.Throws<AgentConfigurationException>(() => AgentConfiguration.Load(path));
        Assert.Contains("serverBaseUrl", refused.Message, StringComparison.Ordinal);
    }

    public void Dispose()
    {
        if (Directory.Exists(_directory))
        {
            Directory.Delete(_directory, recursive: true);
        }

        GC.SuppressFinalize(this);
    }
}

