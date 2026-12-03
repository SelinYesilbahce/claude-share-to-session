#!/usr/bin/env python3
"""claude-share: send links, notes and photos from the iPhone share sheet
into a Claude Code session that is already running on your Mac.

Pieces:
  * `claude-share start NAME [--dir DIR] -- CMD...`  runs CMD (e.g. `claude
    --remote-control NAME`) inside a tmux session that the relay can see.
  * `claude-share relay`  long-running listener (installed as a LaunchAgent).
    It subscribes to a private ntfy topic, answers "which sessions are open?"
    and pastes signed messages into the chosen tmux session.
  * an iOS Shortcut (built by `claude-share shortcut`) that shows up in the
    share sheet, asks which session to use and sends the message.

Only the Python standard library is used.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

APP = "claude-share"
CONFIG_DIR = Path(os.environ.get("CLAUDE_SHARE_HOME", Path.home() / ".config" / APP))
CONFIG_FILE = CONFIG_DIR / "config.json"
STATE_FILE = CONFIG_DIR / "state.json"
INBOX_DIR = CONFIG_DIR / "inbox"
LOG_FILE = CONFIG_DIR / "relay.log"
LAUNCH_LABEL = "com.github.claude-share.relay"
TMUX_FLAG = "@claude_share"
MAX_AGE_SECONDS = 10 * 60  # ignore send requests older than this
USER_AGENT = "claude-share/1.0"


# --------------------------------------------------------------------------- config

def load_config() -> dict:
    if not CONFIG_FILE.exists():
        sys.exit(f"{APP}: not set up yet. Run: {APP} setup")
    return json.loads(CONFIG_FILE.read_text())


def new_config(server: str) -> dict:
    alphabet = "abcdefghijkmnpqrstuvwxyz23456789"
    topic = "cs-" + "".join(secrets.choice(alphabet) for _ in range(24))
    return {"server": server.rstrip("/"), "topic": topic, "secret": secrets.token_hex(24)}


def save_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(path)


# --------------------------------------------------------------------------- signing

def signature(secret: str, rid: str, kind: str, session: str, text: str, image: str) -> str:
    """sha256 over secret|rid|kind|session|image|text.

    Only the last field (free text) may contain "|": rid is alphanumeric, kind is
    fixed, session names cannot contain "|" and image is a hex digest, so the
    joined string is unambiguous.

    iOS Shortcuts has "Generate Hash" but no HMAC, so the phone hashes the
    secret together with the fields. The secret itself never leaves the
    phone or the Mac, so a reader of the ntfy topic cannot forge messages.
    """
    raw = "|".join([secret, rid, kind, session, image, text])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def verify(cfg: dict, msg: dict) -> bool:
    if "|" in str(msg.get("s", "")) or str(msg.get("t")) not in ("list", "send"):
        return False
    img = str(msg.get("img", ""))
    if img and not (len(img) == 64 and all(c in "0123456789abcdef" for c in img.lower())):
        return False
    expected = signature(
        cfg["secret"],
        str(msg.get("rid", "")),
        str(msg.get("t", "")),
        str(msg.get("s", "")),
        str(msg.get("m", "")),
        str(msg.get("img", "")),
    )
    return hmac.compare_digest(expected, str(msg.get("sig", "")).strip().lower())


# --------------------------------------------------------------------------- tmux

def tmux_bin() -> str:
    found = shutil.which("tmux") or next(
        (p for p in ("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux") if Path(p).exists()), None
    )
    if not found:
        sys.exit(f"{APP}: tmux is not installed (brew install tmux)")
    return found


def tmux(*args: str, input_text: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [tmux_bin(), *args], input=input_text, capture_output=True, text=True
    )


def session_id(name: str) -> str | None:
    """tmux's "=name" target breaks on names with spaces, so use the $id."""
    res = tmux("list-sessions", "-F", "#{session_id}\t#{session_name}")
    for line in res.stdout.splitlines():
        sid, _, sname = line.partition("\t")
        if sname == name:
            return sid
    return None


def open_sessions() -> list[str]:
    res = tmux("list-sessions", "-F", "#{session_name}\t#{" + TMUX_FLAG + "}")
    if res.returncode != 0:
        return []
    names = []
    for line in res.stdout.splitlines():
        name, _, flag = line.partition("\t")
        if flag == "1":
            names.append(name)
    return sorted(names, key=str.casefold)


