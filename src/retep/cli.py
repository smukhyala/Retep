"""The `retep` program."""

import signal

import typer

from retep import commands, repl

app = typer.Typer(
    add_completion=False,
    rich_markup_mode=None,
    pretty_exceptions_show_locals=False,
    help="Show the state of your projects. Every command takes --json. "
    "Without a command, retep opens a prompt.",
)


@app.callback(invoke_without_command=True)
def _root(context: typer.Context) -> None:
    if context.invoked_subcommand is None:
        raise typer.Exit(repl.run_prompt())


def _add(command: commands.Command) -> None:
    """Expose one table entry. Its arguments reach it unparsed, as they do from the prompt."""

    def invoke(context: typer.Context) -> None:
        try:
            code = commands.dispatch(command.name, context.args)
        except KeyboardInterrupt:
            if command.name != "daemon":
                raise
            # A normal exit would first wait for every collector still in the queue.
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            signal.raise_signal(signal.SIGINT)
        raise typer.Exit(code)

    settings = {"allow_extra_args": True, "ignore_unknown_options": True}
    # --help reaches dispatch, whose help has examples.
    settings["help_option_names"] = []
    app.command(command.name, help=command.help, context_settings=settings)(invoke)


for _command in commands.COMMANDS.values():
    _add(_command)


def main() -> None:
    """Run one command, or open the prompt when none is given."""
    app(prog_name="retep")
