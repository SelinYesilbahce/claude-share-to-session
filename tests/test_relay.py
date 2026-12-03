import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ["CLAUDE_SHARE_HOME"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claude_share as cs  # noqa: E402
import shortcut  # noqa: E402

CFG = {"server": "https://example.invalid", "topic": "cs-test", "secret": "s3cret"}


def signed(**fields):
    msg = {"t": "send", "rid": "abc123def", "s": "Work", "m": "hello", "img": ""}
    msg.update(fields)
    msg["sig"] = cs.signature(CFG["secret"], msg["rid"], msg["t"], msg["s"], msg["m"], msg["img"])
    return msg


def event(msg, age=0):
    return {"event": "message", "id": "x", "time": time.time() - age, "message": json.dumps(msg)}


class RelayTest(unittest.TestCase):
    def setUp(self):
        self.replies, self.pasted = [], []
        cs.reply = lambda cfg, rid, text: self.replies.append((rid, text))
        cs.paste_into = lambda session, text: self.pasted.append((session, text))
        cs.open_sessions = lambda: ["Work", "Other one"]
        self.relay = cs.Relay(CFG)
        self.relay.seen = {}

    def test_list(self):
        self.relay.handle(event(signed(t="list", s="", m="")))
        self.assertEqual(self.replies, [("abc123def", "Work|Other one")])

    def test_send(self):
        self.relay.handle(event(signed(m="çğü\nhttps://x.y")))
        self.assertEqual(self.pasted, [("Work", "çğü\nhttps://x.y")])
        self.assertEqual(self.replies[-1][1], "OK")

    def test_bad_signature_ignored(self):
        msg = signed()
        msg["m"] = "tampered"
        self.relay.handle(event(msg))
        self.assertEqual((self.pasted, self.replies), ([], []))

    def test_replay_ignored(self):
        self.relay.handle(event(signed()))
        self.relay.handle(event(signed()))
        self.assertEqual(len(self.pasted), 1)

    def test_old_message_dropped(self):
        self.relay.handle(event(signed(), age=3600))
        self.assertEqual(self.pasted, [])

    def test_unknown_session(self):
        self.relay.handle(event(signed(s="Nope")))
        self.assertTrue(self.replies[-1][1].startswith("ERR"))
        self.assertEqual(self.pasted, [])


class ShortcutTest(unittest.TestCase):
    def test_workflow_is_share_sheet_and_has_no_plain_secret_in_json_body(self):
        wf = shortcut.workflow(CFG, "tr")
        self.assertEqual(wf["WFWorkflowTypes"], ["ActionExtension"])
        bodies = [a for a in wf["WFWorkflowActions"]
                  if a["WFWorkflowActionParameters"].get("WFJSONValues")]
        self.assertEqual(len(bodies), 2)
        self.assertNotIn(CFG["secret"], json.dumps([b["WFWorkflowActionParameters"]["WFJSONValues"]
                                                    for b in bodies]))

    def test_text_token_ranges_use_utf16(self):
        tok = shortcut.text("ğ😀", shortcut.var("x"))
        self.assertIn("{3, 1}", tok["Value"]["attachmentsByRange"])


if __name__ == "__main__":
    unittest.main()