def paste_into(session: str, text: str) -> None:
    sid = session_id(session)
    if not sid:
        raise RuntimeError(f"{session} is not open")
    target = f"{sid}:"
    # bracketed paste keeps multi-line text as one message in Claude Code
    load = tmux("load-buffer", "-b", "claude-share", "-", input_text=text)
    if load.returncode != 0:
        raise RuntimeError(load.stderr.strip() or "tmux load-buffer failed")
    paste = tmux("paste-buffer", "-p", "-d", "-b", "claude-share", "-t", target)
    if paste.returncode != 0:
        raise RuntimeError(paste.stderr.strip() or "tmux paste-buffer failed")
    time.sleep(0.4)
    tmux("send-keys", "-t", target, "Enter")


# --------------------------------------------------------------------------- ntfy

def http(method: str, url: str, data: bytes | None = None, headers: dict | None = None,
         timeout: float = 20) -> bytes:
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("User-Agent", USER_AGENT)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


MAX_DOWNLOAD = 20 * 1024 * 1024


def same_origin(cfg: dict, url: str) -> bool:
    a, b = urllib.parse.urlparse(cfg["server"]), urllib.parse.urlparse(url)
    return (a.scheme, a.netloc) == (b.scheme, b.netloc)


def download(cfg: dict, url: str, timeout: float = 60) -> bytes:
    if not same_origin(cfg, url):
        raise ValueError(f"refusing to fetch from another host: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(MAX_DOWNLOAD + 1)
    if len(data) > MAX_DOWNLOAD:
        raise ValueError("download too large")
    return data


def reply(cfg: dict, rid: str, text: str) -> None:
    url = f"{cfg['server']}/{cfg['topic']}-r-{rid}"
    try:
        http("POST", url, text.encode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        log(f"reply failed for {rid}: {exc}")


def safe_rid(rid: str) -> bool:
    return 6 <= len(rid) <= 40 and all(c.isalnum() for c in rid)


# --------------------------------------------------------------------------- relay

def log(text: str) -> None:
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + text
    print(line, flush=True)
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a") as fh:
            fh.write(line + "\n")
        if LOG_FILE.stat().st_size > 2_000_000:
            LOG_FILE.replace(LOG_FILE.with_suffix(".old.log"))
    except OSError:
        pass


class Relay:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
        self.last_id: str | None = state.get("last_id")
        self.seen: dict[str, float] = state.get("seen", {})
        # images uploaded by the shortcut, keyed by "img-<rid>"
        self.images: dict[str, list[str]] = {}

    def save(self) -> None:
        cutoff = time.time() - 7 * 86400
        self.seen = {k: v for k, v in self.seen.items() if v > cutoff}
        save_json(STATE_FILE, {"last_id": self.last_id, "seen": self.seen})

    # one ntfy event -------------------------------------------------------
    def handle(self, event: dict) -> None:
        if event.get("event") != "message":
            return
        self.last_id = event.get("id") or self.last_id
        body = event.get("message", "")
        attachment = event.get("attachment") or {}

        if body.startswith("img-") and attachment.get("url"):
            # unsigned on its own: only used if its sha256 matches a signed message
            if safe_rid(body[4:]) and same_origin(self.cfg, attachment["url"]):
                self.images.setdefault(body, []).append(attachment["url"])
            return
        if attachment.get("url") and not body.lstrip().startswith("{"):
            # message longer than ntfy's limit arrives as a text attachment
            try:
                body = download(self.cfg, attachment["url"]).decode("utf-8")
            except Exception as exc:  # noqa: BLE001
                log(f"could not fetch long message: {exc}")
                return
        try:
            msg = json.loads(body)
        except ValueError:
            return
        if not isinstance(msg, dict):
            return
        rid = str(msg.get("rid", ""))
        if not safe_rid(rid):
            return
        if not verify(self.cfg, msg):
            log(f"rejected {rid}: bad signature")
            return
        if rid in self.seen:
            return
        self.seen[rid] = time.time()

        kind = msg.get("t")
        if kind == "list":
            sessions = open_sessions()
            reply(self.cfg, rid, "|".join(sessions) if sessions else "-")
            log(f"list -> {len(sessions)} sessions")
        elif kind == "send":
            age = time.time() - float(event.get("time", time.time()))
            if age > MAX_AGE_SECONDS:
                log(f"skipped {rid}: {int(age)}s old")
                return
            self.deliver(rid, msg)

    def deliver(self, rid: str, msg: dict) -> None:
        session = str(msg.get("s", ""))
        if session not in open_sessions():
            reply(self.cfg, rid, f"ERR {session} is not open on the Mac")
            log(f"send {rid}: session '{session}' not open")
            return
        text = str(msg.get("m", "")).strip()
        image_path = ""
        if msg.get("img"):
            image_path = self.fetch_image(rid, str(msg["img"]).lower())
            if not image_path:
                reply(self.cfg, rid, "ERR photo did not arrive")
                return
        if image_path:
            text = (text + "\n\n" if text else "") + image_path
        if not text:
            reply(self.cfg, rid, "ERR empty message")
            return
        try:
            paste_into(session, text)
        except RuntimeError as exc:
            reply(self.cfg, rid, f"ERR {exc}")
            log(f"send {rid}: {exc}")
            return
        reply(self.cfg, rid, "OK")
        log(f"send {rid} -> {session} ({len(text)} chars{', photo' if image_path else ''})")

    def fetch_image(self, rid: str, digest: str) -> str:
        """Download the photo whose sha256 the signed message vouches for."""
        key = f"img-{rid}"
        for _ in range(20):  # the photo event may arrive just after the message
            if key in self.images:
                break
            time.sleep(0.25)
        for url in self.images.pop(key, []):
            try:
                data = download(self.cfg, url)
            except Exception as exc:  # noqa: BLE001
                log(f"photo download failed: {exc}")
                continue
            if hashlib.sha256(data).hexdigest() != digest:
                log(f"photo for {rid} ignored: hash mismatch")
                continue
            INBOX_DIR.mkdir(parents=True, exist_ok=True)
            ext = Path(urllib.parse.urlparse(url).path).suffix.lower()
            if ext not in {".jpg", ".jpeg", ".png", ".heic", ".gif", ".webp"}:
                ext = ".jpg"
            path = INBOX_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}-{rid}{ext}"
            path.write_bytes(data)
            return str(path)
        return ""

    # stream loop -----------------------------------------------------------
    def run(self) -> None:
        log(f"relay started, topic {self.cfg['topic'][:6]}…")
        backoff = 1
        while True:
            since = self.last_id or "1m"
            url = f"{self.cfg['server']}/{self.cfg['topic']}/json?since={since}"
            try:
                req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=90) as resp:
                    backoff = 1
                    for raw in resp:
                        line = raw.decode("utf-8").strip()
                        if not line:
                            continue
                        try:
                            event = json.loads(line)
                        except ValueError:
                            continue
                        try:
                            self.handle(event)
                        except Exception as exc:  # noqa: BLE001
                            log(f"error handling event: {exc}")
                        if event.get("event") == "message":
                            self.save()
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                log(f"connection lost ({exc}); retrying in {backoff}s")
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)


