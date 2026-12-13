# Report how to resume a program after terminal restart

Let a terminal view advertise a restart command (argument list and optional working directory) through Program Resume, OSC 7577. Only send reports when the terminal supplies its resume token. Report the first command and changes (including changes to a reused argument slice), and clear it when it becomes invalid or is taken out of the view. Leaving the terminal should retain the last command; resuming control should report the current command again. While reporting, do not pass the terminal’s resume token to child programs.

The public view API is `type ProgramResume = ansi.ProgramResume`, with the field `View.ProgramResume *ProgramResume`.

Run this offline check while working:

```sh
go test -count=1 -run ^TestLocalgaugeSmoke$ .
```
