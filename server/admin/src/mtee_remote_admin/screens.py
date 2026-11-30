"""The small dialogs of the TUI: a question, a text, a new password.

Each dialog is a `.panel` whose border title is the question. A question too long for the
border is written in the body instead, and the border says "mtee remote".
"""

from __future__ import annotations

from collections.abc import Callable

from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static

MIN_PASSWORD = 8
TITLE_MAX = 60


def show(widget: Static, text: str) -> None:
    """Set the text of a problem or warning line, and hide the line while it is empty."""
    widget.update(text)
    widget.display = bool(text)


def question_title(dialog: Vertical, question: str) -> Static | None:
    """Put the question in the border of `dialog`; a long one comes back for the body."""
    if len(question) <= TITLE_MAX:
        dialog.border_title = question
        return None
    dialog.border_title = "mtee remote"
    return Static(question, classes="question")


class ConfirmScreen(ModalScreen[bool]):
    """A yes or no question; `danger` draws the yes button in the error colour."""

    def __init__(self, question: str, yes: str = "Yes", *, danger: bool = False) -> None:
        super().__init__()
        self._question = question
        self._yes = yes
        self._danger = danger

    def compose(self) -> ComposeResult:
        with Vertical(classes="panel dialog") as dialog:
            long_question = question_title(dialog, self._question)
            if long_question is not None:
                yield long_question
            with Horizontal(classes="buttons"):
                yield Button("Cancel", id="no")
                yield Button(self._yes, id="yes", variant="error" if self._danger else "primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def key_escape(self) -> None:
        self.dismiss(False)


class TextScreen(ModalScreen[str | None]):
    """One line of text; None when cancelled."""

    def __init__(self, question: str, value: str = "", placeholder: str = "") -> None:
        super().__init__()
        self._question = question
        self._value = value
        self._placeholder = placeholder

    def compose(self) -> ComposeResult:
        with Vertical(classes="panel dialog") as dialog:
            long_question = question_title(dialog, self._question)
            if long_question is not None:
                yield long_question
            yield Input(self._value, placeholder=self._placeholder, id="text")
            with Horizontal(classes="buttons"):
                yield Button("Cancel", id="no")
                yield Button("OK", id="yes", variant="primary")

    def on_input_submitted(self) -> None:
        self.dismiss(self.query_one("#text", Input).value)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(self.query_one("#text", Input).value if event.button.id == "yes" else None)

    def key_escape(self) -> None:
        self.dismiss(None)


class EditScreen(ModalScreen[str | None]):
    """One setting: its label, its help, the value, a warning and a problem; None when cancelled.

    OK checks the value with `check` (a sentence, or None when it is fine): a problem stays on
    screen and the dialog stays open. `warning` is shown while typing and does not block.
    """

    def __init__(
        self,
        title: str,
        help_text: str,
        value: str,
        check: Callable[[str], str | None],
        warning: Callable[[str], str | None] = lambda _value: None,
    ) -> None:
        super().__init__()
        self._title = title
        self._help = help_text
        self._value = value
        self._check = check
        self._warning = warning

    def compose(self) -> ComposeResult:
        with Vertical(classes="panel dialog") as dialog:
            long_title = question_title(dialog, self._title)
            if long_title is not None:
                yield long_title
            yield Static(self._help, classes="help")
            yield Input(self._value, id="text")
            yield Static("", id="warning", classes="warning")
            yield Static("", id="problem", classes="problem")
            with Horizontal(classes="buttons"):
                yield Button("Cancel", id="no")
                yield Button("OK", id="yes", variant="primary")

    def on_mount(self) -> None:
        self._warn(self._value)

    @on(Input.Changed, "#text")
    def _changed(self, event: Input.Changed) -> None:
        self._warn(event.value)

    def _warn(self, value: str) -> None:
        show(self.query_one("#warning", Static), self._warning(value.strip()) or "")

    def _submit(self) -> None:
        value = self.query_one("#text", Input).value.strip()
        problem = self._check(value)
        show(self.query_one("#problem", Static), problem or "")
        if problem is None:
            self.dismiss(value)

    def on_input_submitted(self) -> None:
        self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "yes":
            self._submit()
        else:
            self.dismiss(None)

    def key_escape(self) -> None:
        self.dismiss(None)


class PasswordScreen(ModalScreen[str | None]):
    """A new password, typed twice; None when cancelled. It is never shown or kept."""

    def __init__(self, title: str) -> None:
        super().__init__()
        self._title = title

    def compose(self) -> ComposeResult:
        with Vertical(classes="panel dialog") as dialog:
            long_title = question_title(dialog, self._title)
            if long_title is not None:
                yield long_title
            yield Input(password=True, placeholder="New password", id="first")
            yield Input(password=True, placeholder="The same again", id="second")
            yield Static("", id="problem", classes="problem")
            with Horizontal(classes="buttons"):
                yield Button("Cancel", id="no")
                yield Button("Set password", id="yes", variant="primary")

    def _submit(self) -> None:
        first = self.query_one("#first", Input).value
        second = self.query_one("#second", Input).value
        problem = check_password(first, second)
        if problem:
            self.query_one("#problem", Static).update(problem)
            return
        self.dismiss(first)

    def on_input_submitted(self) -> None:
        self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "yes":
            self._submit()
        else:
            self.dismiss(None)

    def key_escape(self) -> None:
        self.dismiss(None)


def check_password(first: str, second: str) -> str:
    """The sentence that refuses a new password, or "" (the server checks it again)."""
    if len(first) < MIN_PASSWORD:
        return f"At least {MIN_PASSWORD} characters."
    if first != second:
        return "The two passwords differ."
    if "\n" in first or "\r" in first:
        return "A password is one line."
    return ""
