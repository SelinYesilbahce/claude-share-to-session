---
name: claude-share
description: Set up or troubleshoot claude-share-to-session, which lets the user send links, notes and photos from the iPhone share sheet into a chosen Claude Code session running on their Mac. Use when the user asks to "set up claude-share", wants to send things from the phone's Share button to an existing Claude Code session, or wants a session/launcher to show up in that list.
---

# claude-share: iPhone share sheet → running Claude Code session

Repo: https://github.com/SelinCiftciClaude/claude-share-to-session (README has the details).

## Set up (macOS only)

1. Check prerequisites: `python3 --version` (3.9+), `tmux -V` (if missing: `brew install tmux`).
2. Get the code: `git clone https://github.com/SelinCiftciClaude/claude-share-to-session ~/claude-share-to-session`
   (if it exists, `git -C ~/claude-share-to-session pull`).
3. Run `python3 ~/claude-share-to-session/claude_share.py setup --shortcut-dir ~/Downloads`
   (add `--lang tr` if the user writes in Turkish). This creates a private topic and
   secret, starts the background relay and builds a signed Shortcut.
4. Verify: `python3 ~/claude-share-to-session/claude_share.py status` must say `relay: running`.
5. Open the Shortcut file with `open` and tell the user to click **Add Shortcut**
   (it syncs to the iPhone via iCloud). Tell them that the first run on the phone asks
   to allow connecting to ntfy.sh, and they should allow it. Do not click that
   permission prompt for them.

## Make sessions reachable

Only sessions started through `claude_share.py start` appear in the phone's list.

* Ask which Claude Code sessions they want to reach from the phone, and the folder each runs in.
* For an existing double-click launcher (`*.command`), back it up first, then replace the
  final `claude ...` line with:
  `exec python3 ~/claude-share-to-session/claude_share.py start "NAME" -- <the original command>`
  Keep `cd` lines and everything else as they were.
* Session names: spaces allowed, no `:`, `.` or `|`.
* A launcher that is already running keeps working the old way until it is closed and reopened.
* Do not add sessions that run with `claude remote-control` (server mode without a
  terminal prompt): there is no input box to type into.

## Test

* `claude_share.py send --list` prints the open session names (this is what the phone sees).
* `claude_share.py send "NAME" "test"` types `test` into that session. Only do this with
  the user's OK, because it becomes a real message in their session.

## Troubleshooting

* Relay log: `~/.config/claude-share/relay.log`. `bad signature` means the Shortcut was
  built with old keys: rebuild with `setup` and re-import the Shortcut.
* Phone says the Mac is not reachable: Mac asleep/offline, or relay stopped
  (`setup` restarts it).
* Rotate keys: `setup --new-keys`, then re-import the Shortcut on the phone.
