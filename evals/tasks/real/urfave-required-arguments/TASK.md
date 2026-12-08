# Required positional arguments

Let applications mark single-value positional arguments as `Required`. Missing required input must prevent the command action; when multiple required positionals are missing, report their names together in declaration order. A configured default isn't user input. In generated usage, distinguish required positionals from optional ones without overriding custom usage text.

Report missing required positionals through the command's existing required-input handling, not as an ordinary value-conversion error. Apply that rule whether the missing input is known at dispatch or becomes apparent while consuming arguments. Help and completion should still work without the application inputs. Keep ordinary parsing and required-flag behavior intact.

Run the focused check with:

```bash
go test -count=1 -run ^TestLocalgaugeVisible .
```
