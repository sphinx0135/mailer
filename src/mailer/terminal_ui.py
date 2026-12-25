from __future__ import annotations

from queue import Queue
from typing import Callable, Optional

from rich.text import Text
from textual import events

from .core.secrets import redact_error_text
from textual.app import App, ComposeResult
from textual.containers import Horizontal
from textual.widgets import Input, RichLog, Static


InputFn = Callable[[str], str]
OutputFn = Callable[..., None]
PasswordFn = Callable[[str], str]
StatusRefreshFn = Callable[[], None]
ColorChangeFn = Callable[[str], str]
ChatSession = Callable[[InputFn, OutputFn, PasswordFn, StatusRefreshFn, ColorChangeFn], int]

_CANCEL_INPUT = object()
_PALETTES = {
    "navy blue": {
        "base": "#071A2F",
        "surface": "#102B4C",
        "text": "#D9E5F2",
        "muted": "#8EA6C2",
        "accent": "#5EA8FF",
        "confirm": "#E9B565",
        "border": "#294866",
    },
    "black": {
        "base": "#101114",
        "surface": "#202329",
        "text": "#E6E7EA",
        "muted": "#A1A5AE",
        "accent": "#FFFFFF",
        "confirm": "#E9B565",
        "border": "#41454D",
    },
    "royal blue": {
        "base": "#081B3A",
        "surface": "#12366A",
        "text": "#E0E9FA",
        "muted": "#9FB5D8",
        "accent": "#72A7FF",
        "confirm": "#F1C36D",
        "border": "#31558B",
    },
    "teal": {
        "base": "#082A2D",
        "surface": "#104448",
        "text": "#D5ECE9",
        "muted": "#91BDB8",
        "accent": "#55D6C2",
        "confirm": "#F0C36A",
        "border": "#286568",
    },
    "forest green": {
        "base": "#10251D",
        "surface": "#1C3B2F",
        "text": "#DDEBE2",
        "muted": "#A1B8A8",
        "accent": "#75D69A",
        "confirm": "#EBC16B",
        "border": "#365B48",
    },
    "purple": {
        "base": "#20162E",
        "surface": "#352448",
        "text": "#E9E0F3",
        "muted": "#B8A8CC",
        "accent": "#C59BFF",
        "confirm": "#F0C16C",
        "border": "#584270",
    },
    "amber": {
        "base": "#211B13",
        "surface": "#3A2E1E",
        "text": "#F1E8D8",
        "muted": "#C6B392",
        "accent": "#F1B84B",
        "confirm": "#80D0B0",
        "border": "#665033",
    },
}


class _InputRequest:
    def __init__(self, prompt: str, *, secret: bool):
        self.prompt = prompt
        self.secret = secret
        self.answer: Queue[object] = Queue(maxsize=1)


StopFn = Callable[[], None]


