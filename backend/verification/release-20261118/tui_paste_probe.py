"""Headless paste check of the exact widget used by #96; not a physical Mac result."""
import asyncio
import json
from textual.app import App, ComposeResult
from textual.widgets import Input
from textual.events import Paste


class Probe(App):
    def compose(self) -> ComposeResult:
        yield Input(id="answer")


async def main():
    app = Probe()
    text = "첫 줄 질문\n둘째 줄 조건\n마지막 줄"
    async with app.run_test() as pilot:
        widget = app.query_one("#answer", Input)
        widget.focus()
        widget.post_message(Paste(text))
        await pilot.pause()
        print(json.dumps({"widget": "textual.widgets.Input", "sent": text,
                          "value": widget.value, "preserves_all_lines": widget.value == text}, ensure_ascii=False))


asyncio.run(main())
