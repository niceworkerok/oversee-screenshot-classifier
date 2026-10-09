namespace Oversee.Core.Activity;

/// <summary>
/// The window that had focus, named by what the rules will match on.
/// </summary>
/// <remarks>
/// The process name and the window title, and nothing else. No pixels, no
/// content, no document path: the categorisation an administrator configures
/// matches on exactly these two fields (specs/spec.md FR-T2), so collecting
/// more would be collecting what nothing uses.
///
/// The title is kept because a process name alone is not enough for the
/// applications people spend most of their day in. Every browser tab is
/// chrome.exe, and "four hours in a browser" is not an answer anybody wants.
/// </remarks>
/// <param name="ProcessName">
/// Executable name without a path, as the server's rules expect: "Code.exe",
/// not the full path, which can contain a username.
/// </param>
/// <param name="WindowTitle">The window's caption.</param>
public sealed record ForegroundWindow(string ProcessName, string WindowTitle)
{
    /// <summary>Whether this names an application at all.</summary>
    public bool IsKnown => !string.IsNullOrWhiteSpace(ProcessName);

    public override string ToString() =>
        IsKnown ? $"{ProcessName}: {WindowTitle}" : "(unknown)";
}
