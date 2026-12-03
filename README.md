# claude-share-to-session

[![tests](https://github.com/SelinYesilbahce/claude-share-to-session/actions/workflows/tests.yml/badge.svg)](https://github.com/SelinYesilbahce/claude-share-to-session/actions/workflows/tests.yml)
![macOS](https://img.shields.io/badge/macOS-supported-black?logo=apple)
![iOS Shortcuts](https://img.shields.io/badge/iOS-Shortcuts-red?logo=shortcuts)
![Python](https://img.shields.io/badge/python-3.9%2B-blue?logo=python&logoColor=white)
![No dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow)](LICENSE)

Send links, notes and photos from the **iPhone share sheet** straight into a
**Claude Code session that is already running on your Mac**, and pick which session.

The Claude iOS app's share target always opens a *new* chat. If you run long-lived
Claude Code sessions on your Mac (for example with `claude --remote-control`), you
usually want to drop a link into one of *those* instead. This project adds a
**"Send to Claude session"** entry to the share sheet:

1. In any app, tap **Share → Send to Claude session**
2. Pick a session from the list of sessions open on your Mac
3. Type an optional note → the link/photo and note land in that session as if you typed them

You then follow the conversation as usual, on the Mac or via Remote Control in the Claude app.

## How it works

```
iPhone Shortcut ──HTTPS──▶ ntfy topic (private, random name) ◀──stream── relay on your Mac ──tmux──▶ Claude Code session
```

* **Sessions run inside tmux.** `claude-share start NAME -- claude ...` starts Claude
  Code in a tmux session and marks it as shareable. Nothing changes in how you use it:
  the Terminal window looks the same and closing it ends the session.
* **The relay** (a small Python script, standard library only, run by launchd) listens
  to your private [ntfy](https://ntfy.sh) topic. No port is opened on your Mac.
* **The Shortcut** asks the relay which sessions are open, lets you pick one, and sends
  the message. Photos are uploaded as ntfy attachments, downloaded by the relay to
  `~/.config/claude-share/inbox/` and passed to Claude as a file path.

### Security

* The topic name is random (27 characters) and the Shortcut **signs** every request
  with a secret that never leaves your phone and your Mac
  (`sha256(secret|fields)`; Shortcuts has no HMAC). Messages without a valid
  signature are ignored, request ids are never accepted twice, and send requests older
  than 10 minutes are dropped.
* Messages travel through the ntfy server you choose. With the public `ntfy.sh` the
  operator could read the links and notes you send (but not forge messages). If that
  matters to you, [self-host ntfy](https://docs.ntfy.sh/install/) and run
  `claude-share setup --server https://your-ntfy --new-keys`, or keep it on a private
  network such as Tailscale.
* Anything you send is typed into a Claude Code session. Treat the Shortcut file like a
  password: it contains your topic and secret. Re-run `setup --new-keys` to rotate them.

## Requirements

* macOS with Python 3.9+ and [tmux](https://github.com/tmux/tmux) (`brew install tmux`)
* Claude Code
* iPhone with the Shortcuts app, signed in to the same iCloud account as the Mac
  (or AirDrop the Shortcut file)

## Install

```sh
git clone https://github.com/SelinYesilbahce/claude-share-to-session ~/claude-share-to-session
cd ~/claude-share-to-session
python3 claude_share.py setup            # add --lang tr for a Turkish Shortcut
open ~/Downloads/"Send to Claude session.shortcut"   # click "Add Shortcut"
```

`setup` creates your private topic and secret (`~/.config/claude-share/config.json`),
installs the relay as a LaunchAgent (starts with the Mac) and builds a signed Shortcut.
The Shortcut syncs to your iPhone through iCloud. The first time you use it, iOS asks
whether it may connect to `ntfy.sh`: allow it.

Or let Claude do it: copy `skill/SKILL.md` into `~/.claude/skills/claude-share/` and
ask Claude Code to "set up claude-share".

## Start sessions that can receive messages

```sh
python3 ~/claude-share-to-session/claude_share.py start "Research" --dir ~/projects/x -- \
  claude --remote-control "Research"
```

A double-clickable launcher (`Research.command` on the Desktop):

```sh
#!/bin/zsh -l
cd ~/projects/x || exit 1
exec python3 ~/claude-share-to-session/claude_share.py start "Research" -- \
  caffeinate -i claude --remote-control "Research"
```

Session names may contain spaces but not `:`, `.` or `|`. Use `--keep` to let a
session keep running after its Terminal window is closed (`tmux attach -t NAME` to
get it back).

## Commands

| command | what it does |
|---|---|
| `setup [--lang tr] [--server URL] [--new-keys]` | keys + background relay + Shortcut |
| `start NAME [--dir DIR] [--keep] -- CMD...` | run CMD in a shareable tmux session |
| `status` | is the relay running, which sessions are open |
| `send SESSION TEXT` / `send --list` | send like the phone does (for testing) |
| `uninstall` | stop and remove the relay |

Logs: `~/.config/claude-share/relay.log`.

## Troubleshooting

* **"Mac not reachable"**: the Mac is asleep or offline, or the relay is not running
  (`claude-share status`). Launchers that use `caffeinate -i` keep the Mac awake while
  the session is open (not when the lid is closed).
* **Session not in the list**: it was not started with `claude-share start`.
* **Message arrives but is not submitted**: Claude Code was showing a dialog
  (permission prompt etc.); answer it on the Mac or in Remote Control.

## Contact

Questions, ideas or problems: open an issue, or write to Selin Yeşilbahçe at
[selinyesilbahce@gmail.com](mailto:selinyesilbahce@gmail.com).

## License

MIT
