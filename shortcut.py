"""Builds the iOS Shortcut that appears in the share sheet.

The Shortcut is generated per user because it carries that user's private
ntfy topic and signing secret. It is signed with `shortcuts sign` (macOS).

Flow on the phone:
  1. ask the Mac which sessions are open (signed "list" request)
  2. pick a session, type an optional note
  3. upload the shared photo (if any) and send the signed message
  4. show "sent" or the error the Mac returned
"""
from __future__ import annotations

import plistlib
import subprocess
import tempfile
import uuid
from pathlib import Path

NAME = "Send to Claude session"
OBJ = "￼"  # placeholder character Shortcuts uses for variables in text


# --------------------------------------------------------------------------- tokens

def var(name: str) -> dict:
    return {"Type": "Variable", "VariableName": name}


def out(uid: str, name: str) -> dict:
    return {"Type": "ActionOutput", "OutputUUID": uid, "OutputName": name}


INPUT = {"Type": "ExtensionInput"}
NOW = {"Type": "CurrentDate"}


def attach(a: dict) -> dict:
    return {"Value": a, "WFSerializationType": "WFTextTokenAttachment"}


def text(*parts) -> dict:
    """Mix of plain strings and variable dicts -> WFTextTokenString."""
    s, ranges = "", {}
    for part in parts:
        if isinstance(part, str):
            s += part
        else:
            pos = len(s.encode("utf-16-le")) // 2
            ranges[f"{{{pos}, 1}}"] = part
            s += OBJ
    return {"Value": {"string": s, "attachmentsByRange": ranges},
            "WFSerializationType": "WFTextTokenString"}


def dictionary(items: list[tuple[str, dict]]) -> dict:
    return {
        "Value": {"WFDictionaryFieldValueItems": [
            {"WFItemType": 0, "WFKey": text(k), "WFValue": v} for k, v in items
        ]},
        "WFSerializationType": "WFDictionaryFieldValue",
    }


# --------------------------------------------------------------------------- actions

class Builder:
    def __init__(self):
        self.actions: list[dict] = []

    def add(self, ident: str, **params) -> str:
        uid = str(uuid.uuid4()).upper()
        params.setdefault("UUID", uid)
        self.actions.append({"WFWorkflowActionIdentifier": f"is.workflow.actions.{ident}",
                             "WFWorkflowActionParameters": params})
        return params["UUID"]

    def hash(self, *parts) -> dict:
        """SHA-256 of a text; returns the output token (hex)."""
        t = self.add("gettext", WFTextActionText=text(*parts))
        h = self.add("hash", WFHashType="SHA256", WFInput=attach(out(t, "Text")))
        return out(h, "Hash")

    def set_var(self, name: str, value: dict) -> None:
        self.add("setvariable", WFVariableName=name, WFInput=attach(value))

    def text_var(self, name: str, *parts) -> None:
        uid = self.add("gettext", WFTextActionText=text(*parts))
        self.set_var(name, out(uid, "Text"))

    def if_(self, value: dict, condition: int, compare: str | None = None):
        group = str(uuid.uuid4()).upper()
        params = {"GroupingIdentifier": group, "WFControlFlowMode": 0,
                  "WFCondition": condition,
                  "WFInput": {"Type": "Variable", "Variable": attach(value)}}
        if compare is not None:
            params["WFConditionalActionString"] = compare
        self.add("conditional", **params)
        return group

    def if_empty(self, name: str):
        """True when the text variable is empty (Shortcuts' "has no value" is
        unreliable for an empty download, so count the characters)."""
        n = self.add("count", WFCountType="Characters", Input=attach(var(name)))
        group = str(uuid.uuid4()).upper()
        self.add("conditional", GroupingIdentifier=group, WFControlFlowMode=0,
                 WFCondition=LESS_THAN, WFNumberValue=1,
                 WFInput={"Type": "Variable", "Variable": attach(out(n, "Count"))})
        return group

    def else_(self, group: str) -> None:
        self.add("conditional", GroupingIdentifier=group, WFControlFlowMode=1)

    def end(self, group: str) -> None:
        self.add("conditional", GroupingIdentifier=group, WFControlFlowMode=2)

    def alert(self, title: str, message) -> None:
        msg = message if isinstance(message, dict) else text(message)
        self.add("alert", WFAlertActionTitle=title, WFAlertActionMessage=msg,
                 WFAlertActionCancelButtonShown=False)

    def get(self, url: dict) -> str:
        return self.add("downloadurl", WFURL=url, WFHTTPMethod="GET")

    def wait(self, seconds: float) -> None:
        self.add("delay", WFDelayTime=seconds)


