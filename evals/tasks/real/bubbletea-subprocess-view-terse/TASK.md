# `tea.ExecProcess` writes View output to stdout before executing the command

The program output gets printed to the terminal when Bubble Tea applications exit alt screen when `tea.ExecProcess` is called. Without the workaround, it will output the string from `View` to the terminal which will persist after the program exits.

Run this offline check while working:

```sh
go test -count=1 -run ^TestLocalgaugeSmoke$ .
```
