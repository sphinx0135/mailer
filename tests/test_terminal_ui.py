from __future__ import annotations

import asyncio

from textual.widgets import Input, RichLog, Static

from mailer.terminal_ui import MailerTuiApp


def test_full_screen_ui_renders_transcript_composer_and_status():
    async def check_layout():
        app = MailerTuiApp(status_text="Gmail not connected | Model not selected")
        async with app.run_test() as pilot:
            await pilot.pause()
            assert isinstance(app.query_one("#transcript"), RichLog)
            assert isinstance(app.query_one("#composer"), Input)
            assert isinstance(app.query_one("#status"), Static)
            assert "Gmail not connected" in str(app.query_one("#status").content)

    asyncio.run(check_layout())


def test_full_screen_ui_routes_input_and_does_not_echo_api_keys():
    received = []

    def session(input_fn, _output_fn, password_fn, _refresh_status, _set_color):
        received.append(input_fn("mailer> "))
        received.append(password_fn("API key: "))
        return 0

    async def interact():
        app = MailerTuiApp(session=session)
        async with app.run_test() as pilot:
            await pilot.pause()
            composer = app.query_one("#composer", Input)
            composer.value = "/connect"
            await pilot.press("enter")
            await pilot.pause()

            assert composer.password is True
            guide = str(app.query_one("#prompt-guide", Static).content)
            assert "API key:" in guide
            assert "hidden while you type" in guide
            composer.value = "private-api-key"
            await pilot.press("enter")
            await pilot.pause()

            assert received == ["/connect", "private-api-key"]
            assert "private-api-key" not in app.transcript_entries

    asyncio.run(interact())


def test_setup_question_is_shown_as_an_instruction_above_the_composer():
    answers = []
    question = "Choose a provider: enter openai_compatible or ollama_external."

    def session(input_fn, output_fn, _password_fn, _refresh_status, _set_color):
        command = input_fn("mailer> ")
        output_fn(f"Starting setup for {command}.")
        answers.append(input_fn(question))
        return 0

    async def interact():
        app = MailerTuiApp(session=session)
        async with app.run_test() as pilot:
            await pilot.pause()
            composer = app.query_one("#composer", Input)
            composer.value = "/connect"
            await pilot.press("enter")
            await pilot.pause()

            guide_widgets = app.query("#prompt-guide")
            guide_text = str(guide_widgets.first().content) if guide_widgets else ""
            placeholder = composer.placeholder
            composer.value = "ollama_external"
            await pilot.press("enter")
            await pilot.pause()

            assert guide_text == question
            assert placeholder == "Example: openai_compatible"
            assert answers == ["ollama_external"]

    asyncio.run(interact())


def test_input_field_shows_a_relevant_example_for_provider_questions():
    def session(input_fn, _output_fn, _password_fn, _refresh_status, _set_color):
        input_fn("Provider: enter openai_compatible or ollama_external:")
        return 0

    async def interact():
        app = MailerTuiApp(session=session)
        async with app.run_test() as pilot:
            await pilot.pause()
            composer = app.query_one("#composer", Input)
            assert composer.placeholder == "Example: openai_compatible"
            await pilot.press("ctrl+c")

    asyncio.run(interact())


def test_ollama_selection_changes_the_url_example():
    def session(input_fn, _output_fn, _password_fn, _refresh_status, _set_color):
        input_fn("Provider: enter openai_compatible or ollama_external:")
        input_fn("Base URL:")
        return 0

    async def interact():
        app = MailerTuiApp(session=session)
        async with app.run_test() as pilot:
            await pilot.pause()
            composer = app.query_one("#composer", Input)
            assert composer.placeholder == "Example: openai_compatible"
            composer.value = "ollama_external"
            await pilot.press("enter")
            await pilot.pause()

            assert composer.placeholder == "Example: http://localhost:11434/v1"
            await pilot.press("ctrl+c")

    asyncio.run(interact())


def test_ctrl_c_during_running_operation_requests_stop_without_exiting():
    import threading

    stop_calls: list[int] = []
    operation_done = threading.Event()

    def session(input_fn, output_fn, _password_fn, _refresh_status, _set_color):
        output_fn("Working on /classify")
        operation_done.wait(timeout=5)
        output_fn("Interrupted. Resume with: mailer classify --run-id run-1")
        input_fn("mailer> ")
        return 0

    async def interact():
        app = MailerTuiApp(session=session, stop_fn=lambda: stop_calls.append(1))
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("ctrl+c")
            await pilot.pause()
            assert stop_calls == [1]
            assert app.transcript_entries.count("Stopping after the current batch...") == 1
            assert app.is_running

            await pilot.press("ctrl+c")
            await pilot.pause()
            assert stop_calls == [1]
            assert app.transcript_entries.count("Stopping after the current batch...") == 2
            assert app.is_running

            operation_done.set()
            await pilot.pause()
            assert "Interrupted. Resume with: mailer classify --run-id run-1" in app.transcript_entries
            assert app.is_running
            await pilot.press("ctrl+c")
            await pilot.pause()

    asyncio.run(interact())


def test_ctrl_c_at_input_prompt_still_cancels_prompt():
    import threading

    cancelled = threading.Event()

    def session(input_fn, _output_fn, _password_fn, _refresh_status, _set_color):
        try:
            input_fn("mailer> ")
        except KeyboardInterrupt:
            cancelled.set()
            raise
        return 0

    async def interact():
        app = MailerTuiApp(session=session, stop_fn=lambda: None)
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("ctrl+c")
            await pilot.pause()
            assert cancelled.is_set()
            assert app.return_value == 130

    asyncio.run(interact())


def test_color_command_updates_the_terminal_palette():
    def session(input_fn, output_fn, _password_fn, _refresh_status, set_color):
        from mailer.core.chat import parse_chat_input

        command = parse_chat_input(input_fn("mailer> "))
        output_fn(set_color(command.arg))
        return 0

    async def interact():
        app = MailerTuiApp(session=session)
        async with app.run_test() as pilot:
            await pilot.pause()
            composer = app.query_one("#composer", Input)
            composer.value = "/color black"
            await pilot.press("enter")
            await pilot.pause()

            assert app.color_name == "black"
            assert app.get_css_variables()["base"] == "#101114"
            assert "Color changed to black." in app.transcript_entries

    asyncio.run(interact())


def test_unknown_color_keeps_the_current_palette():
    async def interact():
        app = MailerTuiApp()
        async with app.run_test() as pilot:
            await pilot.pause()
            result = app._change_color("ultraviolet")
            assert result.startswith("Unknown color")
            assert app.color_name == "navy blue"

    asyncio.run(interact())


def test_layout_reflows_for_narrow_terminal_sizes():
    async def resize():
        app = MailerTuiApp()
        async with app.run_test(size=(100, 28)) as pilot:
            await pilot.pause()
            await pilot.resize_terminal(48, 14)
            await pilot.pause()
            assert app.query_one("#composer-row").has_class("narrow")
            assert app.query_one("#status-row").has_class("narrow")
            assert app.query_one("#composer", Input).region.width > 0
            assert app.query_one("#status-row").region.bottom <= 14

            await pilot.resize_terminal(100, 14)
            await pilot.pause()
            assert app.query_one("#composer-row").has_class("short")
            assert app.query_one("#status-row").region.bottom <= 14

            await pilot.resize_terminal(100, 28)
            await pilot.pause()
            assert not app.query_one("#composer-row").has_class("short")
            assert not app.query_one("#composer-row").has_class("narrow")

    asyncio.run(resize())