HAS_VALUE, NO_VALUE, IS, LESS_THAN = 100, 101, 4, 0


def poll_reply(b: Builder, reply_url: dict, into: str, waits: tuple[float, ...]) -> None:
    """GET the one-off reply topic, retrying after each wait if still empty."""
    def fetch():
        got = b.get(reply_url)
        trimmed = b.add("text.replace", WFInput=text(out(got, "Contents of URL")),
                        WFReplaceTextRegularExpression=True,
                        WFReplaceTextFind=r"^\s+|\s+$", WFReplaceTextReplace="")
        b.set_var(into, out(trimmed, "Updated Text"))

    b.wait(waits[0])
    fetch()
    for w in waits[1:]:
        g = b.if_empty(into)
        b.wait(w)
        fetch()
        b.end(g)


def build_actions(server: str, topic: str, secret: str, lang: dict) -> list[dict]:
    b = Builder()
    inbox = f"{server}/{topic}"

    # request id: time + random number
    d = b.add("format.date", WFDateFormatStyle="Custom", WFDateFormat="yyyyMMddHHmmss",
              WFDate=text(NOW))
    r = b.add("number.random", WFRandomNumberMinimum=1000, WFRandomNumberMaximum=9999)
    b.text_var("rid", out(d, "Formatted Date"), out(r, "Random Number"))
    reply_url = text(f"{inbox}-r-", var("rid"), "/raw?poll=1")

    # 1. which sessions are open?
    h = b.hash(f"{secret}|", var("rid"), "|list|||")  # rid|kind|session|image|text
    b.add("downloadurl", WFURL=text(inbox), WFHTTPMethod="POST", WFHTTPBodyType="JSON",
          WFJSONValues=dictionary([
              ("v", text("1")), ("t", text("list")), ("rid", text(var("rid"))),
              ("s", text("")), ("m", text("")), ("img", text("")),
              ("sig", text(h)),
          ]))
    poll_reply(b, reply_url, "sessions", (1.5, 2, 3))

    g = b.if_empty("sessions")
    b.alert(lang["offline_title"], lang["offline_body"])
    b.add("exit")
    b.end(g)
    g = b.if_(var("sessions"), IS, "-")
    b.alert(lang["none_title"], lang["none_body"])
    b.add("exit")
    b.end(g)

    split = b.add("text.split", text=text(var("sessions")), WFTextSeparator="Custom",
                  WFTextCustomSeparator="|")
    choose = b.add("choosefromlist", WFInput=attach(out(split, "Split Text")),
                   WFChooseFromListActionPrompt=lang["choose"])
    b.set_var("session", out(choose, "Chosen Item"))

    ask = b.add("ask", WFAskActionPrompt=lang["note"], WFInputType="Text",
                WFAskActionDefaultAnswer="")
    b.set_var("note", out(ask, "Provided Input"))

    # 2. photo or text?
    imgs = b.add("detect.images", WFInput=attach(INPUT))
    g = b.if_(out(imgs, "Images"), HAS_VALUE)
    first = b.add("getitemfromlist", WFInput=attach(out(imgs, "Images")),
                  WFItemSpecifier="First Item")
    jpg = b.add("image.convert", WFInput=attach(out(first, "Item from List")),
                WFImageFormat="JPEG", WFImageCompressionQuality=0.8,
                WFImagePreserveMetadata=False)
    b.add("downloadurl", WFURL=text(inbox), WFHTTPMethod="PUT", WFHTTPBodyType="File",
          WFRequestVariable=attach(out(jpg, "Converted Image")), ShowHeaders=True,
          WFHTTPHeaders=dictionary([
              ("X-Message", text("img-", var("rid"))),
              ("Filename", text(var("rid"), ".jpg")),
          ]))
    # the signed "img" field is the photo's sha256, so the Mac only accepts this exact file
    ih = b.add("hash", WFHashType="SHA256", WFInput=attach(out(jpg, "Converted Image")))
    b.text_var("img", out(ih, "Hash"))
    b.text_var("message", var("note"))
    b.else_(g)
    b.text_var("img", "")
    b.text_var("message", var("note"), "\n", INPUT)
    b.end(g)

    # 3. send
    h2 = b.hash(f"{secret}|", var("rid"), "|send|", var("session"), "|", var("img"), "|",
                var("message"))
    b.add("downloadurl", WFURL=text(inbox), WFHTTPMethod="POST", WFHTTPBodyType="JSON",
          WFJSONValues=dictionary([
              ("v", text("1")), ("t", text("send")), ("rid", text(var("rid"))),
              ("s", text(var("session"))), ("m", text(var("message"))),
              ("img", text(var("img"))), ("sig", text(h2)),
          ]))
    poll_reply(b, reply_url, "answer", (1.5, 2, 3, 4))

    g = b.if_(var("answer"), IS, "OK")
    b.add("notification", WFNotificationActionTitle=lang["sent_title"],
          WFNotificationActionBody=text(var("session")))
    b.else_(g)
    g2 = b.if_empty("answer")
    b.alert(lang["noanswer_title"], lang["noanswer_body"])
    b.else_(g2)
    b.alert(lang["error_title"], text(var("answer")))
    b.end(g2)
    b.end(g)
    return b.actions


