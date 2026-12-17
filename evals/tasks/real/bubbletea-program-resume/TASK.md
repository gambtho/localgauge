# Report how to resume a program after terminal restart

Let a terminal view advertise a restart command (argument list and optional working directory) through Program Resume, OSC 7577. Only send reports when the terminal supplies the token named by `ansi.ProgramResumeTokenEnv`. Reports must use the ANSI package's Program Resume wire format, authenticated with that token and identifying the current process. Report the first command and changes (including changes to a reused argument slice), but don't report unchanged values. Send a `clear=1` report when the command becomes unreportable (for example `./app`) or is removed from the view. Leaving the terminal should retain the last command; resuming control should report the current command again. On Linux, `ExecProcess` must strip the token from the child's environment, even if explicitly set, while the view is reporting; otherwise leave it intact. Remove the token from the caller's `cmd.Env` itself, not from a copy, and don't restore it afterwards.

Keep `Model.View() View` and `NewView(string) View`. The new field is `View.ProgramResume *ProgramResume`. The public declaration in `tea` is:

```go
type ProgramResume = ansi.ProgramResume

type View struct {
    Content                   string
    OnMouse                   func(msg MouseMsg) Cmd
    Cursor                    *Cursor
    BackgroundColor           color.Color
    ForegroundColor           color.Color
    WindowTitle               string
    ProgressBar               *ProgressBar
    ProgramStatus             *ProgramStatus
    ProgramResume             *ProgramResume
    AltScreen                 bool
    ReportFocus               bool
    DisableBracketedPasteMode bool
    MouseMode                 MouseMode
    KeyboardEnhancements      KeyboardEnhancements
}
```

Change only `cursed_renderer.go`, `exec.go`, `nil_renderer.go`, `programresume.go`, `renderer.go`, and `tea.go`.

Run this offline check while working:

```sh
go test -count=1 -run ^TestLocalgaugeSmoke$ .
```
