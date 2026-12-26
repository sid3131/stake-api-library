"""GUI for sending requests."""

from __future__ import annotations

import inspect
import json
import queue
import sys
import threading
import tkinter as tk
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import config
from .client import MAX_PAGE, Rest, Stake, is_mutation
from .codegen import snake
from .transport import ChallengeRequired

SHOWN = 400_000
KINDS = ("All", "Query", "Mutation", "Subscription", "Casino", "REST", "Custom")


@dataclass
class Field:
    name: str
    type: str
    required: bool = False
    value: str = ""
    multiline: bool = False


@dataclass
class Entry:
    kind: str
    name: str
    fields: list[Field] = field(default_factory=list)
    key: str = ""

    @property
    def pages(self) -> bool:
        return self.kind == "Query" and {"offset", "limit"} <= {f.name for f in self.fields}


def catalogue() -> list[Entry]:
    routes = json.loads(files(__package__).joinpath("routes.json").read_text("utf8"))
    out = [
        Entry("Custom", "graphql", [Field("query", "String", True, "query { user { id name } }", True), Field("variables", "JSON", multiline=True)]),
        Entry("Custom", "request", [Field("method", "String", True, "GET"), Field("path", "String", True, "/_api/"), Field("body", "JSON", multiline=True)]),
    ]
    for key, op in routes["operations"].items():
        fields = []
        for name, t in op["variables"].items():
            start = {"offset": "0", "limit": str(MAX_PAGE)}.get(name, "") if op["type"] == "query" else ""
            fields.append(Field(name, t.rstrip("?"), t.endswith("!"), start))
        fields.sort(key=lambda f: not f.required)
        out.append(Entry(op["type"].capitalize(), key.split(".")[1], fields, key))
    out.append(Entry("Casino", "active_bet", [Field("game", "String", True)], "active-bet"))
    out += [Entry("Casino", snake(r), [Field("body", "JSON", True, "{}", True)], r) for r in routes["casino"]]
    for name, fn in inspect.getmembers(Rest, inspect.isfunction):
        if name.startswith("_"):
            continue
        fields = []
        for p in list(inspect.signature(fn).parameters.values())[1:]:
            note = str(p.annotation)
            t = "Boolean" if note == "bool" else "String" if note.startswith("str") else "JSON"
            fields.append(Field(p.name, t, p.default is p.empty and p.kind is not p.VAR_KEYWORD))
        out.append(Entry("REST", name, fields))
    return out


def convert(t: str, text: str):
    t = t.rstrip("!")
    if t == "Int":
        return int(text)
    if t == "Float":
        return float(text)
    if t == "Boolean":
        return {"true": True, "false": False}[text.lower()]
    if t.startswith("["):
        if text.startswith("["):
            return json.loads(text)
        return [convert(t[1:-1], part.strip()) for part in text.split(",") if part.strip()]
    if t.endswith("Input") or "JSON" in t:
        return json.loads(text)
    return text


def read_values(entry: Entry, texts: dict[str, str]) -> dict:
    out = {}
    for f in entry.fields:
        text = texts[f.name].strip()
        if not text:
            if f.required:
                raise ValueError(f"{f.name} is required")
            continue
        try:
            out[f.name] = convert(f.type, text)
        except json.JSONDecodeError as e:
            raise ValueError(f"{f.name} is not valid JSON: {e}") from None
        except (ValueError, KeyError):
            raise ValueError(f"{f.name} must be {f.type.rstrip('!')}, not {text!r}") from None
        if _needs_object(entry, f) and not isinstance(out[f.name], dict):
            raise ValueError(f"{f.name} must be a JSON object")
    return out


def _needs_object(entry: Entry, f: Field) -> bool:
    return (entry.kind, f.name) in {("Casino", "body"), ("Custom", "variables"), ("REST", "params"), ("REST", "attributes")}


def changes_account(entry: Entry, values: dict) -> bool:
    if entry.kind == "Custom":
        return is_mutation(values["query"]) if entry.name == "graphql" else values["method"].upper() != "GET"
    return entry.kind == "Mutation" or (entry.kind == "Casino" and entry.name != "active_bet" and "getstate" not in entry.key.lower())


