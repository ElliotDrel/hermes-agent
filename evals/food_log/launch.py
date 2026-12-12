"""Only the designated bot may enter the sandbox through the Discord SDK."""

import os

import discord


def admitted(message, driver, channel):
    return (message.author.bot and str(message.author.id) == driver
            and str(message.channel.id) == channel and message.guild is not None
            and not message.webhook_id)


def main():
    from hermes_cli.main import main as cli

    if os.getenv("HERMES_STANDIN_DISCORD_API") and not os.getenv("HERMES_STANDIN_DISCORD_SHIM_LOADED"):
        raise RuntimeError("Discord loopback routing failed")
    dispatch = discord.Client.dispatch
    driver, channel = os.environ["DISCORD_ALLOWED_USERS"], os.environ["DISCORD_ALLOWED_CHANNELS"]

    def filtered(client, event, *args, **kwargs):
        # allow_bots=all bypasses Hermes' normal user allowlist.
        if event == "message" and not admitted(args[0], driver, channel):
            return
        if event.startswith(("interaction", "raw_", "reaction_", "message_edit")):
            return
        return dispatch(client, event, *args, **kwargs)

    discord.Client.dispatch = filtered
    cli()


if __name__ == "__main__":
    main()
