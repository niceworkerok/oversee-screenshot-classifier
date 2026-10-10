using System.Net;
using System.Net.Http;

namespace Oversee.Agent.Tests.Fakes;

/// <summary>
/// An HTTP handler that records the request and answers with a canned reply.
/// </summary>
/// <remarks>
/// Exists because of a bug nothing else would have caught. Enrolment was
/// refused end to end with a 400, and the cause was in the bytes the agent put
/// on the wire: a display's scale factor left unset and serialised as 0, which
/// the server refuses, and an optional field written as null where the server
/// wanted it absent. Every unit test above this layer passed, because they all
/// stop at the interface.
///
/// So these tests assert the JSON itself. That is the contract the server
/// actually validates.
/// </remarks>
internal sealed class CapturingHandler(HttpStatusCode status, string responseJson)
    : HttpMessageHandler
{
    /// <summary>The body of each request, in order.</summary>
    public List<string> Bodies { get; } = [];

    /// <summary>The paths requested, in order.</summary>
    public List<string> Paths { get; } = [];

    /// <summary>
    /// The Content-Type of each request body.
    /// </summary>
    /// <remarks>
    /// Recorded because the encoding was the bug. A capture sent as a form
    /// body rather than as multipart carries the image as text, which no
    /// amount of checking the fields would catch.
    /// </remarks>
    public List<string> ContentTypes { get; } = [];

    /// <summary>The most recent request body.</summary>
    public string LastBody => Bodies.Count > 0 ? Bodies[^1] : string.Empty;

    protected override async Task<HttpResponseMessage> SendAsync(
        HttpRequestMessage request,
        CancellationToken cancellationToken)
    {
        Paths.Add(request.RequestUri?.AbsolutePath ?? string.Empty);

        ContentTypes.Add(request.Content?.Headers.ContentType?.ToString() ?? string.Empty);

        Bodies.Add(request.Content is null
            ? string.Empty
            : await request.Content.ReadAsStringAsync(cancellationToken).ConfigureAwait(false));

        return new HttpResponseMessage(status)
        {
            Content = new StringContent(responseJson, System.Text.Encoding.UTF8, "application/json"),
        };
    }
}
