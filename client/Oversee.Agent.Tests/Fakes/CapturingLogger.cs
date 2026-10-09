using Microsoft.Extensions.Logging;

namespace Oversee.Agent.Tests.Fakes;

/// <summary>
/// A logger that keeps everything it was told, so a test can search it.
/// </summary>
/// <remarks>
/// Written for one specific assertion: that no token-shaped string reaches a
/// log. That claim cannot be made by reading the code, because a future
/// structured-logging call that passes the credentials object as a parameter
/// would leak the lot without looking wrong, and because the agent runs on
/// somebody's workstation where a log file is readable by them.
///
/// It records the formatted message and every parameter value separately,
/// because a structured logger writes both and either could carry the secret.
/// </remarks>
internal sealed class CapturingLogger<T> : ILogger<T>
{
    public List<string> Lines { get; } = [];

    /// <summary>Every state value logged, as text. Includes structured fields.</summary>
    public List<string> Values { get; } = [];

    /// <summary>Everything written, message and values alike.</summary>
    public IEnumerable<string> Everything => Lines.Concat(Values);

    public IDisposable BeginScope<TState>(TState state)
        where TState : notnull
    {
        Values.Add(state.ToString() ?? string.Empty);
        return new NullScope();
    }

    public bool IsEnabled(LogLevel logLevel) => true;

    public void Log<TState>(
        LogLevel logLevel,
        EventId eventId,
        TState state,
        Exception? exception,
        Func<TState, Exception?, string> formatter)
    {
        Lines.Add(formatter(state, exception));

        if (exception is not null)
        {
            Lines.Add(exception.ToString());
        }

        // The structured values as well as the rendered line. A logger
        // configured for JSON writes these, so a secret passed as a parameter
        // would reach a file even if the message template never mentioned it.
        if (state is IEnumerable<KeyValuePair<string, object?>> fields)
        {
            foreach (var field in fields)
            {
                Values.Add($"{field.Key}={field.Value}");
            }
        }
        else
        {
            Values.Add(state?.ToString() ?? string.Empty);
        }
    }

    private sealed class NullScope : IDisposable
    {
        public void Dispose()
        {
        }
    }
}
