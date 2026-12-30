"""Saved chats: listing, search, loading, saving and export."""
import json

from PySide6.QtCore import Slot


class ChatsBridge:
    @Slot(result="QVariantMap")
    def sessionsInfo(self):
        sessions = getattr(self, "_sessions", None)
        return {"memoryOnly": bool(sessions is None or sessions.memory_only),
                "error": sessions.error if sessions is not None else ""}

    @Slot(result="QVariantList")
    def sessionsList(self):
        sessions = getattr(self, "_sessions", None)
        return sessions.list_chats() if sessions is not None else []

    @Slot(result=str)
    def newChatId(self):
        sessions = getattr(self, "_sessions", None)
        if sessions is not None:
            return sessions.new_id()
        import uuid
        return uuid.uuid4().hex

    @Slot("QVariantMap")
    def saveChatMeta(self, chat):
        sessions = getattr(self, "_sessions", None)
        if sessions is not None:
            sessions.save_chat(dict(chat))

    @Slot(str, result="QVariantList")
    def searchChats(self, query):
        sessions = getattr(self, "_sessions", None)
        if sessions is None:
            return []
        return sessions.search(query)

    @Slot(str, result="QVariantList")
    def loadChatMessages(self, chat_id):
        """Messages of one chat, lazily. A trailing user message with no answer
        gets a synthetic interrupted assistant row — persisted once so the
        alternation the UI relies on survives reloads."""
        sessions = getattr(self, "_sessions", None)
        if sessions is None:
            return []
        messages = sessions.load_messages(chat_id)
        for message in messages:
            self._rehydrate_pictures(sessions, message)
        if (messages and messages[-1].get("role") == "user") or (messages and messages[-1].get("mine")):
            row = {"mine": False, "body": "", "error": "This answer was interrupted.",
                   "interrupted": True, "invocations": [], "parts": [], "files": [],
                   "courseRecords": [], "usage": {}}
            messages.append(row)
            sessions.save_messages(chat_id, len(messages) - 1, [self._persistable(row)])
        return messages

    @staticmethod
    def _persistable(message):
        """Strip live-only state before writing; keep body, caption, pictures,
        parts, thinking, invocations, usage, error, files, courseRecords,
        activeImages — never retryTurn or provider data."""
        keep = ("mine", "body", "caption", "pictures", "parts", "thinking", "expanded",
                "error", "usage", "files", "courseRecords", "activeImages", "invocations",
                "interrupted", "replyImages", "hidden")
        out = {key: message[key] for key in keep if key in message and message[key] not in (None, "", [], {})}
        if "mine" in message:
            out["mine"] = bool(message["mine"])
        if isinstance(out.get("invocations"), list):
            capped = []
            for inv in out["invocations"]:
                if not isinstance(inv, dict):
                    continue
                row = dict(inv)
                row.pop("t0", None)  # monotonic clock means nothing after restore
                text = str(row.get("thinking", "") or "")
                if len(text) > 6000:
                    row["thinking"] = text[-6000:]
                capped.append(row)
            out["invocations"] = capped
        return out

    @staticmethod
    def _extract_pictures(sessions, message, blob_list=None):
        """Pictures travel as data: URLs inside the UI; in the database the png
        bytes live once in the blobs table and the row keeps only the hash."""
        import base64, hashlib
        reply_images = message.get("replyImages")
        if reply_images:
            stored_images = []
            for image in reply_images:
                item = dict(image) if isinstance(image, dict) else {}
                data64 = item.pop("data", "")
                if data64:
                    try:
                        data = base64.b64decode(data64)
                    except ValueError:
                        data = b""
                    if data:
                        digest = hashlib.sha256(data).hexdigest()
                        if blob_list is not None:
                            blob_list.append((digest, data))
                        else:
                            sessions.save_blob(digest, data)
                        item["blob"] = digest
                stored_images.append(item)
            message["replyImages"] = stored_images
        pictures = message.get("pictures")
        if not pictures:
            return
        stored = []
        for pic in pictures:
            item = dict(pic) if isinstance(pic, dict) else {"name": "", "source": str(pic)}
            source = item.get("source", "")
            if source.startswith("data:image/png;base64,"):
                try:
                    data = base64.b64decode(source.split(",", 1)[1])
                except ValueError:
                    data = b""
                if data:
                    digest = hashlib.sha256(data).hexdigest()
                    if blob_list is not None:
                        blob_list.append((digest, data))
                    else:
                        sessions.save_blob(digest, data)
                    item["source"] = "blob:" + digest
            stored.append(item)
        message["pictures"] = stored

    @staticmethod
    def _rehydrate_pictures(sessions, message):
        import base64
        for image in message.get("replyImages") or []:
            digest = image.get("blob", "") if isinstance(image, dict) else ""
            if digest:
                data = sessions.load_blob(digest)
                if data:
                    image["data"] = base64.b64encode(data).decode()
        pictures = message.get("pictures")
        if not pictures:
            return
        for pic in pictures:
            source = pic.get("source", "") if isinstance(pic, dict) else ""
            if source.startswith("blob:"):
                data = sessions.load_blob(source[5:])
                if data:
                    pic["source"] = "data:image/png;base64," + base64.b64encode(data).decode()

    @Slot(str, int, "QVariantList")
    def saveMessages(self, chat_id, position, messages):
        """Append-or-replace message rows in one transaction. Also upserts the
        chat's own updated timestamp when metadata is passed along separately."""
        sessions = getattr(self, "_sessions", None)
        if sessions is None:
            return
        rows = []
        blob_list = []
        for message in messages:
            row = self._persistable(dict(message))
            self._extract_pictures(sessions, row, blob_list)
            rows.append(row)
        sessions.save_bundle(chat_id, position, rows, blobs=blob_list)

    @Slot(str)
    def deleteChatRecord(self, chat_id):
        sessions = getattr(self, "_sessions", None)
        if sessions is not None:
            sessions.delete_chat(chat_id)

    @Slot()
    def deleteAllChats(self):
        sessions = getattr(self, "_sessions", None)
        if sessions is not None:
            sessions.delete_all()
        try:
            from desktop import sessionfiles
            import shutil
            root = sessionfiles.root_dir()
            if root.is_dir():
                shutil.rmtree(str(root), ignore_errors=True)
        except OSError:
            pass

    @Slot(str, str, result=str)
    def exportChat(self, chat_id, path):
        """Write one chat as Markdown or JSON, chosen by the file extension.
        JSON carries model/timings/invocations for model comparison; local
        paths never leave the machine."""
        sessions = getattr(self, "_sessions", None)
        if sessions is None:
            return "Saved chats are unavailable."
        messages = [m for m in sessions.load_messages(chat_id) if not m.get("hidden")]
        meta = {}
        for row in sessions.list_chats():
            if row["id"] == chat_id:
                meta = row
                break
        try:
            if path.lower().endswith(".json"):
                out = {"title": meta.get("title", ""), "mode": meta.get("mode", "normal"),
                       "created": meta.get("created", 0), "exported": "grove", "messages": []}
                for message in messages:
                    entry = {"role": "user" if message.get("mine") else "assistant",
                             "body": message.get("body", "") or message.get("caption", "")}
                    usage = message.get("usage") or {}
                    for key in ("model", "provider", "elapsedMs", "ttftMs"):
                        if usage.get(key) is not None:
                            entry[key] = usage[key]
                    for key in ("eval_count", "completion_tokens", "output_tokens"):
                        if usage.get(key) is not None:
                            entry["outputTokens"] = usage[key]
                            break
                    if message.get("error"):
                        entry["error"] = message["error"]
                    if message.get("invocations"):
                        entry["invocations"] = [
                            {k: v for k, v in inv.items() if k in ("label", "summary", "error", "ms", "detail", "thinking", "usage")}
                            for inv in message["invocations"]]
                    if message.get("thinking"):
                        entry["thinking"] = message["thinking"]
                    out["messages"].append(entry)
                text = json.dumps(out, ensure_ascii=False, indent=2)
            else:
                lines = ["# " + (meta.get("title") or "Chat"), ""]
                for message in messages:
                    if message.get("mine"):
                        lines.append("**You:** " + (message.get("body") or message.get("caption") or ""))
                    else:
                        if message.get("error") and not message.get("body"):
                            lines.append("**Grove:** _(error: " + str(message["error"]) + ")_")
                        else:
                            lines.append("**Grove:** " + (message.get("body") or ""))
                        usage = message.get("usage") or {}
                        for image in message.get("replyImages") or []:
                            title = str(image.get("title", ""))[:120] or "Picture"
                            source = str(image.get("source", ""))
                            if source.startswith(("http://", "https://")):
                                lines.append("_Picture: [%s](%s)_" % (title, source))
                            else:
                                lines.append("_Picture: %s_" % title)
                        if usage.get("model"):
                            bits = [str(usage["model"])]
                            if usage.get("elapsedMs"):
                                bits.append("%.1f s" % (usage["elapsedMs"] / 1000))
                            lines.append("")
                            lines.append("_" + " · ".join(bits) + "_")
                    lines.append("")
                text = "\n".join(lines)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
            return ""
        except OSError as error:
            return str(error)
