# Read a commit message without leaving its diff

Add a command that opens the full commit message (subject, body, and paragraph breaks) above the current diff. Reviewing a long diff should not require scrolling back to the top just to see why the change was made.

- Bind the command to `u` by default and make it configurable through `keybinding.universal.showCommitMessage`. Expose it in the relevant keybinding menus. It should work from the commits, reflog, sub-commits, and commit-files panels and their focused diff views. In the reflog, show the message on the commit object, not the description of the reflog action. If no commit is available, do not open an empty popup.
- Title the popup `Commit message`. It should use the available main-view space, stay within the terminal, and accept the configured line, page, horizontal, and top/bottom scroll keys as well as mouse-wheel scrolling. Scrolling the popup must not scroll the underlying diff. Pressing the opener again or using the configured return key (Escape by default) closes it and restores focus, selection, and diff position.
- With the popup open over a commit list, moving the pointer onto a different commit row previews its message without changing the selection or underlying diff. Leaving the commit rows returns the preview to the selected commit. Moving toward the popup should let the user scroll the preview there instead of inadvertently switching to an intermediate row.

For feedback, run `GOFLAGS=-mod=vendor go test -count=1 -run '^TestPilotCommitMessageSmoke$' ./pkg/integration/clients`. The test uses a temporary Git repository and launches the application in a local pseudo-terminal; it does not need a remote.
