from __future__ import annotations

from email.message import EmailMessage


class FakeIMAP4:
    """Minimal IMAP fake for unit/contract-style tests (no network)."""

    def __init__(self):
        self.capabilities_list = [b"IMAP4rev1 MOVE UIDPLUS"]
        self.selected = None
        self.readonly = None
        self.folders = {
            "INBOX": {
                "1": {
                    "flags": [b"\\Seen"],
                    "headers": {
                        "From": "Alice <alice@example.com>",
                        "Subject": "Hello",
                        "Date": "Fri, 1 Jan 2026 00:00:00 +0000",
                        "Message-ID": "<m1@example.com>",
                        "List-Unsubscribe": "",
                        "List-Id": "",
                    },
                },
                "2": {
                    "flags": [],
                    "headers": {
                        "From": "Promo <promo@shop.example>",
                        "Subject": "Sale",
                        "Date": "Fri, 1 Jan 2026 01:00:00 +0000",
                        "Message-ID": "<m2@example.com>",
                        "List-Unsubscribe": "<mailto:unsub@shop.example>",
                        "List-Id": "<list.shop.example>",
                    },
                },
            }
        }
        self.messages = self.folders["INBOX"]  # backward compat for existing tests
        self.uidvalidity_value = b"12345"
        self.created_folders: list[str] = []
        self.moves: list[tuple[str, str]] = []
        self.next_uid = 200

    def login(self, username, password):
        return ("OK", [b"logged in"])

    def capability(self):
        return ("OK", self.capabilities_list)

    def select(self, folder, readonly=True):
        folder = str(folder).strip('"')
        self.selected = folder
        self.readonly = readonly
        self.folders.setdefault(folder, {})
        self.messages = self.folders[folder]
        return ("OK", [b"1"])

    def response(self, name):
        if name.upper() == "UIDVALIDITY":
            return ("OK", [self.uidvalidity_value])
        return ("OK", [None])

    def uid(self, cmd, *args):
        cmd = cmd.upper()
        if cmd == "SEARCH":
            args_u = [str(a).upper() for a in args]
            if "HEADER" in args_u and "MESSAGE-ID" in args_u:
                # pattern: HEADER Message-ID <value>
                needle = str(args[-1]).strip().strip('"').strip("'")
                ids = [uid for uid, m in self.messages.items() if m["headers"].get("Message-ID") == needle]
                return ("OK", [" ".join(ids).encode()])
            unseen = "UNSEEN" in args_u
            if unseen:
                ids = [uid for uid, m in self.messages.items() if b"\\Seen" not in m["flags"]]
            else:
                ids = list(self.messages.keys())
            return ("OK", [" ".join(ids).encode()])
        if cmd == "FETCH":
            uid_set = str(args[0])
            wanted = uid_set.split(",")
            out = []
            for uid in wanted:
                m = self.messages[uid]
                em = EmailMessage()
                for k, v in m["headers"].items():
                    em[k] = v
                raw = em.as_bytes()
                flags = b" ".join(m["flags"])
                meta = f'{uid} (UID {uid} FLAGS ({flags.decode()}))'.encode()
                out.append((meta, raw))
            return ("OK", out)
        if cmd == "MOVE":
            uid, dest = args
            uid = str(uid)
            dest = str(dest).strip('"')
            self.moves.append((uid, dest))
            src_folder = self.selected or "INBOX"
            msg = self.folders.setdefault(src_folder, {}).pop(uid, None)
            # simulate UID change in destination folder
            new_uid = str(self.next_uid)
            self.next_uid += 1
            if msg is not None:
                self.folders.setdefault(dest, {})[new_uid] = msg
            return ("OK", [b"moved"])
        if cmd == "COPY":
            return ("OK", [b"copied"])
        if cmd == "STORE":
            return ("OK", [b"stored"])
        if cmd == "EXPUNGE":
            return ("OK", [b"expunged"])
        raise AssertionError(f"Unexpected UID cmd: {cmd} {args}")

    def create(self, folder):
        self.created_folders.append(folder)
        return ("OK", [b"created"])

    def logout(self):
        return ("BYE", [b"bye"])