def send(client: Stake, entry: Entry, values: dict, every_page: bool = False):
    if entry.kind == "Custom":
        if entry.name == "graphql":
            return client.graphql(values["query"], **values.get("variables", {}))
        text = client.request(values["method"], values["path"], values.get("body"))
        try:
            return json.loads(text)
        except ValueError:
            return text
    if entry.kind == "Casino":
        return client._casino(f"active-bet/{values['game']}", {}) if entry.name == "active_bet" else client._casino(entry.key, values["body"])
    if entry.kind == "REST":
        values = dict(values)
        return getattr(client.rest, entry.name)(**values.pop("params", {}), **values)
    if every_page:
        values = {k: v for k, v in values.items() if k not in ("offset", "limit")}
        call = lambda **v: client._operation(entry.key, v)
        return list(client.paginate(call, **values))
    return client._operation(entry.key, values)


def as_python(entry: Entry, values: dict, every_page: bool = False) -> str:
    args = ", ".join(f"{k}={v!r}" for k, v in values.items() if not (every_page and k in ("offset", "limit")))
    make = "Stake(allow_mutations=True)" if changes_account(entry, values) or entry.kind == "Casino" else "Stake()"
    if entry.kind == "Custom" and entry.name == "graphql":
        call = f"s.graphql({values['query']!r}, **{values.get('variables', {})!r})"
    elif entry.kind == "Custom":
        call = f"s.request({values['method']!r}, {values['path']!r}, {values.get('body')!r})"
    elif entry.kind == "Casino" and entry.name != "active_bet":
        call = f"s.casino.{entry.name}(**{values['body']!r})"
    elif entry.kind == "REST" and "params" in values:
        rest = "".join(f"{k}={v!r}, " for k, v in values.items() if k != "params")
        call = f"s.rest.{entry.name}({rest}**{values['params']!r})"
    else:
        space = {"Query": "query", "Mutation": "mutation", "Subscription": "subscribe", "Casino": "casino", "REST": "rest"}[entry.kind]
        call = f"s.{space}.{entry.name}({args})"
        if every_page:
            call = f"list(s.paginate(s.query.{entry.name}{', ' + args if args else ''}))"
    body = f"for event in {call}:\n    print(event)" if entry.kind == "Subscription" else f"print({call})"
    return f"from stake_api import Stake\n\ns = {make}\n{body}\n"


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Stake API")
        self.geometry("1180x760")
        self.minsize(860, 520)
        self.entries = catalogue()
        self.entry: Entry | None = None
        self.reply = None
        self.stop: threading.Event | None = None
        self.busy = False
        self._client: Stake | None = None
        self._inbox: queue.Queue = queue.Queue()
        self._build()
        self._filter()
        self.protocol("WM_DELETE_WINDOW", self._quit)
        self._timer = self.after(50, self._drain)
        if not config.load().get("api_key"):
            self.after_idle(self.settings)

    def settings(self) -> None:
        win = tk.Toplevel(self)
        win.title("Settings")
        win.transient(self)
        win.columnconfigure(1, weight=1)
        saved = config.load()
        inputs = {}
        for i, (key, label) in enumerate(zip(config.KEYS, ("API key", "User agent (optional)", "cf_clearance (optional)"))):
            ttk.Label(win, text=label).grid(row=i, column=0, sticky="w", padx=10, pady=5)
            box = ttk.Entry(win, width=60, show="" if key == "user_agent" else "*")
            box.insert(0, saved.get(key, ""))
            box.grid(row=i, column=1, sticky="ew", padx=(0, 10), pady=5)
            inputs[key] = box

        def store() -> None:
            config.save({k: w.get().strip() for k, w in inputs.items()})
            self._client = None
            win.destroy()

        ttk.Button(win, text="Save", command=store).grid(row=len(inputs), column=1, sticky="e", padx=10, pady=(5, 10))
        win.grab_set()
        inputs["api_key"].focus()

    def _build(self) -> None:
        panes = ttk.PanedWindow(self, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=8, pady=(8, 0))

        left = ttk.Frame(panes)
        panes.add(left, weight=1)
        self.search = tk.StringVar()
        self.kind = tk.StringVar(value="All")
        row = ttk.Frame(left)
        row.pack(fill="x", pady=(0, 6))
        ttk.Label(row, text="Search").pack(side="left")
        box = ttk.Entry(row, textvariable=self.search)
        box.pack(side="left", fill="x", expand=True, padx=6)
        box.focus()
        ttk.Combobox(row, textvariable=self.kind, values=KINDS, state="readonly", width=12).pack(side="left")
        self.search.trace_add("write", lambda *_: self._filter())
        self.kind.trace_add("write", lambda *_: self._filter())
        holder = ttk.Frame(left)
        holder.pack(fill="both", expand=True)
        self.list = ttk.Treeview(holder, columns=("kind",), show="tree headings", selectmode="browse")
        self.list.heading("#0", text="Request", anchor="w")
        self.list.heading("kind", text="Type", anchor="w")
        self.list.column("#0", width=270)
        self.list.column("kind", width=90, stretch=False)
        self._scroll(holder, self.list)
        self.list.bind("<<TreeviewSelect>>", self._select)

        right = ttk.Frame(panes, padding=(8, 0, 0, 0))
        panes.add(right, weight=3)
        self.heading = ttk.Label(right, text="No request selected", font=("TkDefaultFont", 13, "bold"))
        self.heading.pack(anchor="w")
        self.note = ttk.Label(right, text="")
        self.note.pack(anchor="w", pady=(0, 6))

        split = ttk.PanedWindow(right, orient="vertical")
        split.pack(fill="both", expand=True)
        top = ttk.Frame(split)
        split.add(top, weight=1)
        buttons = ttk.Frame(top)
        buttons.pack(side="bottom", fill="x", pady=6)
        self.send_button = ttk.Button(buttons, text="Send", command=self.send, state="disabled")
        self.send_button.pack(side="left")
        self.every_page = tk.BooleanVar()
        self.every_page_box = ttk.Checkbutton(buttons, text="All pages", variable=self.every_page)
        ttk.Button(buttons, text="Copy as Python", command=self.copy_python).pack(side="right")
        form = ttk.Frame(top)
        form.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(form, highlightthickness=0, height=190)
        self._scroll(form, self.canvas)
        self.form = ttk.Frame(self.canvas)
        window = self.canvas.create_window(0, 0, anchor="nw", window=self.form)
        self.form.columnconfigure(1, weight=1)
        self.form.bind("<Configure>", lambda _: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(window, width=e.width))
        self.bind_all("<MouseWheel>", self._wheel)
        self.inputs: dict[str, tk.Widget] = {}

        bottom = ttk.Frame(split)
        split.add(bottom, weight=3)
        bar = ttk.Frame(bottom)
        bar.pack(fill="x", pady=(0, 4))
        ttk.Label(bar, text="Reply").pack(side="left")
        ttk.Button(bar, text="Save...", command=self.save).pack(side="right")
        ttk.Button(bar, text="Copy", command=self.copy_reply).pack(side="right", padx=6)
        holder = ttk.Frame(bottom)
        holder.pack(fill="both", expand=True)
        self.output = tk.Text(holder, wrap="none", font="TkFixedFont", state="disabled", borderwidth=1, relief="solid", height=8)
        self._scroll(holder, self.output, across=True)

        foot = ttk.Frame(self, padding=(8, 5))
        foot.pack(fill="x")
        self.status = ttk.Label(foot, text=f"{len(self.entries)} requests")
        self.status.pack(side="left")
        ttk.Button(foot, text="Settings", command=self.settings).pack(side="right")
        self.bind("<Control-Return>", lambda _: self.send())

    @staticmethod
    def _scroll(parent: ttk.Frame, widget, across: bool = False) -> None:
        parent.rowconfigure(0, weight=1)
        parent.columnconfigure(0, weight=1)
        widget.grid(row=0, column=0, sticky="nsew")
        y = ttk.Scrollbar(parent, command=widget.yview)
        y.grid(row=0, column=1, sticky="ns")
        widget.configure(yscrollcommand=y.set)
        if across:
            x = ttk.Scrollbar(parent, orient="horizontal", command=widget.xview)
            x.grid(row=1, column=0, sticky="ew")
            widget.configure(xscrollcommand=x.set)

    def _wheel(self, event) -> None:
        inside = str(event.widget).startswith(str(self.canvas)) and not isinstance(event.widget, tk.Text)
        if inside and self.form.winfo_height() > self.canvas.winfo_height():
            self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

    def _filter(self) -> None:
        words = self.search.get().lower().replace("_", " ").split()
        self.list.delete(*self.list.get_children())
        for i, e in enumerate(self.entries):
            name = f"{e.name} {e.key}".lower().replace("_", " ")
            if self.kind.get() in ("All", e.kind) and all(w in name for w in words):
                self.list.insert("", "end", iid=str(i), text=e.name, values=(e.kind,))

    def _select(self, _=None) -> None:
        if not (chosen := self.list.selection()):
            return
        entry = self.entries[int(chosen[0])]
        if entry is self.entry:
            return
        self.entry = entry
        self.heading["text"] = entry.name
        notes = {
            "Mutation": "Changes your account",
            "Casino": "Bets use real money",
        }
        self.note["text"] = notes.get(entry.kind, "" if entry.fields else "No arguments")
        for w in self.form.winfo_children():
            w.destroy()
        self.inputs = {}
        for i, f in enumerate(entry.fields):
            ttk.Label(self.form, text=f.name + (" *" if f.required else "")).grid(row=i, column=0, sticky="nw", pady=3)
            if f.multiline:
                w = tk.Text(self.form, height=5, font="TkFixedFont", undo=True)
                w.insert("1.0", f.value)
            elif f.type.rstrip("!") == "Boolean":
                w = ttk.Combobox(self.form, values=("", "true", "false"), state="readonly")
            else:
                w = ttk.Entry(self.form)
                w.insert(0, f.value)
            w.grid(row=i, column=1, sticky="ew", padx=8, pady=3)
            ttk.Label(self.form, text=f.type.rstrip("!"), foreground="gray40").grid(row=i, column=2, sticky="w", padx=(0, 8))
            self.inputs[f.name] = w
        self.canvas.yview_moveto(0)
        self.every_page.set(False)
        if entry.pages:
            self.every_page_box.pack(side="left", padx=10)
        else:
            self.every_page_box.pack_forget()
        self._refresh_button()

    def values(self) -> dict:
        texts = {n: w.get("1.0", "end") if isinstance(w, tk.Text) else w.get() for n, w in self.inputs.items()}
        return read_values(self.entry, texts)

    def _checked_values(self) -> dict | None:
        if not self.entry:
            return None
        try:
            return self.values()
        except ValueError as e:
            messagebox.showerror("Check the form", str(e), parent=self)
            return None

    def send(self) -> None:
        if self.stop:
            self.stop.set()
            return
        if self.busy or (values := self._checked_values()) is None:
            return
        entry = self.entry
        change = changes_account(entry, values)
        if change:
            shown = json.dumps(values, indent=2, ensure_ascii=False)[:1500]
            ask = f"Send {entry.name}?\n\n{shown}"
            if not messagebox.askokcancel("Confirm", ask, icon="warning", default="cancel", parent=self):
                return
        self._show(None)
        self.busy = True
        self.status["text"] = f"Sending {entry.name}..."
        if entry.kind == "Subscription":
            self.stop = threading.Event()
            job, args = self._listen, (entry, values, self.stop)
        else:
            job, args = self._run, (entry, values, self.every_page.get(), change)
        threading.Thread(target=job, args=args, daemon=True).start()
        self._refresh_button()

    def _run(self, entry: Entry, values: dict, every_page: bool, change: bool) -> None:
        try:
            if self._client is None:
                self._client = Stake()
            self._client.allow_mutations = change or entry.kind == "Casino"
            try:
                self._inbox.put(("reply", entry, send(self._client, entry, values, every_page)))
            finally:
                self._client.allow_mutations = False
        except Exception as e:
            self._inbox.put(("error", entry, e))

    def _listen(self, entry: Entry, values: dict, stop: threading.Event) -> None:
        try:
            for event in Stake()._events(entry.key, values, stop):
                self._inbox.put(("event", entry, event))
            self._inbox.put(("ended", entry, None))
        except Exception as e:
            self._inbox.put(("error", entry, e))

    def _drain(self) -> None:
        for _ in range(100):
            try:
                what, entry, data = self._inbox.get_nowait()
            except queue.Empty:
                break
            if what == "event":
                self.reply = [*(self.reply or [])[-999:], data]
                self._write(json.dumps(data, indent=2, ensure_ascii=False) + "\n", clear=False)
                self.status["text"] = f"{entry.name}: listening, {len(self.reply)} events"
                continue
            self.busy, self.stop = False, None
            self._refresh_button()
            if what == "reply":
                self._show(data)
                size = f"{len(data):,} rows" if isinstance(data, list) else "text" if isinstance(data, str) else "done"
                self.status["text"] = f"{entry.name}: {size}"
            elif what == "ended":
                self.status["text"] = f"{entry.name}: stopped"
            else:
                self._failed(entry, data)
        self._timer = self.after(50, self._drain)

    def _failed(self, entry: Entry, e: Exception) -> None:
        self.status["text"] = f"{entry.name}: failed"
        self._write(f"{type(e).__name__}: {e}")
        if isinstance(e, ChallengeRequired):
            text = "Cloudflare blocked the request. Copy the cf_clearance cookie and user agent from your browser into Settings."
            messagebox.showerror("Blocked", text, parent=self)

    def _refresh_button(self) -> None:
        self.send_button["text"] = "Stop" if self.stop else "Send"
        self.send_button["state"] = "normal" if self.entry and (self.stop or not self.busy) else "disabled"

    def text(self) -> str:
        if self.reply is None or isinstance(self.reply, str):
            return self.reply or ""
        return json.dumps(self.reply, indent=2, ensure_ascii=False)

    def _show(self, reply) -> None:
        self.reply = reply
        text = self.text()
        if len(text) > SHOWN:
            text = text[:SHOWN] + f"\n\n({len(text) - SHOWN:,} more characters in the saved file)"
        self._write(text)

    def _write(self, text: str, clear: bool = True) -> None:
        self.output["state"] = "normal"
        if clear:
            self.output.delete("1.0", "end")
        elif int(self.output.index("end-1c").split(".")[0]) > 20_000:
            self.output.delete("1.0", "5000.0")
        self.output.insert("end", text)
        self.output["state"] = "disabled"
        if not clear:
            self.output.see("end")

    def _copy(self, text: str, what: str) -> None:
        self.clipboard_clear()
        self.clipboard_append(text)
        self.status["text"] = f"Copied {what}"

    def copy_reply(self) -> None:
        if self.reply is not None:
            self._copy(self.text(), "the reply")

    def copy_python(self) -> None:
        if (values := self._checked_values()) is not None:
            self._copy(as_python(self.entry, values, self.every_page.get()), "Python code")

    def save(self) -> None:
        if self.reply is None:
            return
        ext = ".csv" if isinstance(self.reply, str) else ".json"
        name = filedialog.asksaveasfilename(parent=self, defaultextension=ext, initialfile=(self.entry.name if self.entry else "reply") + ext)
        if name:
            Path(name).write_text(self.text(), "utf8", newline="")
            self.status["text"] = f"Saved {name}"

    def _quit(self) -> None:
        self.after_cancel(self._timer)
        if self.stop:
            self.stop.set()
        self.destroy()


def main() -> None:
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    App().mainloop()


if __name__ == "__main__":
    main()
