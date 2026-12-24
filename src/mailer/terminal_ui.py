from __future__ import annotations

from queue import Queue
from typing import Callable, Optional

from rich.text import Text
from textual import events
from textual.app import App, ComposeResult
from textual.containers import Horizontal
from textual.widgets import Input, RichLog, Static


InputFn = Callable[[str], str]
OutputFn = Callable[..., None]
PasswordFn = Callable[[str], str]
StatusRefreshFn = Callable[[], None]
ChatSession = Callable[[InputFn, OutputFn, PasswordFn, StatusRefreshFn], int]

_CANCEL_INPUT = object()


class _InputRequest:
    def __init__(self, prompt: str, *, secret: bool):
        self.prompt = prompt
        self.secret = secret
        self.answer: Queue[object] = Queue(maxsize=1)


class MailerTuiApp(App[int]):
    CSS = """
    Screen {
        background: #071A2F;
        color: #D9E5F2;
    }

    #topbar {
        height: 3;
        padding: 0 2;
        background: #102B4C;
        border-bottom: solid #5EA8FF;
    }

    #brand {
        width: 18;
        color: #5EA8FF;
        text-style: bold;
        content-align: left middle;
    }

    #workspace {
        width: 1fr;
        color: #8EA6C2;
        content-align: left middle;
    }

    #transcript {
        height: 1fr;
        padding: 1 2;
        border: none;
        background: #071A2F;
        scrollbar-color: #5EA8FF #102B4C;
    }

    #prompt-guide {
        height: auto;
        min-height: 2;
        max-height: 3;
        padding: 0 2;
        overflow-y: auto;
        color: #D9E5F2;
        background: #102B4C;
    }

    #composer-row {
        height: 5;
        padding: 0 1;
        background: #102B4C;
        border-top: solid #5EA8FF;
    }

    #prompt-label {
        width: 18;
        padding: 1 1 0 1;
        color: #5EA8FF;
        content-align: left middle;
    }

    #composer {
        width: 1fr;
        height: 3;
        padding: 0 1;
        border: none;
        background: #102B4C;
        color: #D9E5F2;
    }

    #composer:focus {
        border-bottom: tall #5EA8FF;
    }

    #command-hints {
        height: auto;
        min-height: 1;
        max-height: 2;
        padding: 0 2;
        color: #8EA6C2;
        background: #102B4C;
    }

    #status-row {
        height: 2;
        padding: 0 2;
        background: #102B4C;
        border-top: solid #294866;
    }

    #status {
        width: 1fr;
        color: #8EA6C2;
        content-align: left middle;
    }

    #safety {
        width: auto;
        color: #E9B565;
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
    ):
        super().__init__()
        self.session = session
        self.status_text = status_text
        self.status_provider = status_provider
        self.transcript_entries: list[str] = []
        self._active_request: Optional[_InputRequest] = None
        self._stop_requested = False
        self._ui_mounted = False

    def compose(self) -> ComposeResult:
        with Horizontal(id="topbar"):
            yield Static("mailer / inbox", id="brand")
            yield Static("Triage workspace", id="workspace")
        yield RichLog(id="transcript", wrap=True, markup=False, auto_scroll=True)
        yield Static("Type a request, or choose a slash command below.", id="prompt-guide")
        with Horizontal(id="composer-row"):
            yield Static("you", id="prompt-label")
            yield Input(placeholder="Type a message or /command", id="composer")
        yield Static("Ctrl+C interrupt   /help   /connect   /login   /classify   /review   /exit", id="command-hints")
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
                "Read-only until /apply | /help"
            )
        elif short:
            self.query_one("#command-hints", Static).update(
                "Read-only until /apply | /help /connect /login /exit"
            )
        else:
            self.query_one("#command-hints", Static).update(
                "Ctrl+C interrupt   /help   /connect   /login   /classify   /review   /exit"
            )

    def _drive_session(self) -> None:
        try:
            result = self.session(self._read, self._write, self._read_secret, self._refresh_status)
        except KeyboardInterrupt:
            result = 130
        except Exception as exc:
            self._write(f"Error: {type(exc).__name__}: {exc}")
            result = 1
        self.call_from_thread(self.exit, result)

    def _read(self, prompt: str = "") -> str:
        return self._request_input(prompt, secret=False)

    def _read_secret(self, prompt: str = "") -> str:
        return self._request_input(prompt, secret=True)

    def _request_input(self, prompt: str, *, secret: bool) -> str:
        if self._stop_requested:
            raise KeyboardInterrupt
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
        is_message = request.prompt.strip() in {"", "mailer>"}
        label = "private" if request.secret else ("you" if is_message else "answer")
        if request.secret:
            guide = f"{request.prompt.strip()} Input stays hidden while you type."
            placeholder = "API key is hidden"
        elif is_message:
            guide = "Type a request, or choose a slash command below."
            placeholder = "Type a message or /command"
        else:
            guide = request.prompt.strip() or "Enter the requested confirmation below."
            placeholder = "Type the requested value and press Enter"
        self.query_one("#prompt-guide", Static).update(guide)
        self.query_one("#prompt-label", Static).update(label)
        composer = self.query_one("#composer", Input)
        composer.password = request.secret
        composer.placeholder = placeholder
        composer.disabled = False
        composer.focus()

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
        self.query_one("#transcript", RichLog).write(
            Text.assemble(("You  ", "#5EA8FF"), (value, "#D9E5F2"))
        )

    def _append_output(self, value: str) -> None:
        self.transcript_entries.append(value)
        self.query_one("#transcript", RichLog).write(Text(value, style="#D9E5F2"))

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
        self._stop_requested = True
        request = self._active_request
        if request is not None:
            self._active_request = None
            request.answer.put(_CANCEL_INPUT)
        elif self.session is not None:
            self._append_output("Waiting for the current operation to finish before exiting.")
        elif self.session is None:
            self.exit(130)


def run_terminal_chat(
    session: ChatSession,
    *,
    status_text: str,
    status_provider: Optional[Callable[[], str]] = None,
) -> int:
    return MailerTuiApp(
        session,
        status_text=status_text,
        status_provider=status_provider,
    ).run()
