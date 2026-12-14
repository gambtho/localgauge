# Add a key to show the message of a commit in a popup over its diff

When reviewing the commits of a branch it is a common situation that you scrolled down in a longer diff, and you want to quickly refer to the commit message again. However, the commits panel only shows the subject. Scrolling up to read the message is annoying because you lose your position in the diff.

To help with that, add a command (`u` by default) that shows the commit's message in a popup over the top of the main view. The popup leaves the diff and its selection alone, so closing it with `esc` or `u` returns to them as they were.

While the popup is open, moving the mouse over another commit in the side panel's list of commits shows that commit's message instead, without selecting the commit.

The key can be changed with `keybinding.universal.showCommitMessage`.

For feedback, run `GOFLAGS=-mod=vendor go test -count=1 -run '^TestPilotCommitMessageSmoke$' ./pkg/integration/clients`.