# --------------------------------------------------------------------------- start

def cmd_start(args: argparse.Namespace) -> None:
    name = args.name
    if any(c in name for c in ":.|"):
        sys.exit(f"{APP}: session name cannot contain ':', '.' or '|'")
    interactive = sys.stdin.isatty() and sys.stdout.isatty()
    existing = session_id(name)
    if existing:
        if interactive:
            os.execv(tmux_bin(), [tmux_bin(), "attach-session", "-t", existing])
        print(f"session '{name}' is already running")
        return
    if not args.command:
        sys.exit(f"{APP}: give the command to run after --")
    workdir = os.path.expanduser(args.dir or os.getcwd())
    options = [(TMUX_FLAG, "1"), ("mouse", "on"), ("status", "off")]
    if interactive and not args.keep:
        # closing the Terminal window ends the session, like a normal window
        options.append(("destroy-unattached", "on"))
    if not interactive:
        res = tmux("new-session", "-d", "-s", name, "-c", workdir, "-x", "200", "-y", "50",
                   *args.command)
        if res.returncode != 0:
            sys.exit(res.stderr.strip())
        sid = session_id(name)
        for key, value in options:
            tmux("set-option", "-t", sid, key, value)
        tmux("set-option", "-s", "focus-events", "on")
        print(f"session '{name}' is running (attach with: tmux attach -t '{name}')")
        return
    # create and attach in one tmux call so the session is never unattached;
    # options without -t apply to the session just created
    argv = [tmux_bin(), "new-session", "-s", name, "-c", workdir, *args.command]
    for key, value in options:
        argv += [";", "set-option", key, value]
    argv += [";", "set-option", "-s", "focus-events", "on"]
    os.execv(tmux_bin(), argv)


# --------------------------------------------------------------------------- setup

def launch_agent_plist(python: str, script: str) -> str:
    path_env = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LAUNCH_LABEL}</string>
  <key>ProgramArguments</key>
  <array><string>{python}</string><string>{script}</string><string>relay</string></array>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>{path_env}</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>{CONFIG_DIR}/launchd.out.log</string>
  <key>StandardErrorPath</key><string>{CONFIG_DIR}/launchd.err.log</string>
