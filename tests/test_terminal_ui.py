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

    def session(input_fn, _output_fn, password_fn, _refresh_status):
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

    def session(input_fn, output_fn, _password_fn, _refresh_status):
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
            assert placeholder == "Type the requested value and press Enter"
            assert answers == ["ollama_external"]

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
