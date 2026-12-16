# Add a key to show the message of a commit in a popup over its diff

When reviewing the commits of a branch it is a common situation that you scrolled down in a longer diff, and you want to quickly refer to the commit message again. However, the commits panel only shows the subject. Scrolling up to read the message is annoying because you lose your position in the diff.

To help with that, add a command (`u` by default) that shows the commit's message in a popup over the top of the main view. The popup leaves the diff and its selection alone, so closing it with `esc` or `u` returns to them as they were.

While the popup is open, moving the mouse over another commit in the side panel's list of commits shows that commit's message instead, without selecting the commit.

The key can be changed with `keybinding.universal.showCommitMessage`. The command also works from the commit-files panel and the focused diff. The scroll keys, including go-to-top and go-to-bottom, scroll the popup rather than the diff.

Change only `pkg/cheatsheet/generate.go`, `pkg/commands/git_commands/commit.go`, `pkg/config/user_config.go`, `pkg/gui/context/commit_files_context.go`, `pkg/gui/context/context.go`, `pkg/gui/context/setup.go`, `pkg/gui/controllers.go`, `pkg/gui/controllers/basic_commits_controller.go`, `pkg/gui/controllers/commit_message_overlay_controller.go`, `pkg/gui/controllers/commits_files_controller.go`, `pkg/gui/controllers/helpers/commit_message_overlay_helper.go`, `pkg/gui/controllers/helpers/confirmation_helper.go`, `pkg/gui/controllers/helpers/helpers.go`, `pkg/gui/controllers/helpers/mouse_trail.go`, `pkg/gui/controllers/main_view_controller.go`, `pkg/gui/gui.go`, `pkg/gui/types/views.go`, `pkg/gui/views.go`, and `pkg/i18n/commit_message_overlay.go`.

If you run the repository's integration tests, delete the `test/_results` folder they create before you finish; it counts as a change outside the allowed files.

For feedback, run `GOFLAGS=-mod=vendor go test -count=1 -run '^TestPilotCommitMessageSmoke$' ./pkg/integration/clients`.
