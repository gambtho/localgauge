# Publish view status to the terminal

Let a view carry a Program Status record using OSC 7501. Write the record when first presented or changed, not on identical successive views. Removing the record or switching IDs clears the old record, not the new one. Ignore invalid records, leave the last record in place on close, and publish it again on resume. Expose the terminal's Program Status support reply to the model.

Run this offline check while working:

```sh
go test -count=1 -run ^TestLocalgaugeSmoke$ .
```
