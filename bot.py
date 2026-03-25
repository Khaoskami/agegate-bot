"""AgeGate — Entry point. Starts the Discord bot and FastAPI web dashboard."""

from __future__ import annotations

import asyncio
import logging

import discord
import uvicorn
from discord import app_commands
from discord.ext import commands, tasks

from utils import Config, Database, ImageAnalyzer, StorageManager
from web import create_app

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("agegate")


class AgeGateBot(commands.Bot):
    def __init__(self, config: Config) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True

        super().__init__(
            command_prefix=config.bot_prefix,
            intents=intents,
            help_command=None,
        )

        self.config = config
        self.db = Database()
        self.analyzer = ImageAnalyzer(
            tamper_threshold=config.tamper_threshold,
            ocr_confidence=config.ocr_confidence,
            min_age=config.min_age,
        )
        self.storage = StorageManager(
            encryption_key=config.encryption_key,
            retention_hours=config.retention_hours,
        )

    async def setup_hook(self) -> None:
        # Connect database
        await self.db.connect()
        log.info("Database connected")

        # Load cogs
        await self.load_extension("cogs.verification")
        await self.load_extension("cogs.admin")
        log.info("Cogs loaded")

        # Sync slash commands
        await self.tree.sync()
        log.info("Commands synced")

        # Global error handler for slash commands
        @self.tree.error
        async def on_app_command_error(
            interaction: discord.Interaction, error: app_commands.AppCommandError
        ) -> None:
            if isinstance(error, app_commands.MissingPermissions):
                msg = "❌ You don't have permission to use this command."
            elif isinstance(error, app_commands.CommandOnCooldown):
                msg = f"⏳ This command is on cooldown. Try again in {error.retry_after:.0f}s."
            else:
                log.exception(
                    "Unhandled app command error in /%s",
                    interaction.command.name if interaction.command else "unknown",
                    exc_info=error,
                )
                msg = "❌ An unexpected error occurred."

            try:
                if interaction.response.is_expired():
                    return
                if not interaction.response.is_done():
                    await interaction.response.send_message(msg, ephemeral=True)
                else:
                    await interaction.followup.send(msg, ephemeral=True)
            except discord.HTTPException:
                pass

        # Start background tasks
        self.purge_loop.start()

        # Start web dashboard on the same event loop
        await self._start_web_dashboard()

    async def on_ready(self) -> None:
        log.info(f"Logged in as {self.user} ({self.user.id})")
        log.info(f"Connected to {len(self.guilds)} guild(s)")

        # Auto-register all guilds and sync roles
        for guild in self.guilds:
            await self.db.register_guild(guild.id, guild.name, guild.owner_id)
            await self._sync_guild_roles(guild)
        log.info("All guilds registered and roles synced")

        # Set presence
        await self.change_presence(
            activity=discord.Activity(
                type=discord.ActivityType.watching,
                name="age verification",
            )
        )

    async def on_guild_join(self, guild: discord.Guild) -> None:
        await self.db.register_guild(guild.id, guild.name, guild.owner_id)
        await self._sync_guild_roles(guild)
        await self.db.audit("GUILD_JOINED", guild_id=guild.id, details=guild.name)
        log.info(f"Joined guild: {guild.name} ({guild.id})")

    async def on_guild_role_create(self, role: discord.Role) -> None:
        await self._sync_guild_roles(role.guild)

    async def on_guild_role_delete(self, role: discord.Role) -> None:
        await self._sync_guild_roles(role.guild)

    async def on_guild_role_update(self, before: discord.Role, after: discord.Role) -> None:
        await self._sync_guild_roles(after.guild)

    async def _sync_guild_roles(self, guild: discord.Guild) -> None:
        roles = [
            {"role_id": r.id, "role_name": r.name, "position": r.position}
            for r in guild.roles
            if not r.is_default()
        ]
        await self.db.sync_guild_roles(guild.id, roles)

    @tasks.loop(minutes=30)
    async def purge_loop(self) -> None:
        count = self.storage.purge_expired()
        if count > 0:
            log.info(f"Purged {count} expired temp records")

    @purge_loop.before_loop
    async def before_purge_loop(self) -> None:
        await self.wait_until_ready()

    async def _start_web_dashboard(self) -> None:
        web_app = create_app(self.db, self.config)
        uvi_config = uvicorn.Config(
            web_app,
            host=self.config.web_host,
            port=self.config.web_port,
            log_level="warning",
        )
        server = uvicorn.Server(uvi_config)
        asyncio.create_task(server.serve())
        log.info(f"Web dashboard running on {self.config.web_base_url}")


def main() -> None:
    config = Config.from_env()
    bot = AgeGateBot(config)

    try:
        bot.run(config.discord_token, log_handler=None)
    except KeyboardInterrupt:
        log.info("Shutting down…")


if __name__ == "__main__":
    main()