LANG = {
    "en": {
        "name": "Send to Claude session",
        "offline_title": "Mac not reachable",
        "offline_body": "Is the Mac on and connected to the internet?",
        "none_title": "No open sessions",
        "none_body": "Start a session on the Mac with claude-share start.",
        "choose": "Which Claude session?",
        "note": "Your note (can be empty)",
        "sent_title": "Sent ✓",
        "noanswer_title": "No answer",
        "noanswer_body": "The Mac did not confirm. Check the session on the Mac.",
        "error_title": "Not sent",
    },
    "tr": {
        "name": "Claude'a gönder",
        "offline_title": "Mac'e ulaşılamadı",
        "offline_body": "Mac açık ve internete bağlı mı?",
        "none_title": "Açık oturum yok",
        "none_body": "Mac'te bir Claude oturumu başlat (masaüstündeki kısayol).",
        "choose": "Hangi Claude oturumuna?",
        "note": "Notun (boş bırakabilirsin)",
        "sent_title": "Gönderildi ✓",
        "noanswer_title": "Cevap gelmedi",
        "noanswer_body": "Mac onaylamadı. Mac'teki oturuma bir bak.",
        "error_title": "Gönderilemedi",
    },
}


def workflow(cfg: dict, lang_code: str = "en") -> dict:
    lang = LANG.get(lang_code, LANG["en"])
    return {
        "WFWorkflowActions": build_actions(cfg["server"], cfg["topic"], cfg["secret"], lang),
        "WFWorkflowClientVersion": "2607.0.2",
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowIcon": {"WFWorkflowIconStartColor": 4282601983,
                           "WFWorkflowIconGlyphNumber": 59511},
        "WFWorkflowTypes": ["ActionExtension"],
        "WFWorkflowInputContentItemClasses": [
            "WFURLContentItem", "WFStringContentItem", "WFImageContentItem",
            "WFSafariWebPageContentItem", "WFRichTextContentItem",
        ],
        "WFWorkflowHasShortcutInputVariables": True,
        "WFWorkflowImportQuestions": [],
        "WFQuickActionSurfaces": [],
    }


def build_shortcut(cfg: dict, out_dir: Path, lang_code: str = "en") -> Path:
    name = LANG.get(lang_code, LANG["en"])["name"]
    out_dir.mkdir(parents=True, exist_ok=True)
    signed = out_dir / f"{name}.shortcut"
    with tempfile.TemporaryDirectory() as tmp:
        unsigned = Path(tmp) / "unsigned.shortcut"
        unsigned.write_bytes(plistlib.dumps(workflow(cfg, lang_code), fmt=plistlib.FMT_BINARY))
        res = subprocess.run(["shortcuts", "sign", "--mode", "anyone", "--input", str(unsigned),
                              "--output", str(signed)], capture_output=True, text=True)
        if res.returncode != 0 or not signed.exists():
            raise RuntimeError(f"shortcuts sign failed: {res.stderr.strip()}")
    return signed