class MailerTuiApp(App[int]):
    CSS = """
    Screen {
        background: $base;
        color: $text;
    }

    #topbar {
        height: 3;
        padding: 0 2;
        background: $surface;
        border-bottom: solid $accent;
    }

    #brand {
        width: 18;
        color: $accent;
        text-style: bold;
        content-align: left middle;
    }

    #workspace {
        width: 1fr;
        color: $muted;
        content-align: left middle;
    }

    #transcript {
        height: 1fr;
        padding: 1 2;
        border: none;
        background: $base;
        scrollbar-color: $accent $surface;
    }

    #prompt-guide {
        height: auto;
        min-height: 2;
        max-height: 3;
        padding: 0 2;
        overflow-y: auto;
        color: $text;
        background: $surface;
    }

    #composer-row {
        height: 5;
        padding: 0 1;
        background: $surface;
        border-top: solid $accent;
    }

    #prompt-label {
        width: 18;
        padding: 1 1 0 1;
        color: $accent;
        content-align: left middle;
    }

    #composer {
        width: 1fr;
        height: 3;
        padding: 0 1;
        border: none;
        background: $surface;
        color: $text;
    }

    #composer:focus {
        border-bottom: tall $accent;
    }

    #command-hints {
        height: auto;
        min-height: 1;
        max-height: 2;
        padding: 0 2;
        color: $muted;
        background: $surface;
    }

    #status-row {
        height: 2;
        padding: 0 2;
        background: $surface;
        border-top: solid $border;
    }

    #status {
        width: 1fr;
        color: $muted;
        content-align: left middle;
    }

    #safety {
        width: auto;
        color: $confirm;
        content-align: right middle;
    }

    #workspace.narrow,
    #workspace.short {
        display: none;
    }

    #composer-row.narrow {
        layout: vertical;
        height: 6;
    }

    #prompt-label.narrow {
        width: 1fr;
        height: 1;
        padding: 0 1;
    }

    #composer.narrow {
        width: 1fr;
        height: 3;
    }

    #prompt-guide.narrow {
        max-height: 2;
    }

    #command-hints.narrow {
        max-height: 2;
        padding: 0 1;
    }

    #status-row.narrow {
        layout: vertical;
        height: 4;
        padding: 0 1;
    }

    #status.narrow,
    #safety.narrow {
        width: 1fr;
        content-align: left middle;
    }

    #topbar.short {
        height: 2;
        padding: 0 1;
    }

    #prompt-guide.short {
        max-height: 2;
        padding: 0 1;
    }

    #composer-row.short {
        height: 3;
    }

    #prompt-label.short {
        width: 10;
        height: 1;
        padding: 0 1;
    }

    #composer.short {
        height: 1;
    }

    #command-hints.short {
        height: 1;
        max-height: 1;
        padding: 0 1;
    }

    #status-row.short {
        height: 1;
        padding: 0 1;
    }

    #safety.short {
        display: none;
    }
    """

    BINDINGS = [("ctrl+c", "interrupt", "Interrupt")]

    def __init__(
        self,
        session: Optional[ChatSession] = None,
        *,
        status_text: str = "Mail not configured | Model not configured",
        status_provider: Optional[Callable[[], str]] = None,
        stop_fn: Optional[StopFn] = None,
    ):
        self.color_name = "navy blue"
        super().__init__()
        self.session = session
        self.status_text = status_text
        self.status_provider = status_provider
        self.stop_fn = stop_fn
        self.transcript_entries: list[str] = []
        self._active_request: Optional[_InputRequest] = None
        self._stop_requested = False
        self._stop_notice_shown = False
        self._ui_mounted = False
        self._selected_llm_provider: Optional[str] = None

    def get_css_variables(self) -> dict[str, str]:
        variables = super().get_css_variables()
        variables.update(_PALETTES[self.color_name])
        return variables

    def _change_color(self, name: str) -> str:
        normalized = " ".join(name.strip().lower().replace("-", " ").replace("_", " ").split())
        if not normalized:
            return f"Current color: {self.color_name}. Available: {', '.join(_PALETTES)}."
        if normalized not in _PALETTES:
            return f"Unknown color {name!r}. Choose: {', '.join(_PALETTES)}."
        self.color_name = normalized
        self.refresh_css(animate=False)
        return f"Color changed to {normalized}."

    def _set_color_from_session(self, name: str) -> str:
        return self.call_from_thread(self._change_color, name)

    def compose(self) -> ComposeResult:
        with Horizontal(id="topbar"):
            yield Static("mailer / inbox", id="brand")
            yield Static("Triage workspace", id="workspace")
        yield RichLog(id="transcript", wrap=True, markup=False, auto_scroll=True)
        yield Static("Type a request, or choose a slash command below.", id="prompt-guide")
        with Horizontal(id="composer-row"):
            yield Static("you", id="prompt-label")
            yield Input(placeholder="Type a message or /command", id="composer")
        yield Static("Ctrl+C interrupt   /help   /connect   /login   /color   /classify   /review   /exit", id="command-hints")
        with Horizontal(id="status-row"):
            yield Static(self.status_text, id="status")
            yield Static("Mailbox changes only after /apply", id="safety")

    def on_mount(self) -> None:
        self._ui_mounted = True
        self._append_output("Mailer")
        self._append_output("Plan first. Mailbox changes wait for /apply.")
        self._adapt_to_size(self.size.width, self.size.height)
        self.query_one("#composer", Input).focus()
        if self.session is not None:
            self.run_worker(self._drive_session, thread=True, exit_on_error=False, name="mailer-session")

    def on_resize(self, event: events.Resize) -> None:
        if self._ui_mounted:
            self._adapt_to_size(event.size.width, event.size.height)

    def _adapt_to_size(self, width: int, height: int) -> None:
        narrow = width < 72
        short = height < 18
        for selector in (
            "#topbar",
            "#workspace",
            "#prompt-guide",
            "#composer-row",
            "#prompt-label",
            "#composer",
            "#command-hints",
            "#status-row",
            "#status",
            "#safety",
        ):
            widget = self.query_one(selector)
            widget.set_class(narrow, "narrow")
            widget.set_class(short, "short")
        if short and width < 56:
            self.query_one("#command-hints", Static).update(
                "/help for commands | read-only until /apply"
            )
        elif short:
            self.query_one("#command-hints", Static).update(
                "/help /connect /login /color /exit | read-only until /apply"
            )
        else:
            self.query_one("#command-hints", Static).update(
                "Ctrl+C interrupt   /help   /connect   /login   /color   /classify   /review   /exit"
            )

    def _drive_session(self) -> None:
        try:
            result = self.session(
                self._read,
                self._write,
                self._read_secret,
                self._refresh_status,
                self._set_color_from_session,
            )
        except KeyboardInterrupt:
            result = 130
        except Exception as exc:
            self._write(f"Error: {redact_error_text(f'{type(exc).__name__}: {exc}')}")
            result = 1
        self.call_from_thread(self.exit, result)

    def _read(self, prompt: str = "") -> str:
        return self._request_input(prompt, secret=False)

    def _read_secret(self, prompt: str = "") -> str:
        return self._request_input(prompt, secret=True)

    def _request_input(self, prompt: str, *, secret: bool) -> str:
        request = _InputRequest(prompt, secret=secret)
        self.call_from_thread(self._present_prompt, request)
        answer = request.answer.get()
        if answer is _CANCEL_INPUT:
            raise KeyboardInterrupt
        value = str(answer)
        if not secret:
            self.call_from_thread(self._append_user_input, value)
        return value

    def _present_prompt(self, request: _InputRequest) -> None:
        self._active_request = request
        self._stop_requested = False
        is_message = request.prompt.strip() in {"", "mailer>"}
        label = "private" if request.secret else ("you" if is_message else "answer")
        if request.secret:
            guide = f"{request.prompt.strip()} Input stays hidden while you type."
            placeholder = "API key is hidden"
        elif is_message:
            guide = "Type a request, or choose a slash command below."
            placeholder = "Try /help or /color navy blue"
        else:
            guide = request.prompt.strip() or "Enter the requested confirmation below."
            example = self._example_for_prompt(request.prompt)
            placeholder = f"Example: {example}" if example else "Type the requested value and press Enter"
        self.query_one("#prompt-guide", Static).update(guide)
        self.query_one("#prompt-label", Static).update(label)
        composer = self.query_one("#composer", Input)
        composer.password = request.secret
        composer.placeholder = placeholder
        composer.disabled = False
        composer.focus()

    def _example_for_prompt(self, prompt: str) -> Optional[str]:
        normalized = prompt.lower()
        if "base url" in normalized or normalized == "url":
            if self._selected_llm_provider == "ollama_external":
                return "http://localhost:11434/v1"
            return "https://api.example.com/v1"
        examples = (
            (("provider",), "openai_compatible"),
            (("api key",), None),
            (("model number", "choose a model", "model:"), "1"),
            (("gmail account", "account name"), "personal"),
            (("credentials json", "credentials.json"), "~/Downloads/credentials.json"),
            (("oauth token", "token file"), "~/.local/state/mailer/gmail-token.json"),
            (("type apply", "rewrite"), "APPLY"),
            (("type delete", "permanently empty"), "DELETE"),
        )
        for markers, example in examples:
            if any(marker in normalized for marker in markers):
                return example
        return None

    def _handle_input_submitted(self, event: Input.Submitted) -> None:
        request = self._active_request
        if request is None:
            return
        self._active_request = None
        self.query_one("#composer", Input).value = ""
        self.query_one("#composer", Input).disabled = True
        self.query_one("#prompt-label", Static).update("working")
        self.query_one("#prompt-guide", Static).update("Working...")
        request.answer.put(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "composer":
            self._handle_input_submitted(event)

    def _append_user_input(self, value: str) -> None:
        entry = f"You: {value}"
        self.transcript_entries.append(entry)
        normalized = value.strip().lower()
        if normalized in {"openai_compatible", "ollama_external"}:
            self._selected_llm_provider = normalized
        colors = _PALETTES[self.color_name]
        self.query_one("#transcript", RichLog).write(
            Text.assemble(("You  ", colors["accent"]), (value, colors["text"]))
        )

    def _append_output(self, value: str) -> None:
        self.transcript_entries.append(value)
        self.query_one("#transcript", RichLog).write(
            Text(value, style=_PALETTES[self.color_name]["text"])
        )

    def _write(self, *values: object, sep: str = " ", end: str = "\n", **_kwargs) -> None:
        text = sep.join(str(value) for value in values) + end
        self.call_from_thread(self._append_output, text.rstrip("\n"))

    def _refresh_status(self) -> None:
        if self.status_provider is None:
            return
        status = self.status_provider()
        self.call_from_thread(self._set_status, status)

    def _set_status(self, status: str) -> None:
        self.query_one("#status", Static).update(status)

    def action_interrupt(self) -> None:
        request = self._active_request
        if request is not None:
            self._active_request = None
            request.answer.put(_CANCEL_INPUT)
            return
        if self.session is not None:
            if self.stop_fn is not None:
                if not self._stop_requested:
                    self._stop_requested = True
                    self.stop_fn()
                self._append_output("Stopping after the current batch...")
                return
            self._stop_requested = True
            self._append_output("Waiting for the current operation to finish before exiting.")
            return
        self._stop_requested = True
        self.exit(130)


def run_terminal_chat(
    session: ChatSession,
    *,
    status_text: str,
    status_provider: Optional[Callable[[], str]] = None,
    stop_fn: Optional[StopFn] = None,
) -> int:
    return MailerTuiApp(
        session,
        status_text=status_text,
        status_provider=status_provider,
        stop_fn=stop_fn,
    ).run()