</dict>
</plist>
"""


def cmd_setup(args: argparse.Namespace) -> None:
    tmux_bin()
    if CONFIG_FILE.exists() and not args.new_keys:
        cfg = load_config()
        print(f"Using existing settings in {CONFIG_FILE}")
    else:
        cfg = new_config(args.server)
        save_json(CONFIG_FILE, cfg)
        print(f"Created new private topic and secret in {CONFIG_FILE}")

    script = str(Path(__file__).resolve())
    plist = Path.home() / "Library" / "LaunchAgents" / f"{LAUNCH_LABEL}.plist"
    plist.parent.mkdir(parents=True, exist_ok=True)
    plist.write_text(launch_agent_plist(sys.executable, script))
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout", f"gui/{uid}/{LAUNCH_LABEL}"], capture_output=True)
    res = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(plist)],
                         capture_output=True, text=True)
    if res.returncode != 0:
        sys.exit(f"could not start the relay: {res.stderr.strip()}")
    print("Relay is running in the background and starts with the Mac.")

    from shortcut import build_shortcut  # local module
    out = build_shortcut(cfg, Path(args.shortcut_dir).expanduser(), args.lang)
    print(f"Shortcut file: {out}")
    print("Open it on the Mac (it syncs to the iPhone through iCloud) or AirDrop it to the iPhone.")


def cmd_uninstall(_: argparse.Namespace) -> None:
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout", f"gui/{uid}/{LAUNCH_LABEL}"], capture_output=True)
    plist = Path.home() / "Library" / "LaunchAgents" / f"{LAUNCH_LABEL}.plist"
    plist.unlink(missing_ok=True)
    print("Relay stopped and removed. Settings are kept in", CONFIG_DIR)


def cmd_status(_: argparse.Namespace) -> None:
    cfg = load_config()
    uid = os.getuid()
    running = subprocess.run(["launchctl", "print", f"gui/{uid}/{LAUNCH_LABEL}"],
                             capture_output=True).returncode == 0
    print("relay:", "running" if running else "NOT running")
    print("server:", cfg["server"])
    print("open sessions:", ", ".join(open_sessions()) or "(none)")


def cmd_send(args: argparse.Namespace) -> None:
    """Act like the phone: useful for testing end to end."""
    cfg = load_config()
    rid = secrets.token_hex(6)
    if args.list:
        kind, session, text = "list", "", ""
    else:
        kind, session, text = "send", args.session, args.text
    msg = {"v": 1, "t": kind, "rid": rid, "s": session, "m": text, "img": ""}
    msg["sig"] = signature(cfg["secret"], rid, kind, session, text, "")
    http("POST", f"{cfg['server']}/{cfg['topic']}", json.dumps(msg).encode("utf-8"),
         {"Content-Type": "application/json"})
    for _ in range(20):
        time.sleep(0.5)
        out = http("GET", f"{cfg['server']}/{cfg['topic']}-r-{rid}/raw?poll=1").decode().strip()
        if out:
            print(out)
            return
    sys.exit("no answer from the relay")


def main() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    p = argparse.ArgumentParser(prog=APP, description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("setup", help="create keys, start the relay, build the iOS Shortcut")
    s.add_argument("--server", default="https://ntfy.sh")
    s.add_argument("--new-keys", action="store_true", help="make a new topic and secret")
    s.add_argument("--shortcut-dir", default="~/Downloads")
    s.add_argument("--lang", default="en", choices=["en", "tr"], help="language of the Shortcut")
    s.set_defaults(func=cmd_setup)

    s = sub.add_parser("start", help="run a command in a shareable tmux session")
    s.add_argument("name")
    s.add_argument("--dir")
    s.add_argument("--keep", action="store_true",
                   help="keep running after the Terminal window is closed")
    s.set_defaults(func=cmd_start)

    sub.add_parser("relay", help="run the listener (normally started by launchd)").set_defaults(
        func=lambda a: Relay(load_config()).run())
    sub.add_parser("status").set_defaults(func=cmd_status)
    sub.add_parser("sessions").set_defaults(func=lambda a: print("\n".join(open_sessions())))
    sub.add_parser("uninstall").set_defaults(func=cmd_uninstall)

    s = sub.add_parser("send", help="send a test message the way the phone does")
    s.add_argument("--list", action="store_true")
    s.add_argument("session", nargs="?", default="")
    s.add_argument("text", nargs="?", default="")
    s.set_defaults(func=cmd_send)

    argv = sys.argv[1:]
    command: list[str] = []
    if "--" in argv:
        cut = argv.index("--")
        argv, command = argv[:cut], argv[cut + 1:]
    args = p.parse_args(argv)
    args.command = command
    args.func(args)


if __name__ == "__main__":
    main()
