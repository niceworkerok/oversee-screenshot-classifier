// This project references both WPF and WinForms: WPF for the windows, WinForms
// solely for NotifyIcon, which is the only supported way to put an icon in the
// notification area and the only one that re-registers itself when Explorer
// restarts.
//
// That leaves several type names meaning two different things, and the SDK's
// implicit usings bring both namespaces in. Rather than qualify them at every
// use — where one unqualified slip compiles against the wrong framework and
// fails at runtime — the ambiguity is settled once, here: WPF wins everywhere,
// and the WinForms types are named explicitly in the tray code that wants them.
global using Application = System.Windows.Application;
global using Clipboard = System.Windows.Clipboard;
global using KeyEventArgs = System.Windows.Input.KeyEventArgs;
global using MessageBox = System.Windows.MessageBox;
